"""Offline Phase 1 data pipeline stages: validate, preprocess, remove-student."""

from pathlib import Path
from typing import Optional

from smartkaksha_ml.components.data_preprocessing import DataPreprocessor
from smartkaksha_ml.components.data_validation import DataValidator
from smartkaksha_ml.config import ConfigurationManager
from smartkaksha_ml.constants import VALIDATION_REPORT_FILE_NAME
from smartkaksha_ml.entity import (
    PreprocessingReport,
    RemovalReport,
    ValidationReport,
)
from smartkaksha_ml.logger import get_logger

logger = get_logger("pipeline.data")


def run_validation_stage(
    config_manager: ConfigurationManager,
    raw_dir: Optional[Path] = None,
    report_path: Optional[Path] = None,
) -> ValidationReport:
    """Validate raw dataset structure, image integrity, duplicates, and consent."""
    app_cfg = config_manager.get_app_config()
    params = config_manager.get_pipeline_params()

    target_raw = Path(raw_dir) if raw_dir is not None else app_cfg.paths.raw_data_dir
    target_report = (
        Path(report_path)
        if report_path is not None
        else app_cfg.paths.reports_dir / VALIDATION_REPORT_FILE_NAME
    )

    logger.info(f"Starting validation stage on '{target_raw}'")
    validator = DataValidator(params.data)
    return validator.validate(raw_dir=target_raw, report_path=target_report)


def run_preprocessing_stage(
    config_manager: ConfigurationManager,
    raw_dir: Optional[Path] = None,
    processed_dir: Optional[Path] = None,
    manifests_dir: Optional[Path] = None,
    require_eval_consent: bool = True,
    clean_processed: bool = False,
) -> PreprocessingReport:
    """Clean raw images, strip EXIF/GPS metadata, and write session-split manifests."""
    app_cfg = config_manager.get_app_config()
    params = config_manager.get_pipeline_params()

    target_raw = Path(raw_dir) if raw_dir is not None else app_cfg.paths.raw_data_dir
    target_proc = Path(processed_dir) if processed_dir is not None else app_cfg.paths.processed_data_dir
    target_man = Path(manifests_dir) if manifests_dir is not None else app_cfg.paths.manifests_dir

    logger.info(f"Starting preprocessing stage: '{target_raw}' -> '{target_proc}'")
    preprocessor = DataPreprocessor(params.data, seed=params.seed)
    return preprocessor.preprocess(
        raw_dir=target_raw,
        processed_dir=target_proc,
        manifests_dir=target_man,
        require_eval_consent=require_eval_consent,
        clean_processed=clean_processed,
    )


def run_remove_student_stage(
    config_manager: ConfigurationManager,
    student_id: str,
    reason: str = "withdrawal",
    raw_dir: Optional[Path] = None,
    processed_dir: Optional[Path] = None,
    manifests_dir: Optional[Path] = None,
    artifacts_dir: Optional[Path] = None,
) -> RemovalReport:
    """Erase a student's images/artifacts, append tombstone log, and rebuild manifests."""
    app_cfg = config_manager.get_app_config()
    params = config_manager.get_pipeline_params()

    target_raw = Path(raw_dir) if raw_dir is not None else app_cfg.paths.raw_data_dir
    target_proc = Path(processed_dir) if processed_dir is not None else app_cfg.paths.processed_data_dir
    target_man = Path(manifests_dir) if manifests_dir is not None else app_cfg.paths.manifests_dir
    target_art = Path(artifacts_dir) if artifacts_dir is not None else app_cfg.paths.artifacts_dir

    logger.info(f"Starting remove-student stage for student_id='{student_id}', reason='{reason}'")
    preprocessor = DataPreprocessor(params.data, seed=params.seed)
    return preprocessor.remove_student(
        student_id=student_id,
        raw_dir=target_raw,
        processed_dir=target_proc,
        manifests_dir=target_man,
        artifacts_dir=target_art,
        reason=reason,
    )
