from __future__ import annotations

import argparse
import logging
from pathlib import Path
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd
from botocore.exceptions import NoCredentialsError

from .config import AppConfig
from .issue_investigator import IssueInvestigator, is_survey_flagged
from .log_parser import (
    DQReportData,
    LogParser,
    ParquetStatusData,
    RunSummaryData,
    SurveyLogResult,
)
from .report_builder import ReportBuilder
from .s3_service import S3Service, parse_s3_uri
from .survey_finder import ResolvedSurvey, SurveyFinder
from .utils import setup_logging

logger = logging.getLogger(__name__)


def parse_args(args: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Consolidated Bronze-to-Silver Monitoring & Issue Diagnosis CLI."
    )
    parser.add_argument(
        "-b", "--batch-file",
        dest="batch_file",
        required=False,
        help="Path to the batch .txt file containing surveys (default: batch/all_surveys.txt).",
    )
    parser.add_argument(
        "-c", "--config",
        dest="config_path",
        default="config/config.yaml",
        help="Path to configuration YAML file (default: config/config.yaml).",
    )
    parser.add_argument(
        "--base-prefix",
        dest="base_prefix",
        help="Override base Silver S3 prefix.",
    )
    parser.add_argument(
        "--dry-run",
        dest="dry_run",
        action="store_true",
        help="Run in mock/dry-run mode without requiring live AWS credentials.",
    )
    parser.add_argument(
        "-v", "--verbose",
        dest="verbose",
        action="store_true",
        help="Enable debug logging.",
    )
    return parser.parse_args(args)


