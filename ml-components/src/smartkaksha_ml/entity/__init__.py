"""SmartKaksha ML Entity Definitions.

Strongly typed dataclasses and Pydantic models for configuration, parameter
tunables, and pipeline result data structures.
"""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from smartkaksha_ml.constants import (
    ARCFACE_EMBEDDING_DIM,
    ARCFACE_INPUT_SIZE,
    BUFFALO_L_PACK_VERSION,
    ConsentStatus,
    DEFAULT_PREPROCESSING_VERSION,
    FaceStatus,
    ImageSource,
    IssueSeverity,
    SessionStudentStatus,
    SplitName,
)


# ==============================================================================
# Configuration Entities
# ==============================================================================

@dataclass
class PathsConfig:
    """Filesystem paths for datasets, models, artifacts, and reports."""
    root_dir: Path
    data_dir: Path
    raw_data_dir: Path
    interim_data_dir: Path
    processed_data_dir: Path
    manifests_dir: Path
    models_dir: Path
    manifest_file: Path
    artifacts_dir: Path
    reports_dir: Path
    logs_dir: Path


@dataclass
class ModelItemConfig:
    """Configuration for an individual ONNX model file."""
    filename: str
    model_name: str
    framework: str
    sha256: str
    role: str


@dataclass
class ModelRegistryConfig:
    """Settings governing Buffalo_l models, execution providers, and threading."""
    pack_version: str
    detector: ModelItemConfig
    recognizer: ModelItemConfig
    device: str  # "cpu" or "gpu"
    intra_op_threads: int
    inter_op_threads: int


@dataclass
class StoreConfig:
    """Vector database or local file store configuration."""
    backend: str  # "file" or "qdrant"
    collection_name: str
    local_store_path: Path
    qdrant_host: Optional[str] = None
    qdrant_port: Optional[int] = 6333
    qdrant_api_key: Optional[str] = None
    qdrant_https: bool = False


@dataclass
class LoggingConfig:
    """Logging destination, rotation, and formatting parameters."""
    level: str
    json_format: bool
    max_bytes: int
    backup_count: int


@dataclass
class ServiceLimitsConfig:
    """HTTP transport restrictions and concurrency thresholds."""
    max_photos_per_request: int
    max_file_size_mb: int
    allowed_extensions: list[str]
    max_concurrent_requests: int


@dataclass
class AppConfig:
    """Composite root application configuration loaded from config.yaml."""
    environment: str
    paths: PathsConfig
    models: ModelRegistryConfig
    store: StoreConfig
    logging: LoggingConfig
    limits: ServiceLimitsConfig


# ==============================================================================
# Parameter Tunables Entities
# ==============================================================================

@dataclass
class DataParams:
    """Tunables for dataset validation, preprocessing, and session-based splitting."""
    min_width: int
    min_height: int
    required_enrollment_photos: int
    min_classroom_photos_per_session: int
    max_classroom_photos_per_session: int
    val_split_ratio: float
    near_duplicate_hamming_threshold: int
    detection_max_side: int
    jpeg_quality: int
    back_row_face_height_target_px: int


@dataclass
class DetectionParams:
    """Tunables for SCRFD-10GF face detection and back-row tiling."""
    input_size: tuple[int, int]
    score_threshold: float
    nms_threshold: float
    min_face_size: int
    enable_tiling: bool
    tile_size: tuple[int, int]
    tile_overlap: float


@dataclass
class AlignmentParams:
    """Tunables for face landmark alignment and quality filters."""
    target_size: tuple[int, int]
    min_blur_score: float
    min_brightness: float
    max_brightness: float
    min_eye_distance: float
    max_yaw_degrees: float
    max_pitch_degrees: float
    max_roll_degrees: float


@dataclass
class EnrollmentParams:
    """Strict pre-approval checks for student 5-photo enrollment."""
    required_photo_count: int
    consistency_min: float
    dedup_threshold: float


