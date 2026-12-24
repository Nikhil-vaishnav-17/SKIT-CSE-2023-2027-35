"""Unit tests for shared image I/O, EXIF handling, hashing, and quality utilities."""

from pathlib import Path
import numpy as np
from PIL import Image
import pytest

from smartkaksha_ml.exception import InvalidImageException
from smartkaksha_ml.utils.image_utils import (
    compute_blur_score,
    compute_brightness_contrast,
    compute_dhash,
    find_exact_duplicates,
    find_near_duplicates,
    hamming_distance,
    inspect_image_file,
    load_image_bgr,
    make_detection_copy,
    read_exif_metadata,
    save_image_bgr_stripped,
    sha256_file,
    summarize_numeric_series,
)


def _create_jpeg_with_exif(path: Path, size: tuple[int, int] = (400, 300), orientation: int = 1, gps: bool = False) -> None:
    arr = np.zeros((size[1], size[0], 3), dtype=np.uint8)
    # Distinct RGB corner so BGR order and rotation are verifiable: top-left pure red (255, 0, 0)
    arr[:40, :40] = [255, 0, 0]
    img = Image.fromarray(arr, mode="RGB")
    exif = Image.Exif()
    exif[274] = orientation
    if gps:
        # Minimal GPS IFD tag presence
        exif[34853] = {1: "N", 2: (26, 54, 0)}
    img.save(path, format="JPEG", exif=exif.tobytes(), quality=95)


def test_load_image_bgr_channel_order(tmp_path: Path):
    """Top-left red pixel in RGB image must appear as [0, 0, 255] in BGR."""
    img_path = tmp_path / "red_corner.png"
    rgb = np.zeros((100, 120, 3), dtype=np.uint8)
    rgb[:20, :20] = [255, 10, 20]
    Image.fromarray(rgb, mode="RGB").save(img_path, format="PNG")

    bgr, orientation, had_gps = load_image_bgr(img_path)
    assert bgr.shape == (100, 120, 3)
    assert orientation == 1
    assert had_gps is False
    assert tuple(int(v) for v in bgr[5, 5]) == (20, 10, 255)


def test_exif_orientation_and_gps_stripping(tmp_path: Path):
    """EXIF orientation 6 (90 CW) transposes dimensions and save strips EXIF/GPS."""
    raw_path = tmp_path / "raw_oriented.jpg"
    _create_jpeg_with_exif(raw_path, size=(400, 300), orientation=6, gps=True)

    inspection = inspect_image_file(raw_path)
    assert inspection.decodable is True
    assert inspection.exif_orientation == 6
    assert inspection.has_gps_exif is True
    assert (inspection.width, inspection.height) == (300, 400)

    bgr, orientation, had_gps = load_image_bgr(raw_path, apply_exif=True)
    assert orientation == 6
    assert had_gps is True
    assert bgr.shape[:2] == (400, 300)  # height=400, width=300 after rotation

    out_path = tmp_path / "clean.jpg"
    save_image_bgr_stripped(bgr, out_path, fmt="JPEG", jpeg_quality=95)

    with Image.open(out_path) as clean_img:
        out_orientation, out_gps = read_exif_metadata(clean_img)
        assert out_orientation == 1
        assert out_gps is False


def test_inspect_rejects_disallowed_and_corrupt_files(tmp_path: Path):
    bad_ext = tmp_path / "photo.webp"
    bad_ext.write_bytes(b"not allowed")
    res_ext = inspect_image_file(bad_ext)
    assert res_ext.decodable is False

    corrupt = tmp_path / "corrupt.jpg"
    corrupt.write_bytes(b"definitely not a jpeg")
    res_corrupt = inspect_image_file(corrupt)
    assert res_corrupt.decodable is False


def test_make_detection_copy_preserves_original():
    orig = np.zeros((1000, 2000, 3), dtype=np.uint8)
    small, scale = make_detection_copy(orig, max_side=1000)
    assert scale == pytest.approx(0.5)
    assert small.shape[:2] == (500, 1000)
    assert orig.shape[:2] == (1000, 2000)

    same, same_scale = make_detection_copy(orig, max_side=2500)
    assert same_scale == 1.0
    assert same is orig


def test_blur_brightness_contrast_metrics():
    flat = np.full((120, 120, 3), 100, dtype=np.uint8)
    assert compute_blur_score(flat) == pytest.approx(0.0)
    mean_b, std_c = compute_brightness_contrast(flat)
    assert mean_b == pytest.approx(100.0, abs=0.1)
    assert std_c == pytest.approx(0.0, abs=0.1)

    rng = np.random.default_rng(0)
    sharp = rng.integers(0, 256, size=(120, 120, 3), dtype=np.uint8)
    assert compute_blur_score(sharp) > compute_blur_score(flat)


def test_exact_and_near_duplicate_detection(tmp_path: Path):
    rng = np.random.default_rng(42)
    base_rgb = rng.integers(0, 256, size=(200, 200, 3), dtype=np.uint8)
    # Smooth gradient + distinct texture for stable perceptual hash
    yy, xx = np.mgrid[0:200, 0:200]
    pattern = np.stack([xx, yy, (xx + yy) // 2], axis=-1).astype(np.uint8)

    p1 = tmp_path / "a.png"
    p2 = tmp_path / "b.png"
    p3 = tmp_path / "c.jpg"
    Image.fromarray(pattern, mode="RGB").save(p1, format="PNG")
    Image.fromarray(pattern, mode="RGB").save(p2, format="PNG")
    Image.fromarray(np.clip(pattern.astype(int) + 2, 0, 255).astype(np.uint8), mode="RGB").save(p3, format="JPEG", quality=85)

    bgr1, _, _ = load_image_bgr(p1)
    bgr3, _, _ = load_image_bgr(p3)
    h1, h3 = compute_dhash(bgr1), compute_dhash(bgr3)
    assert hamming_distance(h1, h3) <= 5

    s1, s2, s3 = sha256_file(p1), sha256_file(p2), sha256_file(p3)
    exact = find_exact_duplicates([("a.png", s1), ("b.png", s2), ("c.jpg", s3)])
    assert exact == [["a.png", "b.png"]]

    near = find_near_duplicates([("a.png", s1, h1), ("b.png", s2, h1), ("c.jpg", s3, h3)], max_hamming_distance=5)
    assert any(pair["path_a"] == "a.png" and pair["path_b"] == "c.jpg" for pair in near)

    # Also verify non-RGB shape rejected on save
    with pytest.raises(InvalidImageException):
        save_image_bgr_stripped(base_rgb[:, :, 0], tmp_path / "bad.png")

    stats = summarize_numeric_series([10.0, 20.0, 30.0])
    assert stats["count"] == 3
    assert stats["median"] == 20.0
