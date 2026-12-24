"""SmartKaksha ML CLI Entry Point.

Command-line orchestrator for offline stages (data validation, preprocessing,
enrollment, evaluation, threshold selection, student erasure, and smoke test).
Does NOT run an HTTP server.
"""

import argparse
import sys
from pathlib import Path

# Add src to sys.path if running directly from script directory
sys.path.insert(0, str(Path(__file__).parent / "src"))

from smartkaksha_ml.config import ConfigurationManager
from smartkaksha_ml.components.model_loader import ModelVerifier
from smartkaksha_ml.constants import APP_NAME
from smartkaksha_ml.exception import SmartKakshaException
from smartkaksha_ml.logger import get_logger, setup_logging
from smartkaksha_ml.pipeline.data_pipeline import (
    run_preprocessing_stage,
    run_remove_student_stage,
    run_validation_stage,
)

logger = get_logger("cli")


def cmd_smoke_test(args: argparse.Namespace) -> int:
    """Run sanity checks on configuration, version matching, and directory layout."""
    logger.info("Executing Phase 0 smoke test...")
    try:
        config_mgr = ConfigurationManager(
            config_path=args.config,
            params_path=args.params,
        )
        app_cfg = config_mgr.get_app_config()
        params = config_mgr.get_pipeline_params()

        logger.info(f"Loaded config: environment='{app_cfg.environment}', store='{app_cfg.store.backend}'")
        logger.info(f"Loaded params: seed={params.seed}, model_version='{params.thresholds.model_version}'")

        config_mgr.validate_versions()
        logger.info("Configuration and version checks passed.")

        # Check directory layout
        for path_name, path_val in [
            ("data_dir", app_cfg.paths.data_dir),
            ("models_dir", app_cfg.paths.models_dir),
            ("artifacts_dir", app_cfg.paths.artifacts_dir),
            ("reports_dir", app_cfg.paths.reports_dir),
            ("logs_dir", app_cfg.paths.logs_dir),
        ]:
            path_val.mkdir(parents=True, exist_ok=True)
            logger.info(f"Directory confirmed: {path_name} -> {path_val}")

        print("\n✅ Smoke test passed: Configuration loaded and environment ready.\n")
        return 0
    except SmartKakshaException as e:
        logger.error(f"Smoke test failed: {e}")
        print(f"\n❌ Smoke test failed: {e}\n", file=sys.stderr)
        return 1


def cmd_verify_models(args: argparse.Namespace) -> int:
    """Verify local model weights against committed models/MANIFEST."""
    try:
        config_mgr = ConfigurationManager(config_path=args.config, params_path=args.params)
        app_cfg = config_mgr.get_app_config()

        logger.info(f"Verifying models against manifest: {app_cfg.paths.manifest_file}")
        verifier = ModelVerifier(
            manifest_path=app_cfg.paths.manifest_file,
            models_dir=app_cfg.paths.models_dir,
        )
        results = verifier.verify_all(raise_on_error=False)

        all_ok = True
        for role, status in results.items():
            if status:
                print(f"  [OK] {role}")
            else:
                print(f"  [MISSING/INVALID] {role}")
                all_ok = False

        if all_ok:
            print("\n✅ All declared models verified against checksums.")
            return 0
        else:
            print("\n⚠️  Some models are missing or failed checksum verification.")
            return 1
    except SmartKakshaException as e:
        logger.error(f"Model verification failed: {e}")
        print(f"\n❌ Error during model verification: {e}", file=sys.stderr)
        return 1


def cmd_validate(args: argparse.Namespace) -> int:
    """Validate raw dataset structure, image quality, duplicates, and consent."""
    try:
        config_mgr = ConfigurationManager(config_path=args.config, params_path=args.params)
        report = run_validation_stage(
            config_mgr,
            raw_dir=args.raw_dir,
            report_path=args.report,
        )
        print(
            f"Validation summary: valid={report.is_valid}, scanned={report.total_files_scanned}, "
            f"valid_images={report.valid_image_count}, students={report.student_count}, "
            f"sections={report.section_count}, sessions={report.session_count}, "
            f"errors={report.error_count}, warnings={report.warning_count}"
        )
        return 0 if report.is_valid else 1
    except SmartKakshaException as e:
        logger.error(f"Validation failed: {e}")
        print(f"\nError during validation: {e}\n", file=sys.stderr)
        return 1


def cmd_preprocess(args: argparse.Namespace) -> int:
    """Preprocess raw images (EXIF-orient, GPS-strip, dedup) and generate split manifests."""
    try:
        config_mgr = ConfigurationManager(config_path=args.config, params_path=args.params)
        report = run_preprocessing_stage(
            config_mgr,
            raw_dir=args.raw_dir,
            processed_dir=args.processed_dir,
            manifests_dir=args.manifests_dir,
            require_eval_consent=not args.allow_missing_eval_consent,
            clean_processed=args.clean,
        )
        print(
            f"Preprocessing complete: processed={report.total_processed}, "
            f"skipped_duplicates={report.skipped_duplicates}, "
            f"skipped_invalid={report.skipped_invalid}, "
            f"skipped_unconsented={report.skipped_unconsented}, "
            f"splits={report.split_counts}, "
            f"sessions={report.session_counts_by_split}, "
            f"leakage_check_passed={report.leakage_check_passed}"
        )
        return 0
    except SmartKakshaException as e:
        logger.error(f"Preprocessing failed: {e}")
        print(f"\nError during preprocessing: {e}\n", file=sys.stderr)
        return 1