@dataclass
class ThresholdParams:
    """Tuned cosine similarity thresholds versioned with models."""
    threshold_version: str
    model_version: str
    preprocessing_version: str
    accept_threshold: float
    review_threshold: float
    margin_threshold: float


@dataclass
class PipelineParams:
    """Composite parameters loaded from params.yaml."""
    seed: int
    data: DataParams
    detection: DetectionParams
    alignment: AlignmentParams
    enrollment: EnrollmentParams
    thresholds: ThresholdParams


# ==============================================================================
# Pipeline Result & Biometric Entities
# ==============================================================================

@dataclass
class BoundingBox:
    """2D Bounding box for a detected face [x1, y1, x2, y2]."""
    x1: float
    y1: float
    x2: float
    y2: float

    @property
    def width(self) -> float:
        return max(0.0, self.x2 - self.x1)

    @property
    def height(self) -> float:
        return max(0.0, self.y2 - self.y1)

    @property
    def area(self) -> float:
        return self.width * self.height


@dataclass
class Point2D:
    """A 2D coordinate on an image."""
    x: float
    y: float


@dataclass
class Landmarks5:
    """Five facial landmarks in original image coordinates."""
    left_eye: Point2D
    right_eye: Point2D
    nose: Point2D
    left_mouth: Point2D
    right_mouth: Point2D

    def as_list(self) -> list[tuple[float, float]]:
        return [
            (self.left_eye.x, self.left_eye.y),
            (self.right_eye.x, self.right_eye.y),
            (self.nose.x, self.nose.y),
            (self.left_mouth.x, self.left_mouth.y),
            (self.right_mouth.x, self.right_mouth.y),
        ]


@dataclass
class QualityFlags:
    """Quality assessment output for an aligned face crop."""
    is_valid: bool
    face_height_px: float
    blur_score: float
    brightness: float
    skip_reason: Optional[str] = None


@dataclass
class DetectedFace:
    """Face detected by SCRFD in a classroom or enrollment photo."""
    face_id: str
    photo_index: int
    bbox: BoundingBox
    confidence: float
    landmarks: Landmarks5
    quality: Optional[QualityFlags] = None


@dataclass
class FaceEmbedding:
    """ArcFace 512-dimensional normalized embedding."""
    face_id: str
    vector: list[float]  # 512 floats
    raw_norm: float
    model_version: str = BUFFALO_L_PACK_VERSION
    preprocessing_version: str = DEFAULT_PREPROCESSING_VERSION


@dataclass
class CandidateMatch:
    """Candidate match with cosine similarity score."""
    student_id: str
    similarity: float


@dataclass
class FaceMatchResult:
    """Matching verdict for an individual detected face."""
    face_id: str
    photo_index: int
    bbox: BoundingBox
    status: FaceStatus
    student_id: Optional[str] = None
    similarity: Optional[float] = None
    top_candidates: list[CandidateMatch] = field(default_factory=list)
    skip_reason: Optional[str] = None


@dataclass
class StudentSessionSummary:
    """Overall attendance verdict for a single student on the roster."""
    student_id: str
    status: SessionStudentStatus
    best_similarity: Optional[float] = None
    matched_photo_index: Optional[int] = None
    matched_face_id: Optional[str] = None


@dataclass
class SessionInferenceResult:
    """Complete result returned by the service facade for an attendance session."""
    session_id: str
    face_decisions: list[FaceMatchResult]
    roster_summaries: list[StudentSessionSummary]
    model_version: str
    gallery_version: str
    threshold_version: str
    timings_ms: dict[str, float]
    counts: dict[str, int]
    request_id: str


# ==============================================================================
# Dataset, Consent, Validation & Manifest Entities (Phase 1)
# ==============================================================================

@dataclass
class RosterRecord:
    """Student row exported from PostgreSQL roster (IDs only, no names)."""
    student_id: str
    section_id: str
    branch: str = ""
    status: str = "active"


