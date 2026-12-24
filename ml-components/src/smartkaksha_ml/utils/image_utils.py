"""Shared image I/O, EXIF handling, hashing, and quality metric utilities.

Uses Pillow + NumPy/SciPy so Phase 1 validation, preprocessing, and EDA run
reliably even in minimal environments without OpenCV. All in-memory color
arrays use BGR channel order to match OpenCV and InsightFace conventions.
"""

import hashlib
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterable, Optional

import numpy as np
from PIL import Image, ImageOps, UnidentifiedImageError
from scipy.signal import convolve2d

from smartkaksha_ml.constants import (
    ALLOWED_IMAGE_EXTENSIONS,
    ALLOWED_IMAGE_FORMATS,
)
from smartkaksha_ml.entity import ImageInspectionResult
from smartkaksha_ml.exception import InvalidImageException


# Standard TIFF/EXIF tag IDs
_EXIF_TAG_ORIENTATION = 274
_EXIF_TAG_GPS_IFD = 34853

# 3x3 discrete Laplacian kernel (matches OpenCV CV_64F default ksize=1)
_LAPLACIAN_KERNEL = np.array(
    [[0.0, 1.0, 0.0], [1.0, -4.0, 1.0], [0.0, 1.0, 0.0]],
    dtype=np.float64,
)


def sha256_bytes(data: bytes) -> str:
    """Compute lowercase hex SHA-256 digest of raw bytes."""
    return hashlib.sha256(data).hexdigest().lower()


def sha256_file(file_path: Path, chunk_size: int = 65536) -> str:
    """Compute lowercase hex SHA-256 digest of a file in streaming chunks."""
    digest = hashlib.sha256()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(chunk_size), b""):
            digest.update(chunk)
    return digest.hexdigest().lower()


def read_exif_metadata(image: Image.Image) -> tuple[int, bool]:
    """Extract (orientation_tag, has_gps_exif) from an opened PIL image."""
    orientation = 1
    has_gps = False
    try:
        exif = image.getexif()
        if exif:
            raw_orientation = exif.get(_EXIF_TAG_ORIENTATION, 1)
            if isinstance(raw_orientation, int) and 1 <= raw_orientation <= 8:
                orientation = raw_orientation
            if _EXIF_TAG_GPS_IFD in exif and exif.get(_EXIF_TAG_GPS_IFD) is not None:
                has_gps = True
            # Also check GPS sub-IFD if supported by Pillow version
            if not has_gps and hasattr(exif, "get_ifd"):
                gps_ifd = exif.get_ifd(_EXIF_TAG_GPS_IFD)
                if gps_ifd:
                    has_gps = True
    except Exception:
        # Malformed EXIF should not block orientation defaulting to 1
        pass
    return orientation, has_gps


def inspect_image_file(file_path: Path) -> ImageInspectionResult:
    """Validate format, decodability, dimensions, and EXIF metadata of an image file."""
    path = Path(file_path)
    ext = path.suffix.lower()

    if not path.exists() or not path.is_file():
        return ImageInspectionResult(
            path=path,
            exists=False,
            decodable=False,
            extension=ext,
            error="File does not exist",
        )

    file_size = path.stat().st_size
    if ext not in ALLOWED_IMAGE_EXTENSIONS:
        return ImageInspectionResult(
            path=path,
            exists=True,
            decodable=False,
            extension=ext,
            file_size_bytes=file_size,
            error=f"Disallowed file extension '{ext}'",
        )

    try:
        with Image.open(path) as img:
            file_format = (img.format or "").upper()
            if file_format not in ALLOWED_IMAGE_FORMATS:
                return ImageInspectionResult(
                    path=path,
                    exists=True,
                    decodable=False,
                    file_format=file_format or None,
                    extension=ext,
                    file_size_bytes=file_size,
                    error=f"Disallowed decoded image format '{file_format}'",
                )
            orientation, has_gps = read_exif_metadata(img)
            # Force full decode to detect truncated/corrupt pixel data
            img.load()
            # Report effective display dimensions after EXIF rotation (orientations 5-8 swap w/h)
            width, height = img.size
            if orientation in (5, 6, 7, 8):
                width, height = height, width
            aspect_ratio = round(width / height, 4) if height > 0 else 0.0
            return ImageInspectionResult(
                path=path,
                exists=True,
                decodable=True,
                file_format=file_format,
                extension=ext,
                width=width,
                height=height,
                aspect_ratio=aspect_ratio,
                file_size_bytes=file_size,
                exif_orientation=orientation,
                has_gps_exif=has_gps,
            )
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError) as exc:
        return ImageInspectionResult(
            path=path,
            exists=True,
            decodable=False,
            extension=ext,
            file_size_bytes=file_size,
            error=f"Failed to decode image: {type(exc).__name__}: {exc}",
        )