def run_batch_check(
    batch_file_path: str,
    config: AppConfig,
    s3_service: Optional[S3Service] = None,
) -> Tuple[List[SurveyLogResult], List[Dict[str, Any]], str]:
    """Run consolidated monitoring and issue diagnosis for all surveys in the batch file."""
    start_time = time.monotonic()

    batch_path = Path(batch_file_path)
    if not batch_path.is_file():
        raise FileNotFoundError(f"Batch file not found: {batch_file_path}")

    # 1. Parse batch surveys
    surveys = SurveyFinder.parse_batch_file(str(batch_path))
    total_input = len(surveys)
    logger.info(f"Loaded {total_input} surveys from {batch_path.name}")

    # 2. Setup S3 & Services (read-only)
    if s3_service is None:
        s3_service = S3Service(timeout_seconds=config.execution.s3_timeout_seconds)

    finder = SurveyFinder(
        s3_service=s3_service,
        base_prefix=config.s3.base_prefix,
        candidate_zones=config.s3.candidate_zones,
        prefix_template=config.s3.prefix_template,
    )

    bucket, root_prefix = parse_s3_uri(config.s3.base_prefix)

    parser = LogParser(
        s3_service=s3_service,
        bucket=bucket,
        run_summary_rel_path=config.s3.run_summary_rel_path,
        parquet_dir_rel_path=config.s3.parquet_dir_rel_path,
        dq_report_rel_path=config.s3.dq_report_rel_path,
        expected_parquet_count=config.s3.expected_parquet_count,
    )

    # 3. Primary Monitoring Stage
    results: List[SurveyLogResult] = []
    unprocessed_count = 0

    print("\n=======================================================")
    print(f" Starting verification for batch: {batch_path.name} ({total_input} surveys)")
    print(f" S3 Base: {config.s3.base_prefix}")
    print("=======================================================\n")

    for idx, survey in enumerate(surveys, start=1):
        z_str = survey.zone or "[auto-discover]"
        print(
            f"[{idx}/{total_input}] Checking: Zone={z_str} Phase={survey.phase} Cycle={survey.cycle} UPC={survey.upc} ...",
            end=" ",
            flush=True,
        )
        try:
            resolved = finder.resolve_survey(survey)
            res = parser.process_survey(resolved)
            results.append(res)

            status_flag = (
                "PASS"
                if res.dq_report.status == "PASS" and res.parquet_status.is_18_populated == "YES"
                else "ISSUES_FOUND"
            )
            print(
                f"-> {status_flag} (Zone={resolved.resolved_zone}, 18_parquets={res.parquet_status.is_18_populated}, DQ={res.dq_report.status})"
            )
        except Exception as exc:
            unprocessed_count += 1
            logger.error(f"Unexpected error processing {survey.display_name}: {exc}")
            fallback_resolved = ResolvedSurvey(
                spec=survey,
                resolved_zone=survey.zone,
                full_prefix="",
                found_in_s3=False,
                discovery_method="error",
                discovery_error=str(exc),
            )
            results.append(
                SurveyLogResult(
                    survey=fallback_resolved,
                    run_summary=RunSummaryData(
                        zone=survey.zone or "",
                        phase=survey.phase,
                        cycle=survey.cycle,
                        upc=survey.upc,
                        status="ERROR",
                        error=f"Processing error: {exc}",
                    ),
                    parquet_status=ParquetStatusData(
                        parquet_count=0,
                        is_18_populated="NO",
                        missing_parquets=f"S3_ERROR: {exc}",
                        missing_files=[],
                        s3_error=str(exc),
                        is_red_cell=True,
                    ),
                    dq_report=DQReportData(status="FAIL", fail_count=1, detail=f"{{ Processing error: {exc} }}"),
                )
            )
            print(f"-> ERROR ({exc})")

    # 4. Detailed Issue Diagnosis Stage (Secondary Repo Logic)
    investigator = IssueInvestigator(
        s3_service=s3_service,
        nsv_root=config.s3.resolved_bronze_nsv_root,
        backup_root=config.s3.resolved_bronze_backup_root,
        workers=config.execution.diagnosis_workers,
    )
    issue_rows, diag_errors = investigator.investigate(results)
    unprocessed_count += diag_errors

    # 5. Generate Single Consolidated Excel Workbook in memory & upload to S3 (2 Sheets, No CSVs)
    report_builder = ReportBuilder(results, issue_rows=issue_rows)
    excel_bytes = report_builder.get_excel_bytes()

    clean_root = root_prefix.rstrip("/")
    s3_folder = config.s3.output_folder_name.strip("/")
    s3_key_xlsx = (
        f"{clean_root}/{s3_folder}/{batch_path.stem}.xlsx"
        if clean_root
        else f"{s3_folder}/{batch_path.stem}.xlsx"
    )
    s3_dest_uri = f"s3://{bucket}/{s3_key_xlsx}"

    uploaded = s3_service.upload_bytes(excel_bytes, bucket, s3_key_xlsx)
    if not uploaded:
        raise RuntimeError(f"Failed to upload consolidated Excel report to {s3_dest_uri}")

    elapsed = time.monotonic() - start_time
    print_cli_summary(
        total_input=total_input,
        results=results,
        issue_rows=issue_rows,
        unprocessed_count=unprocessed_count,
        elapsed_seconds=elapsed,
        output_uri=s3_dest_uri,
    )

    return results, issue_rows, s3_dest_uri


