"""Dataset preprocessing, session-based splitting, and student erasure (Phase 1, section 3.2).

Responsibilities:
- Read valid images from ``data/raw/``.
- Remove hash-identical duplicates (keeping the first deterministically sorted path).
- Apply EXIF orientation and strip ALL EXIF metadata (including GPS) from stored copies.
- Keep full-resolution originals in ``data/processed/`` using BGR in-memory convention.
- Write leakage-free split manifests (``enrollment.csv``, ``validation.csv``, ``test.csv``,
  ``all.csv``, and ``manifest_metadata.json``) split strictly by ``session_id``.
- Link every enrollment image to its consent record; skip students lacking evaluation consent.
- Provide ``remove_student()`` to delete a student's images, append an id-only tombstone
  to ``deletion_log.jsonl``, update consent state to withdrawn, and rebuild manifests.
"""

import csv
import json
import random
import shutil
from collections import defaultdict
from dataclasses import asdict, fields
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from smartkaksha_ml.components.data_validation import (
    DataValidator,
    load_consent_csv,
)
from smartkaksha_ml.constants import (
    CONSENT_FILE_NAME,
    ConsentStatus,
    DELETION_LOG_FILE_NAME,
    IMAGE_COLOR_FORMAT,
    ImageSource,
    MANIFEST_METADATA_FILE_NAME,
    RAW_ENROLLMENT_DIR_NAME,
    SplitName,
)
from smartkaksha_ml.entity import (
    DataParams,
    ImageInventoryRecord,
    ManifestRecord,
    PreprocessingReport,
    RemovalReport,
)
from smartkaksha_ml.exception import DataValidationException
from smartkaksha_ml.logger import get_logger
from smartkaksha_ml.utils.image_utils import (
    compute_blur_score,
    compute_brightness_contrast,
    compute_dhash,
    load_image_bgr,
    save_image_bgr_stripped,
    sha256_file,
)

logger = get_logger("data_preprocessing")

_MANIFEST_FIELDNAMES = [f.name for f in fields(ManifestRecord)]


def assign_sessions_to_splits(
    session_to_section: dict[str, str],
    val_split_ratio: float,
    seed: int,
) -> dict[str, SplitName]:
    """Deterministically assign classroom sessions to validation or test splits.

    Groups sessions by section so each section contributes proportionally when
    possible. Guarantees a session never appears in two splits.
    """
    if not session_to_section:
        return {}

    rng = random.Random(seed)
    by_section: dict[str, list[str]] = defaultdict(list)
    for session_id, section_id in sorted(session_to_section.items()):
        by_section[section_id].append(session_id)

    assignments: dict[str, SplitName] = {}
    all_sessions = sorted(session_to_section.keys())

    if len(all_sessions) == 1:
        logger.warning(
            "Only 1 classroom session found; assigning it to 'validation' split and leaving 'test' empty."
        )
        assignments[all_sessions[0]] = SplitName.VALIDATION
        return assignments

    val_sessions: list[str] = []
    test_sessions: list[str] = []

    for section_id in sorted(by_section.keys()):
        sessions = sorted(by_section[section_id])
        rng.shuffle(sessions)
        if len(sessions) == 1:
            # Distribute single-session sections across val/test to balance totals
            if len(val_sessions) <= len(test_sessions):
                val_sessions.append(sessions[0])
            else:
                test_sessions.append(sessions[0])
        else:
            n_val = int(round(len(sessions) * val_split_ratio))
            n_val = max(1, min(len(sessions) - 1, n_val))
            val_sessions.extend(sessions[:n_val])
            test_sessions.extend(sessions[n_val:])

    # Safety: ensure neither split is empty when >= 2 sessions exist
    if not test_sessions and len(val_sessions) >= 2:
        test_sessions.append(val_sessions.pop())
    if not val_sessions and len(test_sessions) >= 2:
        val_sessions.append(test_sessions.pop())

    for sid in val_sessions:
        assignments[sid] = SplitName.VALIDATION
    for sid in test_sessions:
        assignments[sid] = SplitName.TEST

    return assignments


def _write_manifest_csv(path: Path, rows: list[ManifestRecord]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=_MANIFEST_FIELDNAMES)
        writer.writeheader()
        for row in rows:
            writer.writerow(asdict(row))