def cmd_remove_student(args: argparse.Namespace) -> int:
    """Erase a student's images and artifacts, log deletion tombstone, and rebuild manifests."""
    try:
        config_mgr = ConfigurationManager(config_path=args.config, params_path=args.params)
        report = run_remove_student_stage(
            config_mgr,
            student_id=args.student_id,
            reason=args.reason,
            raw_dir=args.raw_dir,
            processed_dir=args.processed_dir,
            manifests_dir=args.manifests_dir,
        )
        print(
            f"Student removed: student_id={report.student_id}, "
            f"deleted_raw={report.deleted_raw_files}, "
            f"deleted_processed={report.deleted_processed_files}, "
            f"deleted_artifacts={report.deleted_artifact_files}, "
            f"consent_updated={report.consent_updated}, "
            f"manifests_rebuilt={report.manifests_rebuilt}, "
            f"remaining_rows={report.remaining_manifest_rows}"
        )
        return 0
    except SmartKakshaException as e:
        logger.error(f"Student removal failed: {e}")
        print(f"\nError during remove-student: {e}\n", file=sys.stderr)
        return 1


def main() -> int:
    """CLI parser setup and dispatch."""
    parser = argparse.ArgumentParser(
        prog="smartkaksha-ml",
        description=f"{APP_NAME} - Offline Pipeline CLI",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to config.yaml (default: config/config.yaml)",
    )
    parser.add_argument(
        "--params",
        type=Path,
        default=None,
        help="Path to params.yaml (default: config/params.yaml)",
    )

    subparsers = parser.add_subparsers(dest="command", help="Available offline stages")

    # smoke-test
    subparsers.add_parser("smoke-test", help="Run local configuration and structure sanity check")

    # verify-models
    subparsers.add_parser("verify-models", help="Verify models against models/MANIFEST")

    # validate
    validate_parser = subparsers.add_parser("validate", help="Validate raw dataset structure and consent")
    validate_parser.add_argument("--raw-dir", type=Path, default=None, help="Override raw data directory")
    validate_parser.add_argument("--report", type=Path, default=None, help="Override validation JSON report path")

    # preprocess
    prep_parser = subparsers.add_parser("preprocess", help="Run image preprocessing and split manifests")
    prep_parser.add_argument("--raw-dir", type=Path, default=None, help="Override raw data directory")
    prep_parser.add_argument("--processed-dir", type=Path, default=None, help="Override processed data directory")
    prep_parser.add_argument("--manifests-dir", type=Path, default=None, help="Override manifests output directory")
    prep_parser.add_argument("--clean", action="store_true", help="Remove existing processed directory before running")
    prep_parser.add_argument(
        "--allow-missing-eval-consent",
        action="store_true",
        help="Allow enrollment photos without evaluation_consent=true (not recommended for eval datasets)",
    )

    # enroll
    enroll_parser = subparsers.add_parser("enroll", help="Enroll approved student photos into gallery")
    enroll_parser.add_argument("--student-id", type=str, help="Target student id")

    # evaluate
    subparsers.add_parser("evaluate", help="Run detection, recognition, and session evaluation")

    # select-thresholds
    subparsers.add_parser("select-thresholds", help="Run joint threshold sweep on validation split")

    # remove-student
    rm_parser = subparsers.add_parser("remove-student", help="Erase student embeddings and data (DPDP)")
    rm_parser.add_argument("--student-id", type=str, required=True, help="Student ID to erase")
    rm_parser.add_argument("--reason", type=str, default="withdrawal", help="Erasure reason logged in tombstone")
    rm_parser.add_argument("--raw-dir", type=Path, default=None, help="Override raw data directory")
    rm_parser.add_argument("--processed-dir", type=Path, default=None, help="Override processed data directory")
    rm_parser.add_argument("--manifests-dir", type=Path, default=None, help="Override manifests output directory")

    args = parser.parse_args()

    # Initialize basic logging
    setup_logging(log_dir=Path("logs"), log_level="INFO")

    if not args.command:
        parser.print_help()
        return 0

    if args.command == "smoke-test":
        return cmd_smoke_test(args)
    elif args.command == "verify-models":
        return cmd_verify_models(args)
    elif args.command == "validate":
        return cmd_validate(args)
    elif args.command == "preprocess":
        return cmd_preprocess(args)
    elif args.command == "remove-student":
        return cmd_remove_student(args)
    elif args.command in ["enroll", "evaluate", "select-thresholds"]:
        logger.info(f"Stage '{args.command}' scheduled for subsequent phases.")
        print(f"Stage '{args.command}' is defined in the roadmap and will be activated in its respective phase.")
        return 0
    else:
        parser.print_help()
        return 1


if __name__ == "__main__":
    sys.exit(main())
