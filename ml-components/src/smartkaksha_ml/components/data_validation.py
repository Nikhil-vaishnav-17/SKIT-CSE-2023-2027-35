"""Dataset validation and inventory component (Phase 1, sections 3.1 & 3.2).

Expected layout under ``raw_dir``::

    raw_dir/
      roster.csv           # student_id, section_id [, branch, status]
      consent.csv          # student_id, consent_id, consent_status,
                           #   attendance_consent, evaluation_consent,
                           #   is_minor, parental_consent [, recorded_at]
      metadata.csv         # optional: rel_path, condition_tags, ...
      enrollment/
        <student_id>/
          *.jpg | *.png    # exactly 5 photos per student
      classroom/
        <section_id>/
          <session_id>/
            *.jpg | *.png  # 1 to 3 photos per session

Only IDs, hashes, dimensions, and aggregate metrics are recorded — never names
or pixel data.
"""

import csv
import json
from dataclasses import asdict
from pathlib import Path
from typing import Any, Optional

from smartkaksha_ml.constants import (
    CONSENT_FILE_NAME,
    ConsentStatus,
    ImageSource,
    IssueSeverity,
    METADATA_FILE_NAME,
    RAW_CLASSROOM_DIR_NAME,
    RAW_ENROLLMENT_DIR_NAME,
    ROSTER_FILE_NAME,
)
from smartkaksha_ml.entity import (
    ConsentRecord,
    DataParams,
    ImageInventoryRecord,
    RosterRecord,
    ValidationIssue,
    ValidationReport,
)
from smartkaksha_ml.exception import DataValidationException
from smartkaksha_ml.logger import get_logger
from smartkaksha_ml.utils.image_utils import (
    compute_blur_score,
    compute_brightness_contrast,
    compute_dhash,
    find_exact_duplicates,
    find_near_duplicates,
    inspect_image_file,
    load_image_bgr,
    sha256_bytes,
    sha256_file,
    summarize_numeric_series,
)

logger = get_logger("data_validation")

_TRUE_VALUES = {"true", "1", "yes", "y"}


def _parse_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in _TRUE_VALUES


def _parse_consent_status(value: str) -> ConsentStatus:
    normalized = str(value or "").strip().lower()
    if normalized == ConsentStatus.GRANTED.value:
        return ConsentStatus.GRANTED
    if normalized == ConsentStatus.WITHDRAWN.value:
        return ConsentStatus.WITHDRAWN
    return ConsentStatus.PENDING


