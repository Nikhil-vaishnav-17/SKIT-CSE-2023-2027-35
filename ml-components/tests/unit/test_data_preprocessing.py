"""Unit tests for DataPreprocessor, session-based splits, and student erasure."""

import csv
import json
from pathlib import Path
import numpy as np
from PIL import Image

from smartkaksha_ml.components.data_preprocessing import (
    DataPreprocessor,
    assign_sessions_to_splits,
)
from smartkaksha_ml.constants import DELETION_LOG_FILE_NAME, SplitName
from smartkaksha_ml.entity import DataParams
from smartkaksha_ml.utils.image_utils import read_exif_metadata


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


def _save_photo(path: Path, seed: int, size: tuple[int, int] = (640, 480), orientation: int = 1, gps: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(seed)
    arr = rng.integers(0, 256, size=(size[1], size[0], 3), dtype=np.uint8)
    img = Image.fromarray(arr, mode="RGB")
    exif = Image.Exif()
    exif[274] = orientation
    if gps:
        exif[34853] = {1: "N", 2: (26, 54, 0)}
    img.save(path, format="JPEG", exif=exif.tobytes(), quality=95)


def test_assign_sessions_to_splits_is_deterministic_and_leak_free():
    sessions = {
        "SESS_1": "SEC_A",
        "SESS_2": "SEC_A",
        "SESS_3": "SEC_A",
        "SESS_4": "SEC_A",
        "SESS_5": "SEC_B",
        "SESS_6": "SEC_B",
    }
    a = assign_sessions_to_splits(sessions, val_split_ratio=0.5, seed=42)
    b = assign_sessions_to_splits(sessions, val_split_ratio=0.5, seed=42)
    assert a == b
    assert SplitName.VALIDATION in a.values()
    assert SplitName.TEST in a.values()
    assert set(a.keys()) == set(sessions.keys())


def test_preprocess_dedups_strips_exif_preserves_res_and_enforces_consent(tmp_path: Path):
    raw_dir = tmp_path / "raw"
    proc_dir = tmp_path / "processed"
    man_dir = tmp_path / "manifests"
    raw_dir.mkdir()

    (raw_dir / "roster.csv").write_text(
        "student_id,section_id\nS1,SEC_A\nS2,SEC_A\nS10,SEC_A\n",
        encoding="utf-8",
    )
    (raw_dir / "consent.csv").write_text(
        "student_id,consent_id,consent_status,attendance_consent,evaluation_consent,is_minor,parental_consent\n"
        "S1,C1,granted,true,true,false,false\n"
        "S2,C2,granted,true,false,false,false\n"  # no eval consent -> skipped
        "S10,C10,granted,true,true,false,false\n",
        encoding="utf-8",
    )

    # S1: 5 photos, first one rotated + GPS EXIF, plus 1 exact duplicate
    _save_photo(raw_dir / "enrollment/S1/01.jpg", seed=1, size=(640, 480), orientation=6, gps=True)
    for idx in range(2, 6):
        _save_photo(raw_dir / f"enrollment/S1/0{idx}.jpg", seed=idx)
    (raw_dir / "enrollment/S1/01_dup.jpg").write_bytes((raw_dir / "enrollment/S1/01.jpg").read_bytes())

    # S2: no evaluation consent
    for idx in range(1, 6):
        _save_photo(raw_dir / f"enrollment/S2/0{idx}.jpg", seed=20 + idx)

    # S10: valid consented student (verifies remove_student(S1) won't touch S10!)
    for idx in range(1, 6):
        _save_photo(raw_dir / f"enrollment/S10/0{idx}.jpg", seed=40 + idx)

    # Classroom: 2 sessions, 2 photos each
    _save_photo(raw_dir / "classroom/SEC_A/SESS_1/p1.jpg", seed=101, size=(800, 600))
    _save_photo(raw_dir / "classroom/SEC_A/SESS_1/p2.jpg", seed=102, size=(800, 600))
    _save_photo(raw_dir / "classroom/SEC_A/SESS_2/p1.jpg", seed=201, size=(800, 600))
    _save_photo(raw_dir / "classroom/SEC_A/SESS_2/p2.jpg", seed=202, size=(800, 600))

    prep = DataPreprocessor(_default_data_params(), seed=42)
    report = prep.preprocess(raw_dir, proc_dir, man_dir)

    assert report.leakage_check_passed is True
    assert report.skipped_duplicates == 1
    assert report.skipped_unconsented == 5
    assert report.split_counts["enrollment"] == 10  # S1 (5) + S10 (5)
    assert report.split_counts["validation"] == 2
    assert report.split_counts["test"] == 2
    assert report.session_counts_by_split["validation"] == 1
    assert report.session_counts_by_split["test"] == 1

    # Verify processed S1/01.jpg kept full transposed resolution and stripped GPS/EXIF
    proc_01 = proc_dir / "enrollment/S1/01.jpg"
    with Image.open(proc_01) as im:
        assert im.size == (480, 640)
        ori, gps = read_exif_metadata(im)
        assert ori == 1
        assert gps is False

    # Verify manifests have consent linkage
    with open(man_dir / "enrollment.csv", "r", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert all(r["consent_status"] == "granted" and r["evaluation_consent"] == "True" for r in rows)
    assert all(r["gps_stripped"] == "True" and r["color_order"] == "BGR" for r in rows)

    # Create student-scoped artifacts to confirm exact token deletion
    art_dir = tmp_path / "artifacts"
    (art_dir / "crops").mkdir(parents=True)
    (art_dir / "crops/crop_S1_01.png").write_bytes(b"s1")
    (art_dir / "crops/crop_S10_01.png").write_bytes(b"s10")

    rm_report = prep.remove_student(
        student_id="S1",
        raw_dir=raw_dir,
        processed_dir=proc_dir,
        manifests_dir=man_dir,
        artifacts_dir=art_dir,
        reason="withdrawal",
    )
    assert rm_report.deleted_raw_files == 6
    assert rm_report.deleted_processed_files == 5
    assert rm_report.deleted_artifact_files == 1
    assert rm_report.consent_updated is True
    assert rm_report.manifests_rebuilt is True
    assert not (art_dir / "crops/crop_S1_01.png").exists()
    assert (art_dir / "crops/crop_S10_01.png").exists()
    assert (proc_dir / "enrollment/S10/01.jpg").exists()

    # Deletion tombstone logged
    tombstones = (man_dir / DELETION_LOG_FILE_NAME).read_text(encoding="utf-8").strip().splitlines()
    assert len(tombstones) == 1
    assert json.loads(tombstones[0])["student_id"] == "S1"

    # Rebuilt enrollment manifest contains only S10
    with open(man_dir / "enrollment.csv", "r", encoding="utf-8") as f:
        remaining = list(csv.DictReader(f))
    assert {r["student_id"] for r in remaining} == {"S10"}