def print_cli_summary(
    total_input: int,
    results: List[SurveyLogResult],
    issue_rows: List[Dict[str, Any]],
    unprocessed_count: int,
    elapsed_seconds: float,
    output_uri: str,
) -> None:
    """Display the complete consolidated execution summary."""
    total_processed = len(results)
    all_18_count = sum(1 for r in results if r.parquet_status.is_18_populated == "YES")
    missing_parquet_count = sum(1 for r in results if r.parquet_status.is_18_populated != "YES")
    missing_logs_count = sum(1 for r in results if str(r.run_summary.status).strip().upper() == "MISSING_LOG")
    failed_exec_count = sum(1 for r in results if str(r.run_summary.status).strip().upper() in {"FAILED", "FAILURE"})
    dq_fail_count = sum(1 for r in results if str(r.dq_report.status).strip().upper() == "FAIL")

    # Unique surveys with issues (deduplicated by (zone, phase, cycle, upc))
    unique_issue_keys = {
        (
            str(r.run_summary.zone or r.survey.resolved_zone or r.survey.spec.zone or "").strip().upper(),
            str(r.run_summary.phase or r.survey.spec.phase).strip(),
            str(r.run_summary.cycle or r.survey.spec.cycle).strip(),
            str(r.run_summary.upc or r.survey.spec.upc).strip().upper(),
        )
        for r in results
        if is_survey_flagged(r)
    }

    print("\n" + "=" * 68)
    print(" CONSOLIDATED EXECUTION SUMMARY")
    print("=" * 68)
    print(f" Total input surveys                  : {total_input}")
    print(f" Total surveys processed              : {total_processed}")
    print(f" Surveys with all 18 Parquet files    : {all_18_count}")
    print(f" Surveys with missing Parquet files   : {missing_parquet_count}")
    print(f" Surveys with missing execution logs  : {missing_logs_count}")
    print(f" Surveys with failed execution status : {failed_exec_count}")
    print(f" Surveys with DQ failures             : {dq_fail_count}")
    print(f" Total unique surveys with issues     : {len(unique_issue_keys)}")
    print(f" Total surveys diagnosed              : {len(issue_rows)}")
    print(f" Surveys that could not be processed  : {unprocessed_count}")
    print(f" Total execution time                 : {elapsed_seconds:.2f}s")
    print(f" Primary monitoring report (Sheet 1)  : {output_uri} [Survey Logs Check]")
    print(f" Issue diagnosis report (Sheet 2)     : {output_uri} [Bronze_Silver_Issues]")
    print("=" * 68 + "\n")


def main(cli_args: Optional[List[str]] = None) -> int:
    args = parse_args(cli_args)
    setup_logging(verbose=args.verbose)

    config = AppConfig.load_from_yaml(args.config_path)
    if args.base_prefix:
        config.s3.base_prefix = args.base_prefix

    batch_file = args.batch_file
    if not batch_file:
        default_batch = Path("batch/all_surveys.txt")
        if default_batch.is_file():
            batch_file = str(default_batch)
        else:
            batch_dir = Path("batch")
            candidate_files = sorted(batch_dir.glob("*.txt")) if batch_dir.exists() else []
            if candidate_files:
                batch_file = str(candidate_files[0])
            else:
                logger.error("No batch file specified and no .txt files found in batch/ directory.")
                print("Error: Please provide a batch file using -b or --batch-file <path_to_txt>.")
                return 1
        logger.info(f"No --batch-file specified. Using batch file: {batch_file}")

    try:
        if args.dry_run:
            from unittest.mock import MagicMock
            from .config import EXPECTED_PARQUET_FILES

            mock_s3 = MagicMock(spec=S3Service)
            mock_s3.prefix_exists.return_value = True
            mock_run_summary_df = pd.DataFrame([{
                "started": "11/20/2026 19:55",
                "finished": "11/20/2026 20:22",
                "seconds": 1633,
                "zone": "B",
                "phase": 1,
                "cycle": 2,
                "upc": "N_02001_02008_RJ",
                "status": "SUCCESS",
                "tables": 18,
                "rows": 453822,
                "dq_pass": 144,
                "dq_warn": 0,
                "dq_fail": 0,
                "dq_skip": 4,
                "error": "",
            }])
            mock_dq_df = pd.DataFrame([
                {"section": "Completeness", "check": "null_check", "scope": "tbl", "detail": "ok", "status": "PASS"}
            ])
            mock_s3.read_csv.side_effect = lambda b, k: mock_run_summary_df if "run_summary.csv" in k else mock_dq_df
            mock_s3.list_object_details.return_value = (
                [{"key": f"dlm_kpi_new/{name}", "name": name, "size": 1024} for name in EXPECTED_PARQUET_FILES],
                None,
            )
            mock_s3.upload_bytes.return_value = True

            run_batch_check(batch_file_path=batch_file, config=config, s3_service=mock_s3)
        else:
            run_batch_check(batch_file_path=batch_file, config=config)
        return 0
    except NoCredentialsError:
        print("\n[ERROR] AWS credentials not found!")
        print("Configure AWS credentials via IAM role, `aws configure`, or environment variables,")
        print("or run with `--dry-run` for offline verification.")
        return 1
    except Exception as e:
        logger.exception(f"Execution failed: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