def load_roster_csv(roster_path: Path) -> dict[str, RosterRecord]:
    """Load roster.csv into a student_id -> RosterRecord mapping."""
    if not roster_path.exists():
        return {}
    records: dict[str, RosterRecord] = {}
    with open(roster_path, "r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        required = {"student_id", "section_id"}
        if not reader.fieldnames or not required.issubset(set(reader.fieldnames)):
            raise DataValidationException(
                f"roster.csv must contain columns {sorted(required)}",
                context={"path": str(roster_path), "columns": reader.fieldnames},
            )
        for row in reader:
            sid = (row.get("student_id") or "").strip()
            sec = (row.get("section_id") or "").strip()
            if not sid:
                continue
            records[sid] = RosterRecord(
                student_id=sid,
                section_id=sec,
                branch=(row.get("branch") or "").strip(),
                status=(row.get("status") or "active").strip().lower(),
            )
    return records


def load_consent_csv(consent_path: Path) -> dict[str, ConsentRecord]:
    """Load consent.csv into a student_id -> ConsentRecord mapping."""
    if not consent_path.exists():
        return {}
    records: dict[str, ConsentRecord] = {}
    with open(consent_path, "r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        required = {"student_id", "consent_status", "evaluation_consent"}
        if not reader.fieldnames or not required.issubset(set(reader.fieldnames)):
            raise DataValidationException(
                f"consent.csv must contain columns {sorted(required)}",
                context={"path": str(consent_path), "columns": reader.fieldnames},
            )
        for row in reader:
            sid = (row.get("student_id") or "").strip()
            if not sid:
                continue
            cid = (row.get("consent_id") or f"consent_{sid}").strip()
            records[sid] = ConsentRecord(
                student_id=sid,
                consent_id=cid,
                consent_status=_parse_consent_status(row.get("consent_status", "")),
                attendance_consent=_parse_bool(row.get("attendance_consent", False)),
                evaluation_consent=_parse_bool(row.get("evaluation_consent", False)),
                is_minor=_parse_bool(row.get("is_minor", False)),
                parental_consent=_parse_bool(row.get("parental_consent", False)),
                recorded_at=(row.get("recorded_at") or "").strip(),
            )
    return records


def load_condition_metadata_csv(metadata_path: Path) -> dict[str, str]:
    """Load optional metadata.csv mapping relative image path -> semicolon-separated condition tags."""
    if not metadata_path.exists():
        return {}
    mapping: dict[str, str] = {}
    with open(metadata_path, "r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        if not reader.fieldnames or "rel_path" not in reader.fieldnames:
            return {}
        for row in reader:
            rel_path = (row.get("rel_path") or "").strip().replace("\\", "/")
            if not rel_path:
                continue
            tags = (row.get("condition_tags") or "").strip()
            mapping[rel_path] = tags
    return mapping


def _make_image_id(rel_path: str, sha256: str) -> str:
    """Create a deterministic opaque image ID without exposing student names."""
    token = f"{rel_path}|{sha256}".encode("utf-8")
    return sha256_bytes(token)[:16]


def summarize_inventory(records: list[ImageInventoryRecord]) -> dict[str, Any]:
    """Compute aggregate EDA summary statistics across inventory records."""
    valid_records = [r for r in records if r.valid]
    enrollment = [r for r in valid_records if r.source == ImageSource.ENROLLMENT]
    classroom = [r for r in valid_records if r.source == ImageSource.CLASSROOM]

    def _source_block(subset: list[ImageInventoryRecord]) -> dict[str, Any]:
        orientation_counts: dict[str, int] = {}
        format_counts: dict[str, int] = {}
        gps_count = 0
        for rec in subset:
            okey = str(rec.exif_orientation)
            orientation_counts[okey] = orientation_counts.get(okey, 0) + 1
            fkey = rec.file_format or "UNKNOWN"
            format_counts[fkey] = format_counts.get(fkey, 0) + 1
            if rec.has_gps_exif:
                gps_count += 1
        return {
            "count": len(subset),
            "formats": format_counts,
            "exif_orientations": orientation_counts,
            "images_with_gps_exif": gps_count,
            "width": summarize_numeric_series([float(r.width) for r in subset]),
            "height": summarize_numeric_series([float(r.height) for r in subset]),
            "aspect_ratio": summarize_numeric_series([float(r.aspect_ratio) for r in subset]),
            "blur_score": summarize_numeric_series([float(r.blur_score) for r in subset]),
            "brightness": summarize_numeric_series([float(r.brightness) for r in subset]),
            "contrast": summarize_numeric_series([float(r.contrast) for r in subset]),
        }

    # Condition tag counts across valid records
    tag_counts: dict[str, int] = {}
    for rec in valid_records:
        if rec.condition_tags:
            for tag in rec.condition_tags.split(";"):
                cleaned = tag.strip().lower()
                if cleaned:
                    tag_counts[cleaned] = tag_counts.get(cleaned, 0) + 1

    # Enrollment photos per student
    per_student: dict[str, int] = {}
    for rec in enrollment:
        per_student[rec.student_id] = per_student.get(rec.student_id, 0) + 1

    # Classroom photos per session
    per_session: dict[str, int] = {}
    for rec in classroom:
        per_session[rec.session_id] = per_session.get(rec.session_id, 0) + 1

    return {
        "total_valid": len(valid_records),
        "enrollment": _source_block(enrollment),
        "classroom": _source_block(classroom),
        "enrollment_photos_per_student": summarize_numeric_series(
            [float(v) for v in per_student.values()]
        ),
        "classroom_photos_per_session": summarize_numeric_series(
            [float(v) for v in per_session.values()]
        ),
        "condition_tag_counts": tag_counts,
    }


class DataValidator:
    """Validates raw dataset layout, image quality, consent linkage, and duplicates."""

    def __init__(self, data_params: DataParams) -> None:
        self.params = data_params

    def _collect_inventory_and_issues(
        self,
        raw_dir: Path,
        compute_quality: bool = True,
    ) -> tuple[list[ImageInventoryRecord], list[ValidationIssue], dict[str, Any]]:
        """Scan raw_dir and return (inventory_records, issues, counts_meta)."""
        issues: list[ValidationIssue] = []
        records: list[ImageInventoryRecord] = []

        if not raw_dir.exists() or not raw_dir.is_dir():
            issues.append(
                ValidationIssue(
                    code="MISSING_RAW_DIR",
                    severity=IssueSeverity.ERROR,
                    message=f"Raw dataset directory does not exist: {raw_dir}",
                    path=str(raw_dir),
                )
            )
            return records, issues, {"scanned": 0, "students": set(), "sections": set(), "sessions": set()}

        roster_path = raw_dir / ROSTER_FILE_NAME
        consent_path = raw_dir / CONSENT_FILE_NAME
        metadata_path = raw_dir / METADATA_FILE_NAME
        enrollment_dir = raw_dir / RAW_ENROLLMENT_DIR_NAME
        classroom_dir = raw_dir / RAW_CLASSROOM_DIR_NAME

        roster = load_roster_csv(roster_path)
        consent = load_consent_csv(consent_path)
        condition_map = load_condition_metadata_csv(metadata_path)

        if not roster_path.exists():
            issues.append(
                ValidationIssue(
                    code="MISSING_ROSTER_CSV",
                    severity=IssueSeverity.ERROR,
                    message=f"Expected {ROSTER_FILE_NAME} at {roster_path}",
                    path=str(roster_path),
                )
            )
        if not consent_path.exists():
            issues.append(
                ValidationIssue(
                    code="MISSING_CONSENT_CSV",
                    severity=IssueSeverity.ERROR,
                    message=f"Expected {CONSENT_FILE_NAME} at {consent_path}",
                    path=str(consent_path),
                )
            )

        if not enrollment_dir.exists():
            issues.append(
                ValidationIssue(
                    code="MISSING_ENROLLMENT_DIR",
                    severity=IssueSeverity.ERROR,
                    message=f"Expected '{RAW_ENROLLMENT_DIR_NAME}/' directory under {raw_dir}",
                    path=str(enrollment_dir),
                )
            )
        if not classroom_dir.exists():
            issues.append(
                ValidationIssue(
                    code="MISSING_CLASSROOM_DIR",
                    severity=IssueSeverity.WARNING,
                    message=f"No '{RAW_CLASSROOM_DIR_NAME}/' directory found under {raw_dir}",
                    path=str(classroom_dir),
                )
            )

        scanned = 0
        seen_students: set[str] = set()
        seen_sections: set[str] = set()
        seen_sessions: set[str] = set()

        # ------------------------------------------------------------------
        # 1. Enrollment folder validation
        # ------------------------------------------------------------------
        if enrollment_dir.exists() and enrollment_dir.is_dir():
            student_dirs = sorted([p for p in enrollment_dir.iterdir() if p.is_dir() and not p.name.startswith(".")])
            for sdir in student_dirs:
                student_id = sdir.name
                seen_students.add(student_id)

                # Student-to-roster mapping check
                if roster and student_id not in roster:
                    issues.append(
                        ValidationIssue(
                            code="UNMAPPED_STUDENT_FOLDER",
                            severity=IssueSeverity.ERROR,
                            message=f"Enrollment folder '{student_id}' is missing from {ROSTER_FILE_NAME}",
                            path=str(sdir.relative_to(raw_dir)),
                            student_id=student_id,
                        )
                    )

                # Consent check
                c_rec = consent.get(student_id)
                if consent and c_rec is None:
                    issues.append(
                        ValidationIssue(
                            code="MISSING_CONSENT_RECORD",
                            severity=IssueSeverity.ERROR,
                            message=f"Student '{student_id}' has no record in {CONSENT_FILE_NAME}",
                            student_id=student_id,
                        )
                    )
                elif c_rec is not None:
                    if c_rec.consent_status != ConsentStatus.GRANTED:
                        issues.append(
                            ValidationIssue(
                                code="CONSENT_NOT_GRANTED",
                                severity=IssueSeverity.ERROR,
                                message=f"Student '{student_id}' consent_status is '{c_rec.consent_status.value}'",
                                student_id=student_id,
                            )
                        )
                    if c_rec.is_minor and not c_rec.parental_consent:
                        issues.append(
                            ValidationIssue(
                                code="MISSING_PARENTAL_CONSENT",
                                severity=IssueSeverity.ERROR,
                                message=f"Minor student '{student_id}' lacks verifiable parental consent",
                                student_id=student_id,
                            )
                        )
                    if not c_rec.evaluation_consent:
                        issues.append(
                            ValidationIssue(
                                code="NO_EVALUATION_CONSENT",
                                severity=IssueSeverity.WARNING,
                                message=f"Student '{student_id}' has not consented to evaluation dataset use",
                                student_id=student_id,
                            )
                        )

                image_files = sorted(
                    [p for p in sdir.iterdir() if p.is_file() and not p.name.startswith(".")]
                )
                valid_for_student = 0
                student_section = roster[student_id].section_id if student_id in roster else ""

                for img_path in image_files:
                    scanned += 1
                    rel_path = img_path.relative_to(raw_dir).as_posix()
                    rec = self._inspect_and_record(
                        img_path=img_path,
                        rel_path=rel_path,
                        source=ImageSource.ENROLLMENT,
                        student_id=student_id,
                        section_id=student_section,
                        session_id="",
                        consent_record=c_rec,
                        condition_tags=condition_map.get(rel_path, ""),
                        issues=issues,
                        compute_quality=compute_quality,
                    )
                    if rec is not None:
                        records.append(rec)
                        if rec.valid:
                            valid_for_student += 1

                if valid_for_student != self.params.required_enrollment_photos:
                    issues.append(
                        ValidationIssue(
                            code="INVALID_ENROLLMENT_PHOTO_COUNT",
                            severity=IssueSeverity.ERROR,
                            message=(
                                f"Student '{student_id}' has {valid_for_student} valid enrollment "
                                f"photos (expected {self.params.required_enrollment_photos})"
                            ),
                            path=str(sdir.relative_to(raw_dir)),
                            student_id=student_id,
                        )
                    )

            # Check active roster students missing enrollment folders
            for sid, r_rec in sorted(roster.items()):
                if r_rec.status == "active" and sid not in seen_students:
                    issues.append(
                        ValidationIssue(
                            code="ROSTER_STUDENT_MISSING_ENROLLMENT",
                            severity=IssueSeverity.WARNING,
                            message=f"Active roster student '{sid}' has no enrollment folder",
                            student_id=sid,
                            section_id=r_rec.section_id,
                        )
                    )

        # ------------------------------------------------------------------
        # 2. Classroom folder validation (<section_id>/<session_id>/<images>)
        # ------------------------------------------------------------------
        if classroom_dir.exists() and classroom_dir.is_dir():
            section_dirs = sorted([p for p in classroom_dir.iterdir() if p.is_dir() and not p.name.startswith(".")])
            for sec_dir in section_dirs:
                section_id = sec_dir.name
                seen_sections.add(section_id)
                session_dirs = sorted([p for p in sec_dir.iterdir() if p.is_dir() and not p.name.startswith(".")])
                for sess_dir in session_dirs:
                    session_id = sess_dir.name
                    seen_sessions.add(session_id)
                    image_files = sorted(
                        [p for p in sess_dir.iterdir() if p.is_file() and not p.name.startswith(".")]
                    )
                    valid_for_session = 0
                    for img_path in image_files:
                        scanned += 1
                        rel_path = img_path.relative_to(raw_dir).as_posix()
                        rec = self._inspect_and_record(
                            img_path=img_path,
                            rel_path=rel_path,
                            source=ImageSource.CLASSROOM,
                            student_id="",
                            section_id=section_id,
                            session_id=session_id,
                            consent_record=None,
                            condition_tags=condition_map.get(rel_path, ""),
                            issues=issues,
                            compute_quality=compute_quality,
                        )
                        if rec is not None:
                            records.append(rec)
                            if rec.valid:
                                valid_for_session += 1

                    if valid_for_session < self.params.min_classroom_photos_per_session:
                        issues.append(
                            ValidationIssue(
                                code="TOO_FEW_SESSION_PHOTOS",
                                severity=IssueSeverity.ERROR,
                                message=(
                                    f"Session '{session_id}' (section '{section_id}') has "
                                    f"{valid_for_session} valid photos (min {self.params.min_classroom_photos_per_session})"
                                ),
                                path=str(sess_dir.relative_to(raw_dir)),
                                section_id=section_id,
                                session_id=session_id,
                            )
                        )
                    elif valid_for_session > self.params.max_classroom_photos_per_session:
                        issues.append(
                            ValidationIssue(
                                code="TOO_MANY_SESSION_PHOTOS",
                                severity=IssueSeverity.WARNING,
                                message=(
                                    f"Session '{session_id}' (section '{section_id}') has "
                                    f"{valid_for_session} valid photos (expected <= {self.params.max_classroom_photos_per_session})"
                                ),
                                path=str(sess_dir.relative_to(raw_dir)),
                                section_id=section_id,
                                session_id=session_id,
                            )
                        )

        return (
            records,
            issues,
            {
                "scanned": scanned,
                "students": seen_students,
                "sections": seen_sections,
                "sessions": seen_sessions,
            },
        )

    def _inspect_and_record(
        self,
        img_path: Path,
        rel_path: str,
        source: ImageSource,
        student_id: str,
        section_id: str,
        session_id: str,
        consent_record: Optional[ConsentRecord],
        condition_tags: str,
        issues: list[ValidationIssue],
        compute_quality: bool,
    ) -> Optional[ImageInventoryRecord]:
        inspection = inspect_image_file(img_path)
        if not inspection.decodable:
            issues.append(
                ValidationIssue(
                    code="INVALID_IMAGE",
                    severity=IssueSeverity.ERROR,
                    message=inspection.error or "Image could not be decoded",
                    path=rel_path,
                    student_id=student_id,
                    section_id=section_id,
                    session_id=session_id,
                )
            )
            return ImageInventoryRecord(
                image_id=_make_image_id(rel_path, ""),
                source=source,
                raw_path=rel_path,
                student_id=student_id,
                section_id=section_id,
                session_id=session_id,
                file_format=inspection.file_format or "",
                file_size_bytes=inspection.file_size_bytes,
                valid=False,
            )

        is_valid = True
        if inspection.width < self.params.min_width or inspection.height < self.params.min_height:
            is_valid = False
            issues.append(
                ValidationIssue(
                    code="LOW_RESOLUTION",
                    severity=IssueSeverity.ERROR,
                    message=(
                        f"Image resolution {inspection.width}x{inspection.height} is below "
                        f"minimum {self.params.min_width}x{self.params.min_height}"
                    ),
                    path=rel_path,
                    student_id=student_id,
                    section_id=section_id,
                    session_id=session_id,
                )
            )

        if inspection.has_gps_exif:
            issues.append(
                ValidationIssue(
                    code="GPS_EXIF_PRESENT",
                    severity=IssueSeverity.WARNING,
                    message="Raw image contains GPS EXIF metadata (will be stripped during preprocessing)",
                    path=rel_path,
                    student_id=student_id,
                    section_id=section_id,
                    session_id=session_id,
                )
            )

        digest = sha256_file(img_path)
        dhash = ""
        blur_score = 0.0
        brightness = 0.0
        contrast = 0.0

        if compute_quality:
            img_bgr, _, _ = load_image_bgr(img_path, apply_exif=True)
            dhash = compute_dhash(img_bgr)
            blur_score = round(compute_blur_score(img_bgr), 4)
            mean_b, std_c = compute_brightness_contrast(img_bgr)
            brightness = round(mean_b, 4)
            contrast = round(std_c, 4)

        return ImageInventoryRecord(
            image_id=_make_image_id(rel_path, digest),
            source=source,
            raw_path=rel_path,
            student_id=student_id,
            section_id=section_id,
            session_id=session_id,
            file_format=inspection.file_format or "",
            width=inspection.width,
            height=inspection.height,
            aspect_ratio=inspection.aspect_ratio,
            file_size_bytes=inspection.file_size_bytes,
            exif_orientation=inspection.exif_orientation,
            has_gps_exif=inspection.has_gps_exif,
            sha256=digest,
            dhash=dhash,
            blur_score=blur_score,
            brightness=brightness,
            contrast=contrast,
            consent_id=consent_record.consent_id if consent_record else "",
            consent_status=consent_record.consent_status.value if consent_record else "",
            evaluation_consent=consent_record.evaluation_consent if consent_record else False,
            is_minor=consent_record.is_minor if consent_record else False,
            parental_consent=consent_record.parental_consent if consent_record else False,
            condition_tags=condition_tags,
            valid=is_valid,
        )

    def build_inventory(self, raw_dir: Path, compute_quality: bool = True) -> list[ImageInventoryRecord]:
        """Build inventory records with quality stats for reuse in EDA notebooks."""
        records, _, _ = self._collect_inventory_and_issues(Path(raw_dir), compute_quality=compute_quality)
        return records

    def validate(
        self,
        raw_dir: Path,
        report_path: Optional[Path] = None,
    ) -> ValidationReport:
        """Validate the raw dataset and optionally persist a privacy-safe JSON report."""
        raw_path = Path(raw_dir)
        records, issues, meta = self._collect_inventory_and_issues(raw_path, compute_quality=True)
        valid_records = [r for r in records if r.valid]

        # Exact and near-duplicate detection
        exact_groups = find_exact_duplicates([(r.raw_path, r.sha256) for r in valid_records])
        for group in exact_groups:
            issues.append(
                ValidationIssue(
                    code="EXACT_DUPLICATE",
                    severity=IssueSeverity.WARNING,
                    message=f"Hash-identical duplicate files found ({len(group)} files); preprocessing will deduplicate",
                    path=group[0],
                )
            )

        near_pairs = find_near_duplicates(
            [(r.raw_path, r.sha256, r.dhash) for r in valid_records],
            max_hamming_distance=self.params.near_duplicate_hamming_threshold,
        )
        for pair in near_pairs:
            issues.append(
                ValidationIssue(
                    code="NEAR_DUPLICATE",
                    severity=IssueSeverity.WARNING,
                    message=(
                        f"Near-duplicate pair (dHash distance={pair['hamming_distance']}): "
                        f"{pair['path_a']} <-> {pair['path_b']}"
                    ),
                    path=pair["path_a"],
                )
            )

        # Cross-source leakage check (enrollment SHA-256 vs classroom SHA-256)
        enroll_hashes = {r.sha256 for r in valid_records if r.source == ImageSource.ENROLLMENT and r.sha256}
        classroom_hashes = {r.sha256 for r in valid_records if r.source == ImageSource.CLASSROOM and r.sha256}
        overlap_hashes = enroll_hashes & classroom_hashes
        if overlap_hashes:
            issues.append(
                ValidationIssue(
                    code="ENROLLMENT_CLASSROOM_LEAKAGE",
                    severity=IssueSeverity.ERROR,
                    message=(
                        f"Detected {len(overlap_hashes)} identical image(s) present in both "
                        "enrollment and classroom folders"
                    ),
                )
            )

        error_count = sum(1 for i in issues if i.severity == IssueSeverity.ERROR)
        warning_count = sum(1 for i in issues if i.severity == IssueSeverity.WARNING)
        enrollment_count = sum(1 for r in valid_records if r.source == ImageSource.ENROLLMENT)
        classroom_count = sum(1 for r in valid_records if r.source == ImageSource.CLASSROOM)

        report = ValidationReport(
            is_valid=(error_count == 0),
            raw_dir=str(raw_path),
            total_files_scanned=meta["scanned"],
            valid_image_count=len(valid_records),
            enrollment_image_count=enrollment_count,
            classroom_image_count=classroom_count,
            student_count=len(meta["students"]),
            section_count=len(meta["sections"]),
            session_count=len(meta["sessions"]),
            exact_duplicate_groups=exact_groups,
            near_duplicate_pairs=near_pairs,
            issues=issues,
            error_count=error_count,
            warning_count=warning_count,
            summary_stats=summarize_inventory(records),
        )

        if report_path is not None:
            out = Path(report_path)
            out.parent.mkdir(parents=True, exist_ok=True)
            with open(out, "w", encoding="utf-8") as f:
                json.dump(self._report_to_dict(report), f, indent=2)
            logger.info(f"Validation report written to {out}")

        logger.info(
            f"Validation finished: valid={report.is_valid}, scanned={report.total_files_scanned}, "
            f"valid_images={report.valid_image_count}, errors={error_count}, warnings={warning_count}"
        )
        return report

    @staticmethod
    def _report_to_dict(report: ValidationReport) -> dict[str, Any]:
        payload = asdict(report)
        payload["issues"] = [
            {
                **asdict(issue),
                "severity": issue.severity.value,
            }
            for issue in report.issues
        ]
        return payload
