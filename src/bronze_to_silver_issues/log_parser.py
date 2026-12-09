from __future__ import annotations

from dataclasses import dataclass, field
import logging
from typing import Any, Dict, List, Sequence
import pandas as pd

from .config import EXPECTED_PARQUET_FILES
from .s3_service import S3Service
from .survey_finder import ResolvedSurvey

logger = logging.getLogger(__name__)


@dataclass
class RunSummaryData:
    started: str = ""
    finished: str = ""
    seconds: str = ""
    zone: str = ""
    phase: str = ""
    cycle: str = ""
    upc: str = ""
    status: str = ""
    tables: str = ""
    rows: str = ""
    dq_pass: str = ""
    dq_warn: str = ""
    dq_fail: str = ""
    dq_skip: str = ""
    error: str = ""


@dataclass
class ParquetStatusData:
    parquet_count: int = 0
    is_18_populated: str = "NO"  # "YES" if all 18 expected filenames exist else "NO"
    missing_parquets: str = ", ".join(EXPECTED_PARQUET_FILES)
    missing_files: List[str] = field(default_factory=lambda: list(EXPECTED_PARQUET_FILES))
    extra_files: List[str] = field(default_factory=list)
    zero_byte_files: List[str] = field(default_factory=list)
    silver_files: List[Dict[str, Any]] = field(default_factory=list)
    s3_error: str = ""
    is_red_cell: bool = True


@dataclass
class DQReportData:
    status: str = "PASS"  # "PASS" or "FAIL"
    fail_count: int = 0
    section: str = ""
    check: str = ""
    scope: str = ""
    detail: str = ""


@dataclass
class SurveyLogResult:
    survey: ResolvedSurvey
    run_summary: RunSummaryData = field(default_factory=RunSummaryData)
    parquet_status: ParquetStatusData = field(default_factory=ParquetStatusData)
    dq_report: DQReportData = field(default_factory=DQReportData)

    def to_row_dict(self) -> Dict[str, Any]:
        """Convert result to a flat dict matching the primary monitoring report columns."""
        return {
            "started": self.run_summary.started,
            "finished": self.run_summary.finished,
            "seconds": self.run_summary.seconds,
            "zone": self.run_summary.zone,
            "phase": self.run_summary.phase,
            "cycle": self.run_summary.cycle,
            "upc": self.run_summary.upc,
            "status": self.run_summary.status,
            "tables": self.run_summary.tables,
            "rows": self.run_summary.rows,
            "dq_pass": self.run_summary.dq_pass,
            "dq_warn": self.run_summary.dq_warn,
            "dq_fail": self.run_summary.dq_fail,
            "dq_skip": self.run_summary.dq_skip,
            "error": self.run_summary.error,
            "18 parquets": self.parquet_status.is_18_populated,
            "Missing parquets": self.parquet_status.missing_parquets,
            "status_dq": self.dq_report.status,
            "fail_count": self.dq_report.fail_count,
            "section": self.dq_report.section,
            "check": self.dq_report.check,
            "scope": self.dq_report.scope,
            "detail": self.dq_report.detail,
        }


def format_bracket_list(values: List[str]) -> str:
    """Format a list of strings into `{ val1 : val2 }`."""
    cleaned = [str(v).strip() for v in values if v is not None and str(v).strip() != ""]
    if not cleaned:
        return ""
    joined = " : ".join(cleaned)
    return f"{{ {joined} }}"