def load_image_bgr(file_path: Path, apply_exif: bool = True) -> tuple[np.ndarray, int, bool]:
    """Load an image as a contiguous uint8 BGR NumPy array.

    Returns:
        (image_bgr, exif_orientation_found, had_gps_exif)
    """
    path = Path(file_path)
    if not path.exists():
        raise InvalidImageException(
            f"Image file not found: {path}",
            context={"path": str(path)},
        )
    try:
        with Image.open(path) as img:
            file_format = (img.format or "").upper()
            if file_format not in ALLOWED_IMAGE_FORMATS:
                raise InvalidImageException(
                    f"Unsupported image format '{file_format}' for {path}",
                    context={"path": str(path), "format": file_format},
                )
            orientation, has_gps = read_exif_metadata(img)
            if apply_exif:
                img = ImageOps.exif_transpose(img)
            rgb_img = img.convert("RGB")
            rgb_arr = np.asarray(rgb_img, dtype=np.uint8)
            bgr_arr = np.ascontiguousarray(rgb_arr[:, :, ::-1])
            return bgr_arr, orientation, has_gps
    except InvalidImageException:
        raise
    except Exception as exc:
        raise InvalidImageException(
            f"Failed to load image {path}: {exc}",
            context={"path": str(path)},
            cause=exc,
        )


def save_image_bgr_stripped(
    img_bgr: np.ndarray,
    output_path: Path,
    fmt: Optional[str] = None,
    jpeg_quality: int = 95,
) -> Path:
    """Save a BGR uint8 array to disk with ALL EXIF and GPS metadata stripped."""
    if img_bgr.ndim != 3 or img_bgr.shape[2] != 3:
        raise InvalidImageException(
            f"Expected HxWx3 BGR array, got shape {img_bgr.shape}",
            context={"shape": list(img_bgr.shape)},
        )
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    target_fmt = (fmt or "").upper()
    if not target_fmt:
        target_fmt = "PNG" if out.suffix.lower() == ".png" else "JPEG"
    if target_fmt == "JPG":
        target_fmt = "JPEG"
    if target_fmt not in ALLOWED_IMAGE_FORMATS:
        raise InvalidImageException(
            f"Disallowed output format '{target_fmt}'",
            context={"format": target_fmt, "path": str(out)},
        )

    rgb_arr = np.ascontiguousarray(img_bgr[:, :, ::-1].astype(np.uint8))
    pil_img = Image.fromarray(rgb_arr, mode="RGB")

    # Explicitly omit exif / icc_profile / info so no metadata leaks into output
    if target_fmt == "JPEG":
        pil_img.save(out, format="JPEG", quality=int(jpeg_quality), optimize=True)
    else:
        pil_img.save(out, format="PNG")
    return out


def make_detection_copy(img_bgr: np.ndarray, max_side: int) -> tuple[np.ndarray, float]:
    """Create a downscaled BGR copy for detection without modifying the full-res original.

    Returns:
        (resized_or_original_bgr, scale_factor) where resized_xy = original_xy * scale_factor.
    """
    h, w = img_bgr.shape[:2]
    longest = max(h, w)
    if max_side <= 0 or longest <= max_side:
        return img_bgr, 1.0

    scale = max_side / float(longest)
    new_w = max(1, int(round(w * scale)))
    new_h = max(1, int(round(h * scale)))

    rgb_arr = np.ascontiguousarray(img_bgr[:, :, ::-1])
    resized_rgb = Image.fromarray(rgb_arr, mode="RGB").resize(
        (new_w, new_h),
        resample=Image.Resampling.BILINEAR,
    )
    resized_bgr = np.ascontiguousarray(np.asarray(resized_rgb, dtype=np.uint8)[:, :, ::-1])
    return resized_bgr, scale


def bgr_to_grayscale(img_bgr: np.ndarray) -> np.ndarray:
    """Convert HxWx3 BGR uint8 image to HxW float64 grayscale using ITU-R BT.601 weights."""
    b = img_bgr[:, :, 0].astype(np.float64)
    g = img_bgr[:, :, 1].astype(np.float64)
    r = img_bgr[:, :, 2].astype(np.float64)
    return 0.114 * b + 0.587 * g + 0.299 * r