@dataclass
class ConsentRecord:
    """Consent state linked to a student ID (DPDP compliance)."""
    student_id: str
    consent_id: str
    consent_status: ConsentStatus
    attendance_consent: bool
    evaluation_consent: bool
    is_minor: bool = False
    parental_consent: bool = False
    recorded_at: str = ""

    @property
    def is_eligible_for_evaluation(self) -> bool:
        """True only when consent is granted, evaluation is allowed, and minors have parental consent."""
        if self.consent_status != ConsentStatus.GRANTED:
            return False
        if not self.evaluation_consent:
            return False
        if self.is_minor and not self.parental_consent:
            return False
        return True


@dataclass
class ImageInspectionResult:
    """Metadata and decode status gathered from a raw image file."""
    path: Path
    exists: bool
    decodable: bool
    file_format: Optional[str] = None
    extension: str = ""
    width: int = 0
    height: int = 0
    aspect_ratio: float = 0.0
    file_size_bytes: int = 0
    exif_orientation: int = 1
    has_gps_exif: bool = False
    error: Optional[str] = None


@dataclass
class ImageInventoryRecord:
    """Combined image inventory and quality metrics for validation and EDA."""
    image_id: str
    source: ImageSource
    raw_path: str
    student_id: str = ""
    section_id: str = ""
    session_id: str = ""
    file_format: str = ""
    width: int = 0
    height: int = 0
    aspect_ratio: float = 0.0
    file_size_bytes: int = 0
    exif_orientation: int = 1
    has_gps_exif: bool = False
    sha256: str = ""
    dhash: str = ""
    blur_score: float = 0.0
    brightness: float = 0.0
    contrast: float = 0.0
    consent_id: str = ""
    consent_status: str = ""
    evaluation_consent: bool = False
    is_minor: bool = False
    parental_consent: bool = False
    condition_tags: str = ""
    valid: bool = True


@dataclass
class ValidationIssue:
    """A single validation error or warning (references IDs/paths only, never PII)."""
    code: str
    severity: IssueSeverity
    message: str
    path: str = ""
    student_id: str = ""
    section_id: str = ""
    session_id: str = ""


@dataclass
class ValidationReport:
    """Aggregate report produced by DataValidator."""
    is_valid: bool
    raw_dir: str
    total_files_scanned: int
    valid_image_count: int
    enrollment_image_count: int
    classroom_image_count: int
    student_count: int
    section_count: int
    session_count: int
    exact_duplicate_groups: list[list[str]]
    near_duplicate_pairs: list[dict[str, Any]]
    issues: list[ValidationIssue]
    error_count: int
    warning_count: int
    summary_stats: dict[str, Any] = field(default_factory=dict)


@dataclass
class ManifestRecord:
    """Row written to split manifests linking cleaned images with metadata and consent."""
    image_id: str
    source: str
    split: str
    student_id: str
    section_id: str
    session_id: str
    raw_path: str
    processed_path: str
    sha256: str
    dhash: str
    orig_width: int
    orig_height: int
    width: int
    height: int
    aspect_ratio: float
    exif_orientation_applied: int
    gps_stripped: bool
    color_order: str
    blur_score: float
    brightness: float
    contrast: float
    consent_id: str
    consent_status: str
    evaluation_consent: bool
    is_minor: bool
    parental_consent: bool
    condition_tags: str = ""


@dataclass
class PreprocessingReport:
    """Aggregate outcome of preprocessing and split manifest generation."""
    total_processed: int
    skipped_duplicates: int
    skipped_invalid: int
    skipped_unconsented: int
    split_counts: dict[str, int]
    session_counts_by_split: dict[str, int]
    manifest_paths: dict[str, str]
    seed: int
    leakage_check_passed: bool


@dataclass
class RemovalReport:
    """Outcome of erasing a student's data and rebuilding manifests."""
    student_id: str
    deleted_raw_files: int
    deleted_processed_files: int
    deleted_artifact_files: int
    consent_updated: bool
    manifests_rebuilt: bool
    remaining_manifest_rows: int
    deletion_log_path: str