class LogParser:
    """Fetches and parses run_summary.csv, dlm_kpi_new/*.parquet, and dq_report.csv for a survey."""

    def __init__(
        self,
        s3_service: S3Service,
        bucket: str,
        run_summary_rel_path: str = "dlm_logs/run_summary.csv",
        parquet_dir_rel_path: str = "dlm_kpi_new/",
        dq_report_rel_path: str = "dlm_logs/dq_report.csv",
        expected_parquet_count: int = len(EXPECTED_PARQUET_FILES),
        expected_parquet_files: Sequence[str] = EXPECTED_PARQUET_FILES,
    ):
        self.s3_service = s3_service
        self.bucket = bucket
        self.run_summary_rel_path = run_summary_rel_path.lstrip("/")
        self.parquet_dir_rel_path = parquet_dir_rel_path.lstrip("/")
        self.dq_report_rel_path = dq_report_rel_path.lstrip("/")
        self.expected_parquet_count = expected_parquet_count
        self.expected_parquet_files = list(expected_parquet_files)

    def process_survey(self, resolved_survey: ResolvedSurvey) -> SurveyLogResult:
        """Inspect all logs and files for a resolved survey."""
        spec = resolved_survey.spec
        prefix = resolved_survey.full_prefix.rstrip("/") + "/"
        zone_str = resolved_survey.resolved_zone or spec.zone or ""

        if resolved_survey.discovery_method == "error":
            err_msg = resolved_survey.discovery_error or "S3 discovery error"
            return SurveyLogResult(
                survey=resolved_survey,
                run_summary=RunSummaryData(
                    zone=zone_str,
                    phase=spec.phase,
                    cycle=spec.cycle,
                    upc=spec.upc,
                    status="ERROR",
                    error=f"S3 discovery error: {err_msg}",
                ),
                parquet_status=ParquetStatusData(
                    parquet_count=0,
                    is_18_populated="NO",
                    missing_parquets=f"S3_ERROR: {err_msg}",
                    missing_files=[],
                    s3_error=err_msg,
                    is_red_cell=True,
                ),
                dq_report=DQReportData(status="FAIL", fail_count=1, detail=f"{{ S3 discovery error: {err_msg} }}"),
            )

        if not resolved_survey.found_in_s3:
            logger.warning(f"Survey prefix not found in S3: s3://{self.bucket}/{prefix}")
            return SurveyLogResult(
                survey=resolved_survey,
                run_summary=RunSummaryData(
                    zone=zone_str,
                    phase=spec.phase,
                    cycle=spec.cycle,
                    upc=spec.upc,
                    status="NOT_FOUND",
                    error="Survey prefix not found in candidate zones",
                ),
                parquet_status=ParquetStatusData(
                    parquet_count=0,
                    is_18_populated="NO",
                    missing_parquets=", ".join(self.expected_parquet_files),
                    missing_files=list(self.expected_parquet_files),
                    is_red_cell=True,
                ),
                dq_report=DQReportData(status="FAIL", fail_count=1, detail="{ Survey prefix not found }"),
            )

        # 1. Parse run_summary.csv
        run_summary_key = f"{prefix}{self.run_summary_rel_path}"
        run_summary_data = self._parse_run_summary(run_summary_key, zone_str, spec.phase, spec.cycle, spec.upc)

        # 2. Check exact 18 expected *.parquet files in dlm_kpi_new/
        parquet_prefix = f"{prefix}{self.parquet_dir_rel_path}"
        parquet_status = self._check_parquet_files(parquet_prefix)

        # 3. Parse dq_report.csv
        dq_report_key = f"{prefix}{self.dq_report_rel_path}"
        dq_report_data = self._parse_dq_report(dq_report_key)

        return SurveyLogResult(
            survey=resolved_survey,
            run_summary=run_summary_data,
            parquet_status=parquet_status,
            dq_report=dq_report_data,
        )

    def _parse_run_summary(self, key: str, default_zone: str, phase: str, cycle: str, upc: str) -> RunSummaryData:
        """Parse run_summary.csv file."""
        df = self.s3_service.read_csv(self.bucket, key)
        if df is None or df.empty:
            return RunSummaryData(
                zone=default_zone,
                phase=phase,
                cycle=cycle,
                upc=upc,
                status="MISSING_LOG",
                error=f"run_summary.csv missing at {key}",
            )

        df.columns = [str(c).strip().lower() for c in df.columns]
        last_row = df.iloc[-1]

        def get_val(col_names: List[str], default: str = "") -> str:
            for c in col_names:
                if c in df.columns:
                    val = last_row[c]
                    if pd.notna(val):
                        if isinstance(val, float) and val.is_integer():
                            return str(int(val))
                        return str(val).strip()
            return default

        return RunSummaryData(
            started=get_val(["started", "start_time", "start_date"]),
            finished=get_val(["finished", "end_time", "finish_time", "end_date"]),
            seconds=get_val(["seconds", "duration", "duration_seconds", "elapsed"]),
            zone=get_val(["zone"], default_zone),
            phase=get_val(["phase"], phase),
            cycle=get_val(["cycle"], cycle),
            upc=get_val(["upc"], upc),
            status=get_val(["status", "run_status"], "UNKNOWN"),
            tables=get_val(["tables", "table_count", "tables_processed"]),
            rows=get_val(["rows", "row_count", "total_rows"]),
            dq_pass=get_val(["dq_pass", "dq_passed", "pass_count"]),
            dq_warn=get_val(["dq_warn", "dq_warning", "warn_count"]),
            dq_fail=get_val(["dq_fail", "dq_failed", "fail_count"]),
            dq_skip=get_val(["dq_skip", "dq_skipped", "skip_count"]),
            error=get_val(["error", "error_message", "error_desc", "exception"], ""),
        )

    def _check_parquet_files(self, parquet_prefix: str) -> ParquetStatusData:
        """Validate exact filenames of the 18 expected Parquet files under dlm_kpi_new/."""
        if hasattr(self.s3_service, "list_object_details"):
            details, err = self.s3_service.list_object_details(self.bucket, parquet_prefix, suffix=".parquet")
            if err:
                return ParquetStatusData(
                    parquet_count=0,
                    is_18_populated="NO",
                    missing_parquets=f"S3_ERROR: {err}",
                    missing_files=[],
                    s3_error=err,
                    is_red_cell=True,
                )
        else:
            keys = self.s3_service.list_objects(self.bucket, parquet_prefix, suffix=".parquet")
            details = [{"key": k, "name": k.rsplit("/", 1)[-1], "size": 1} for k in keys]

        present_by_lower: Dict[str, Dict[str, Any]] = {
            str(obj["name"]).strip().lower(): obj for obj in details
        }
        expected_lower = {name.lower() for name in self.expected_parquet_files}

        missing_files = [
            name for name in self.expected_parquet_files if name.lower() not in present_by_lower
        ]
        extra_files = [
            str(obj["name"]) for obj in details if str(obj["name"]).strip().lower() not in expected_lower
        ]
        zero_byte_files = [
            str(obj["name"]) for obj in details if obj.get("size", 0) == 0
        ]

        is_complete = len(missing_files) == 0
        missing_str = "None" if is_complete else ", ".join(missing_files)

        return ParquetStatusData(
            parquet_count=len(details),
            is_18_populated="YES" if is_complete else "NO",
            missing_parquets=missing_str,
            missing_files=missing_files,
            extra_files=extra_files,
            zero_byte_files=zero_byte_files,
            silver_files=details,
            is_red_cell=not is_complete,
        )

    def _parse_dq_report(self, key: str) -> DQReportData:
        """Parse dq_report.csv and extract failed checks."""
        df = self.s3_service.read_csv(self.bucket, key)
        if df is None:
            return DQReportData(
                status="FAIL",
                fail_count=1,
                section="{ dlm_logs }",
                check="{ dq_report_present }",
                scope="{ survey }",
                detail="{ dq_report.csv missing }",
            )

        if df.empty:
            return DQReportData(status="PASS", fail_count=0)

        df.columns = [str(c).strip().lower() for c in df.columns]

        status_col = None
        for cand in ["status", "check_status", "result", "dq_status"]:
            if cand in df.columns:
                status_col = cand
                break

        if status_col is None:
            logger.warning(f"No status column found in dq_report.csv ({list(df.columns)})")
            return DQReportData(status="PASS", fail_count=0)

        fail_mask = df[status_col].astype(str).str.strip().str.upper().isin(["FAIL", "FAILED", "ERROR"])
        failed_df = df[fail_mask]

        fail_count = len(failed_df)
        if fail_count == 0:
            return DQReportData(status="PASS", fail_count=0)

        def extract_values(candidate_names: List[str]) -> List[str]:
            for cand in candidate_names:
                if cand in failed_df.columns:
                    return [str(v).strip() for v in failed_df[cand].tolist() if pd.notna(v) and str(v).strip() != ""]
            return []

        sections = extract_values(["section", "rule_section", "category", "component"])
        checks = extract_values(["check", "rule_name", "check_name", "rule", "test"])
        scopes = extract_values(["scope", "table", "dataset", "entity", "target"])
        details = extract_values(["detail", "error_detail", "message", "reason", "description"])

        return DQReportData(
            status="FAIL",
            fail_count=fail_count,
            section=format_bracket_list(sections),
            check=format_bracket_list(checks),
            scope=format_bracket_list(scopes),
            detail=format_bracket_list(details),
        )