class DataPreprocessor:
    """Cleans raw images, strips EXIF/GPS metadata, and builds session-split manifests."""

    def __init__(self, data_params: DataParams, seed: int = 42) -> None:
        self.params = data_params
        self.seed = seed
        self.validator = DataValidator(data_params)

    def _check_leakage(self, manifest_rows: list[ManifestRecord]) -> bool:
        """Verify zero session overlap (val vs test) and zero hash overlap (enrollment vs classroom)."""
        val_sessions = {r.session_id for r in manifest_rows if r.split == SplitName.VALIDATION.value and r.session_id}
        test_sessions = {r.session_id for r in manifest_rows if r.split == SplitName.TEST.value and r.session_id}
        if val_sessions & test_sessions:
            raise DataValidationException(
                "Session leakage detected between validation and test splits.",
                context={"overlapping_sessions": sorted(val_sessions & test_sessions)},
            )

        enroll_hashes = {r.sha256 for r in manifest_rows if r.source == ImageSource.ENROLLMENT.value and r.sha256}
        class_hashes = {r.sha256 for r in manifest_rows if r.source == ImageSource.CLASSROOM.value and r.sha256}
        if enroll_hashes & class_hashes:
            raise DataValidationException(
                "Image hash leakage detected between enrollment and classroom splits.",
                context={"overlapping_hash_count": len(enroll_hashes & class_hashes)},
            )
        return True

    def preprocess(
        self,
        raw_dir: Path,
        processed_dir: Path,
        manifests_dir: Path,
        require_eval_consent: bool = True,
        clean_processed: bool = False,
    ) -> PreprocessingReport:
        """Run full preprocessing and emit clean images + split manifests."""
        raw_path = Path(raw_dir)
        proc_path = Path(processed_dir)
        man_path = Path(manifests_dir)

        if not raw_path.exists():
            raise DataValidationException(
                f"Raw directory not found: {raw_path}",
                context={"raw_dir": str(raw_path)},
            )

        if clean_processed and proc_path.exists():
            shutil.rmtree(proc_path)
        proc_path.mkdir(parents=True, exist_ok=True)
        man_path.mkdir(parents=True, exist_ok=True)

        consent_map = load_consent_csv(raw_path / CONSENT_FILE_NAME)
        inventory = self.validator.build_inventory(raw_path, compute_quality=False)

        # Deterministic ordering guarantees repeatable deduplication and manifest rows
        inventory.sort(key=lambda r: r.raw_path)

        skipped_invalid = 0
        skipped_duplicates = 0
        skipped_unconsented = 0
        seen_hashes: set[str] = set()
        kept_records: list[ImageInventoryRecord] = []

        for rec in inventory:
            if not rec.valid:
                skipped_invalid += 1
                continue

            # Consent enforcement for enrollment images
            if rec.source == ImageSource.ENROLLMENT and consent_map:
                c_rec = consent_map.get(rec.student_id)
                if c_rec is None:
                    skipped_unconsented += 1
                    logger.warning(f"Skipping enrollment image without consent record: student_id='{rec.student_id}'")
                    continue
                if c_rec.consent_status != ConsentStatus.GRANTED:
                    skipped_unconsented += 1
                    logger.warning(
                        f"Skipping enrollment image for student_id='{rec.student_id}' "
                        f"(consent_status='{c_rec.consent_status.value}')"
                    )
                    continue
                if c_rec.is_minor and not c_rec.parental_consent:
                    skipped_unconsented += 1
                    logger.warning(
                        f"Skipping enrollment image for minor student_id='{rec.student_id}' "
                        "without parental consent"
                    )
                    continue
                if require_eval_consent and not c_rec.evaluation_consent:
                    skipped_unconsented += 1
                    logger.warning(
                        f"Skipping enrollment image for student_id='{rec.student_id}' "
                        "without evaluation consent"
                    )
                    continue

            if rec.sha256 in seen_hashes:
                skipped_duplicates += 1
                logger.info(f"Deduplicating hash-identical image: {rec.raw_path}")
                continue
            seen_hashes.add(rec.sha256)
            kept_records.append(rec)

        # Build session -> section map for classroom split assignment
        session_to_section: dict[str, str] = {}
        for rec in kept_records:
            if rec.source == ImageSource.CLASSROOM and rec.session_id:
                session_to_section[rec.session_id] = rec.section_id

        session_splits = assign_sessions_to_splits(
            session_to_section=session_to_section,
            val_split_ratio=self.params.val_split_ratio,
            seed=self.seed,
        )

        manifest_rows: list[ManifestRecord] = []
        for rec in kept_records:
            src_file = raw_path / rec.raw_path
            img_bgr, orientation_applied, _ = load_image_bgr(src_file, apply_exif=True)
            h, w = img_bgr.shape[:2]

            # Preserve relative layout and original extension (clean JPEG/PNG copy, full resolution)
            out_rel = Path(rec.raw_path)
            ext = out_rel.suffix.lower()
            out_fmt = "PNG" if ext == ".png" else "JPEG"
            out_file = proc_path / out_rel
            save_image_bgr_stripped(
                img_bgr=img_bgr,
                output_path=out_file,
                fmt=out_fmt,
                jpeg_quality=self.params.jpeg_quality,
            )

            # Quality metrics computed on EXIF-corrected full-res BGR array
            blur = round(compute_blur_score(img_bgr), 4)
            mean_b, std_c = compute_brightness_contrast(img_bgr)
            dhash = compute_dhash(img_bgr)
            processed_sha = sha256_file(out_file)

            if rec.source == ImageSource.ENROLLMENT:
                split_name = SplitName.ENROLLMENT.value
            else:
                split_name = session_splits[rec.session_id].value

            manifest_rows.append(
                ManifestRecord(
                    image_id=rec.image_id,
                    source=rec.source.value,
                    split=split_name,
                    student_id=rec.student_id,
                    section_id=rec.section_id,
                    session_id=rec.session_id,
                    raw_path=rec.raw_path,
                    processed_path=out_rel.as_posix(),
                    sha256=rec.sha256,
                    dhash=dhash,
                    orig_width=rec.width,
                    orig_height=rec.height,
                    width=w,
                    height=h,
                    aspect_ratio=round(w / h, 4) if h > 0 else 0.0,
                    exif_orientation_applied=orientation_applied,
                    gps_stripped=True,
                    color_order=IMAGE_COLOR_FORMAT,
                    blur_score=blur,
                    brightness=round(mean_b, 4),
                    contrast=round(std_c, 4),
                    consent_id=rec.consent_id,
                    consent_status=rec.consent_status,
                    evaluation_consent=rec.evaluation_consent,
                    is_minor=rec.is_minor,
                    parental_consent=rec.parental_consent,
                    condition_tags=rec.condition_tags,
                )
            )
            _ = processed_sha  # reserved for future audit manifest if needed

        leakage_ok = self._check_leakage(manifest_rows)

        # Write per-split manifests and combined manifest
        split_buckets: dict[str, list[ManifestRecord]] = {
            SplitName.ENROLLMENT.value: [],
            SplitName.VALIDATION.value: [],
            SplitName.TEST.value: [],
        }
        for row in manifest_rows:
            split_buckets[row.split].append(row)

        manifest_paths: dict[str, str] = {}
        for split_key, rows in split_buckets.items():
            out_csv = man_path / f"{split_key}.csv"
            _write_manifest_csv(out_csv, rows)
            manifest_paths[split_key] = str(out_csv)

        all_csv = man_path / "all.csv"
        _write_manifest_csv(all_csv, manifest_rows)
        manifest_paths["all"] = str(all_csv)

        split_counts = {k: len(v) for k, v in split_buckets.items()}
        session_counts_by_split = {
            SplitName.ENROLLMENT.value: 0,
            SplitName.VALIDATION.value: len(
                {r.session_id for r in split_buckets[SplitName.VALIDATION.value] if r.session_id}
            ),
            SplitName.TEST.value: len(
                {r.session_id for r in split_buckets[SplitName.TEST.value] if r.session_id}
            ),
        }

        metadata_payload = {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "seed": self.seed,
            "color_order": IMAGE_COLOR_FORMAT,
            "val_split_ratio": self.params.val_split_ratio,
            "total_processed": len(manifest_rows),
            "skipped_duplicates": skipped_duplicates,
            "skipped_invalid": skipped_invalid,
            "skipped_unconsented": skipped_unconsented,
            "split_counts": split_counts,
            "session_counts_by_split": session_counts_by_split,
            "leakage_check_passed": leakage_ok,
        }
        meta_file = man_path / MANIFEST_METADATA_FILE_NAME
        with open(meta_file, "w", encoding="utf-8") as f:
            json.dump(metadata_payload, f, indent=2)
        manifest_paths["metadata"] = str(meta_file)

        logger.info(
            f"Preprocessing complete: processed={len(manifest_rows)}, "
            f"skipped_duplicates={skipped_duplicates}, skipped_invalid={skipped_invalid}, "
            f"skipped_unconsented={skipped_unconsented}, splits={split_counts}"
        )

        return PreprocessingReport(
            total_processed=len(manifest_rows),
            skipped_duplicates=skipped_duplicates,
            skipped_invalid=skipped_invalid,
            skipped_unconsented=skipped_unconsented,
            split_counts=split_counts,
            session_counts_by_split=session_counts_by_split,
            manifest_paths=manifest_paths,
            seed=self.seed,
            leakage_check_passed=leakage_ok,
        )

    def _delete_student_dir(self, base_dir: Path) -> int:
        if not base_dir.exists():
            return 0
        count = sum(1 for p in base_dir.rglob("*") if p.is_file())
        shutil.rmtree(base_dir)
        return count

    def _delete_student_artifacts(self, artifacts_dir: Path, student_id: str) -> int:
        """Delete artifact files or directories scoped to the exact student_id token."""
        if not artifacts_dir.exists() or not student_id:
            return 0
        removed = 0
        import re

        pattern = re.compile(rf"(?<![A-Za-z0-9]){re.escape(student_id)}(?![A-Za-z0-9])")
        for candidate in sorted(artifacts_dir.rglob("*"), key=lambda p: len(p.parts), reverse=True):
            if not candidate.exists():
                continue
            if not pattern.search(candidate.name):
                continue
            if candidate.is_dir():
                removed += sum(1 for p in candidate.rglob("*") if p.is_file())
                shutil.rmtree(candidate)
            elif candidate.is_file():
                candidate.unlink()
                removed += 1
        return removed

    def _mark_consent_withdrawn(self, consent_path: Path, student_id: str) -> bool:
        """Update student's consent row to withdrawn if consent.csv exists."""
        if not consent_path.exists():
            return False
        updated = False
        with open(consent_path, "r", encoding="utf-8", newline="") as f:
            reader = csv.DictReader(f)
            fieldnames = list(reader.fieldnames or [])
            rows = list(reader)

        if not fieldnames or "student_id" not in fieldnames or "consent_status" not in fieldnames:
            return False

        for row in rows:
            if (row.get("student_id") or "").strip() == student_id:
                row["consent_status"] = ConsentStatus.WITHDRAWN.value
                if "evaluation_consent" in row:
                    row["evaluation_consent"] = "false"
                if "attendance_consent" in row:
                    row["attendance_consent"] = "false"
                updated = True

        if updated:
            with open(consent_path, "w", encoding="utf-8", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=fieldnames)
                writer.writeheader()
                writer.writerows(rows)
        return updated

    def remove_student(
        self,
        student_id: str,
        raw_dir: Path,
        processed_dir: Path,
        manifests_dir: Path,
        artifacts_dir: Optional[Path] = None,
        reason: str = "withdrawal",
    ) -> RemovalReport:
        """Erase a student's images and artifacts, log the tombstone, and rebuild manifests."""
        sid = (student_id or "").strip()
        if not sid or "/" in sid or "\\" in sid or ".." in sid:
            raise DataValidationException(
                f"Invalid student_id for removal: '{student_id}'",
                context={"student_id": student_id},
            )

        raw_path = Path(raw_dir)
        proc_path = Path(processed_dir)
        man_path = Path(manifests_dir)

        deleted_raw = self._delete_student_dir(raw_path / RAW_ENROLLMENT_DIR_NAME / sid)
        deleted_processed = self._delete_student_dir(proc_path / RAW_ENROLLMENT_DIR_NAME / sid)
        deleted_artifacts = (
            self._delete_student_artifacts(Path(artifacts_dir), sid) if artifacts_dir is not None else 0
        )
        consent_updated = self._mark_consent_withdrawn(raw_path / CONSENT_FILE_NAME, sid)

        # Append ID-only deletion tombstone so removals can be re-applied after backup restore
        man_path.mkdir(parents=True, exist_ok=True)
        deletion_log_path = man_path / DELETION_LOG_FILE_NAME
        tombstone: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "student_id": sid,
            "reason": reason,
            "deleted_raw_files": deleted_raw,
            "deleted_processed_files": deleted_processed,
            "deleted_artifact_files": deleted_artifacts,
            "consent_updated": consent_updated,
        }
        with open(deletion_log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(tombstone) + "\n")

        # Rebuild split manifests from the remaining consented data
        remaining_rows = 0
        manifests_rebuilt = False
        if raw_path.exists():
            prep_report = self.preprocess(
                raw_dir=raw_path,
                processed_dir=proc_path,
                manifests_dir=man_path,
            )
            remaining_rows = prep_report.total_processed
            manifests_rebuilt = True

        logger.info(
            f"Removed student_id='{sid}': deleted_raw={deleted_raw}, "
            f"deleted_processed={deleted_processed}, deleted_artifacts={deleted_artifacts}, "
            f"consent_updated={consent_updated}, manifests_rebuilt={manifests_rebuilt}"
        )

        return RemovalReport(
            student_id=sid,
            deleted_raw_files=deleted_raw,
            deleted_processed_files=deleted_processed,
            deleted_artifact_files=deleted_artifacts,
            consent_updated=consent_updated,
            manifests_rebuilt=manifests_rebuilt,
            remaining_manifest_rows=remaining_rows,
            deletion_log_path=str(deletion_log_path),
        )
