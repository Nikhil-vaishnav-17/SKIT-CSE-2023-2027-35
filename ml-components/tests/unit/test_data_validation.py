"""Unit tests for DataValidator (Phase 1, sections 3.1 & 3.2)."""

import json
from pathlib import Path
import numpy as np
from PIL import Image

from smartkaksha_ml.components.data_validation import DataValidator
from smartkaksha_ml.entity import DataParams


def _default_data_params() -> DataParams:
    return DataParams(
        min_width=320,
        min_height=240,
        required_enrollment_photos=5,
        min_classroom_photos_per_session=1,
        max_classroom_photos_per_session=3,
        val_split_ratio=0.5,
        near_duplicate_hamming_threshold=5,
        detection_max_side=1280,
        jpeg_quality=95,
        back_row_face_height_target_px=40,
    )


def _save_unique_image(path: Path, seed: int, size: tuple[int, int] = (400, 300), fmt: str = "JPEG") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(seed)
    arr = rng.integers(0, 256, size=(size[1], size[0], 3), dtype=np.uint8)
    Image.fromarray(arr, mode="RGB").save(path, format=fmt)


def _build_valid_raw_dataset(raw_dir: Path) -> None:
    raw_dir.mkdir(parents=True, exist_ok=True)
    (raw_dir / "roster.csv").write_text(
        "student_id,section_id,branch,status\n"
        "S001,SEC_A,CSE,active\n"
        "S002,SEC_A,CSE,active\n",
        encoding="utf-8",
    )
    (raw_dir / "consent.csv").write_text(
        "student_id,consent_id,consent_status,attendance_consent,evaluation_consent,is_minor,parental_consent\n"
        "S001,C001,granted,true,true,false,false\n"
        "S002,C002,granted,true,true,true,true\n",
        encoding="utf-8",
    )
    (raw_dir / "metadata.csv").write_text(
        "rel_path,condition_tags\n"
        "enrollment/S001/01.jpg,glasses\n"
        "classroom/SEC_A/SESS_1/p1.jpg,low_light;backlit\n",
        encoding="utf-8",
    )
    for idx in range(5):
        _save_unique_image(raw_dir / f"enrollment/S001/0{idx + 1}.jpg", seed=10 + idx)
        _save_unique_image(raw_dir / f"enrollment/S002/0{idx + 1}.jpg", seed=20 + idx)
    _save_unique_image(raw_dir / "classroom/SEC_A/SESS_1/p1.jpg", seed=100)
    _save_unique_image(raw_dir / "classroom/SEC_A/SESS_2/p1.jpg", seed=200)


def test_validate_valid_dataset(tmp_path: Path):
    raw_dir = tmp_path / "raw"
    report_path = tmp_path / "reports/validation.json"
    _build_valid_raw_dataset(raw_dir)

    validator = DataValidator(_default_data_params())
    report = validator.validate(raw_dir, report_path=report_path)

    assert report.is_valid is True
    assert report.error_count == 0
    assert report.valid_image_count == 12
    assert report.student_count == 2
    assert report.section_count == 1
    assert report.session_count == 2
    assert report.summary_stats["condition_tag_counts"]["glasses"] == 1
    assert report.summary_stats["condition_tag_counts"]["low_light"] == 1
    assert report_path.exists()
    persisted = json.loads(report_path.read_text(encoding="utf-8"))
    assert persisted["is_valid"] is True


def test_validate_flags_missing_photos_unmapped_folder_and_minor_consent(tmp_path: Path):
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    (raw_dir / "roster.csv").write_text("student_id,section_id\nS001,SEC_A\n", encoding="utf-8")
    (raw_dir / "consent.csv").write_text(
        "student_id,consent_status,evaluation_consent,is_minor,parental_consent\n"
        "S001,granted,true,true,false\n",
        encoding="utf-8",
    )
    # Only 3 valid photos (expected 5) + 1 low-res + 1 corrupt
    for idx in range(3):
        _save_unique_image(raw_dir / f"enrollment/S001/0{idx + 1}.jpg", seed=idx)
    _save_unique_image(raw_dir / "enrollment/S001/low.jpg", seed=99, size=(100, 100))
    (raw_dir / "enrollment/S001/bad.jpg").write_bytes(b"corrupt")
    # Unmapped student folder
    for idx in range(5):
        _save_unique_image(raw_dir / f"enrollment/S999/0{idx + 1}.jpg", seed=50 + idx)

    validator = DataValidator(_default_data_params())
    report = validator.validate(raw_dir)
    codes = {i.code for i in report.issues}

    assert report.is_valid is False
    assert "MISSING_PARENTAL_CONSENT" in codes
    assert "INVALID_ENROLLMENT_PHOTO_COUNT" in codes
    assert "LOW_RESOLUTION" in codes
    assert "INVALID_IMAGE" in codes
    assert "UNMAPPED_STUDENT_FOLDER" in codes