def compute_blur_score(img_bgr: np.ndarray, max_analysis_side: int = 1024) -> float:
    """Compute Laplacian variance blur score (higher = sharper).

    Downscales only for speed when analysing very large classroom frames;
    use max_analysis_side=0 to evaluate at native resolution (e.g. 112x112 crops).
    """
    working, _ = make_detection_copy(img_bgr, max_analysis_side) if max_analysis_side > 0 else (img_bgr, 1.0)
    gray = bgr_to_grayscale(working)
    if gray.shape[0] < 3 or gray.shape[1] < 3:
        return 0.0
    lap = convolve2d(gray, _LAPLACIAN_KERNEL, mode="valid", boundary="symm")
    return float(np.var(lap))


def compute_brightness_contrast(img_bgr: np.ndarray) -> tuple[float, float]:
    """Return (mean_brightness, contrast_std) on [0, 255] grayscale intensity scale."""
    gray = bgr_to_grayscale(img_bgr)
    return float(np.mean(gray)), float(np.std(gray))


def compute_dhash(img_bgr: np.ndarray, hash_size: int = 8) -> str:
    """Compute perceptual difference hash (dHash) as a lowercase hex string."""
    gray_u8 = np.clip(bgr_to_grayscale(img_bgr), 0, 255).astype(np.uint8)
    pil_gray = Image.fromarray(gray_u8, mode="L").resize(
        (hash_size + 1, hash_size),
        resample=Image.Resampling.BILINEAR,
    )
    pixels = np.asarray(pil_gray, dtype=np.int16)
    diff = pixels[:, 1:] > pixels[:, :-1]
    bits = diff.flatten()
    value = 0
    for bit in bits:
        value = (value << 1) | int(bit)
    hex_len = (hash_size * hash_size + 3) // 4
    return f"{value:0{hex_len}x}"


def hamming_distance(hash_a: str, hash_b: str) -> int:
    """Compute Hamming distance between two hex perceptual hashes."""
    if not hash_a or not hash_b or len(hash_a) != len(hash_b):
        return 10**6
    xor_val = int(hash_a, 16) ^ int(hash_b, 16)
    return xor_val.bit_count()


def find_exact_duplicates(items: Iterable[tuple[str, str]]) -> list[list[str]]:
    """Group keys sharing an identical SHA-256 hash.

    Args:
        items: iterable of (key_or_path, sha256_hex)
    Returns:
        Sorted list of duplicate groups (each group has len >= 2).
    """
    buckets: dict[str, list[str]] = defaultdict(list)
    for key, digest in items:
        if digest:
            buckets[digest].append(key)
    groups = [sorted(keys) for keys in buckets.values() if len(keys) >= 2]
    groups.sort(key=lambda g: g[0])
    return groups


def find_near_duplicates(
    items: Iterable[tuple[str, str, str]],
    max_hamming_distance: int = 5,
) -> list[dict[str, Any]]:
    """Find non-identical pairs whose dHash Hamming distance is within threshold.

    Args:
        items: iterable of (key_or_path, sha256_hex, dhash_hex)
        max_hamming_distance: inclusive upper bound for flagging near duplicates
    Returns:
        List of dicts with path_a, path_b, hamming_distance.
    """
    rows = sorted(
        [(k, s, d) for k, s, d in items if d],
        key=lambda r: r[0],
    )
    pairs: list[dict[str, Any]] = []
    n = len(rows)
    for i in range(n):
        key_a, sha_a, dh_a = rows[i]
        for j in range(i + 1, n):
            key_b, sha_b, dh_b = rows[j]
            if sha_a and sha_b and sha_a == sha_b:
                continue  # already reported as exact duplicate
            dist = hamming_distance(dh_a, dh_b)
            if dist <= max_hamming_distance:
                pairs.append(
                    {
                        "path_a": key_a,
                        "path_b": key_b,
                        "hamming_distance": dist,
                    }
                )
    return pairs


def summarize_numeric_series(values: list[float]) -> dict[str, float]:
    """Compute compact summary statistics for EDA tables."""
    if not values:
        return {"count": 0, "min": 0.0, "p10": 0.0, "median": 0.0, "mean": 0.0, "p90": 0.0, "max": 0.0}
    arr = np.asarray(values, dtype=np.float64)
    return {
        "count": int(arr.size),
        "min": round(float(np.min(arr)), 4),
        "p10": round(float(np.percentile(arr, 10)), 4),
        "median": round(float(np.median(arr)), 4),
        "mean": round(float(np.mean(arr)), 4),
        "p90": round(float(np.percentile(arr, 90)), 4),
        "max": round(float(np.max(arr)), 4),
    }
