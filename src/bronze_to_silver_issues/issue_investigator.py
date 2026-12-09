from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

from .config import EXPECTED_PARQUET_FILES
from .log_parser import SurveyLogResult
from .s3_service import S3Service, parse_s3_uri

logger = logging.getLogger(__name__)

ISSUE_REPORT_COLUMNS = [
    "zone", "phase", "cycle", "upc", "status", "tables", "18 parquets",
    "dq_fail", "error", "status_dq", "fail_count", "Issue explanation",
]
ISSUE_REPORT_HEADERS = [
    "zone", "phase", "cycle", "upc", "status", "tables", "18 parquets",
    "dq_fail", "error", "status", "fail_count", "Issue explanation",
]

FLAGGED_RUN_STATUSES = {"FAILED", "FAILURE", "MISSING_LOG", "NOT_FOUND", "ERROR"}


@dataclass
class BronzeInspection:
    queried: bool = False
    found_in_nsv: bool = False
    found_in_backup: bool = False
    files: List[Dict[str, Any]] = field(default_factory=list)
    zero_byte_files: List[str] = field(default_factory=list)
    error_note: str = ""


def parse_braced_list(value: Any) -> List[str]:
    """Parse `{ a : b }` strings into a list of stripped items."""
    if value is None:
        return []
    text = str(value).strip()
    if text.startswith("{") and text.endswith("}"):
        text = text[1:-1].strip()
    if not text:
        return []
    return [item.strip() for item in text.split(":") if item.strip()]


def is_survey_flagged(result: SurveyLogResult) -> bool:
    """Apply the secondary repository's issue selection logic."""
    run_status = str(result.run_summary.status).strip().upper()
    parquets_ok = str(result.parquet_status.is_18_populated).strip().upper()
    dq_status = str(result.dq_report.status).strip().upper()
    return (
        run_status in FLAGGED_RUN_STATUSES
        or parquets_ok == "NO"
        or dq_status == "FAIL"
    )


def _bronze_prefix_candidates(root_prefix: str, zone: str, phase: str, cycle: str, upc: str) -> List[str]:
    base = root_prefix.rstrip("/")
    z = zone.strip()
    p = phase.strip()
    c = cycle.strip()
    p_num = re.sub(r"(?i)^phase\s*", "", p).strip()
    c_num = re.sub(r"(?i)^cycle\s*", "", c).strip()
    upc_variants = list(dict.fromkeys([upc.strip(), upc.strip().replace("/", "_"), upc.strip().replace("_", "/")]))

    candidates: List[str] = []
    for p_val, c_val in ((p, c), (p_num, c_num)):
        for u_val in upc_variants:
            candidates.append(f"{base}/Zone={z}/Phase={p_val}/Cycle={c_val}/UPC={u_val}/".lstrip("/"))
    return list(dict.fromkeys(candidates))


def inspect_bronze_survey(
    s3_service: Optional[S3Service],
    nsv_bucket: str,
    nsv_prefix: str,
    bkp_bucket: str,
    bkp_prefix: str,
    zone: str,
    phase: str,
    cycle: str,
    upc: str,
) -> BronzeInspection:
    """Inspect Bronze NSV and NSV_Backup S3 folders for a flagged survey."""
    info = BronzeInspection()
    if s3_service is None:
        return info

    info.queried = True

    for bucket, root_prefix, flag_attr in (
        (nsv_bucket, nsv_prefix, "found_in_nsv"),
        (bkp_bucket, bkp_prefix, "found_in_backup"),
    ):
        for cand_prefix in _bronze_prefix_candidates(root_prefix, zone, phase, cycle, upc):
            objs, err = s3_service.list_object_details(bucket, cand_prefix)
            if err:
                info.error_note = err
                break
            if objs:
                setattr(info, flag_attr, True)
                info.files.extend(objs)
                break

    info.zero_byte_files = list(
        dict.fromkeys(obj["name"] for obj in info.files if obj.get("size", 0) == 0)
    )
    return info


def explain_error_simple(error_value: str, status: str) -> str:
    """Translate raw job error messages into plain ASD-STE100 style language."""
    err = str(error_value or "").strip()
    st = str(status or "").strip().upper()

    if not err:
        if st == "SUCCESS":
            return "No job error. The job finished, but data checks found problems."
        return "No error message was recorded."

    if "KeyError: 'Cracking'" in err:
        return "The program looked for a column named 'Cracking', but that column is missing."
    if "No module named 'openpyxl'" in err:
        return "The 'openpyxl' tool is not installed on the server."
    if "NAType" in err and "float()" in err:
        return "The program found an empty (NA) cell instead of a number."
    if "KeyboardInterrupt" in err:
        return "The job stopped because it was cancelled or interrupted."
    if "Survey prefix not found" in err:
        return "The survey folder was not found in Silver."
    if "run_summary.csv missing" in err:
        return "The Silver run_summary.csv file is missing."
    if "S3 discovery error" in err:
        return "S3 access failed while locating the survey folder."
    first_line = err.splitlines()[0].strip()
    return f"The job failed: {first_line}"


def explain_18_parquets(result: SurveyLogResult, bronze: BronzeInspection) -> str:
    """Format the 18 parquets column preserving the secondary repo's output structure."""
    ps = result.parquet_status
    if str(ps.is_18_populated).strip().upper() == "YES":
        return "YES"

    if ps.s3_error:
        return f"NO - S3 error while checking Silver Parquets: {ps.s3_error}"

    present_count = len(EXPECTED_PARQUET_FILES) - len(ps.missing_files)
    base = f"NO - {present_count} of {len(EXPECTED_PARQUET_FILES)} parquets exist."
    if ps.missing_files:
        base += " Missing: " + ", ".join(ps.missing_files) + "."
    if bronze.zero_byte_files:
        base += " Empty 0-byte Bronze files found: " + ", ".join(bronze.zero_byte_files[:5]) + "."
    return base


def _summarize_dq_topics(sections: List[str], checks: List[str], scopes: List[str]) -> str:
    """Produce a concise plain-English topic phrase for DQ failures."""
    topics: List[str] = []
    joined_sec = " ".join(sections).upper()
    joined_chk = " ".join(checks).lower()
    joined_scp = " ".join(scopes)

    if "V1" in joined_sec:
        topics.append(f"empty tables ({joined_scp})" if joined_scp else "empty tables")
    if "V3" in joined_sec:
        topics.append("lane interval or 1000m length checks")
    if "V6" in joined_sec:
        topics.append("pothole validation")
    if "V9" in joined_sec or "chainage" in joined_chk:
        topics.append("chainage validation")

    if not topics:
        if sections:
            clean_secs = list(dict.fromkeys(s for s in sections if s != "dlm_logs"))
            if clean_secs:
                return ", ".join(clean_secs[:3])
        return "data quality rules"

    return ", ".join(dict.fromkeys(topics))


def build_issue_explanation(result: SurveyLogResult, bronze: BronzeInspection) -> str:
    """Build simplified, evidence-based Issue explanation in `{ Issue 1 : ..., Issue 2 : ... }` format."""
    issues: List[str] = []
    rs = result.run_summary
    ps = result.parquet_status
    dq = result.dq_report

    run_status = str(rs.status).strip().upper()
    has_root_cause_evidence = False

    # 1. Execution status / missing log / discovery error
    if run_status == "NOT_FOUND":
        issues.append("The survey folder was not found in Silver.")
        has_root_cause_evidence = True
    elif run_status == "MISSING_LOG":
        issues.append("The Silver run_summary.csv file is missing.")
        has_root_cause_evidence = True
    elif run_status == "ERROR":
        issues.append("S3 access failed while locating the survey folder.")
        has_root_cause_evidence = True
    elif run_status in {"FAILED", "FAILURE"}:
        err = str(rs.error or "").strip()
        if "KeyError: 'Cracking'" in err:
            issues.append("The Silver pipeline failed because column 'Cracking' is missing.")
        elif "No module named 'openpyxl'" in err:
            issues.append("The Silver pipeline failed because 'openpyxl' is not installed.")
        elif "NAType" in err and "float()" in err:
            issues.append("The Silver pipeline failed because an empty cell was found instead of a number.")
        else:
            issues.append("The Silver pipeline failed.")
        has_root_cause_evidence = True

    # 2. Silver Parquet completeness (exact 18 filenames)
    if ps.s3_error:
        issues.append("S3 access failed while checking Silver Parquet files.")
        has_root_cause_evidence = True
    elif str(ps.is_18_populated).strip().upper() == "NO":
        missing = ps.missing_files
        if len(missing) == 1:
            issues.append(f"{missing[0]} is missing in Silver.")
        elif len(missing) > 1:
            issues.append(
                f"{len(missing)} of {len(EXPECTED_PARQUET_FILES)} Silver Parquet files are missing. "
                f"Missing files: {', '.join(missing)}."
            )

    if ps.zero_byte_files:
        for fname in ps.zero_byte_files[:5]:
            issues.append(f"The Silver file {fname} is empty (0 bytes).")
        has_root_cause_evidence = True

    # 3. Bronze S3 evidence (NSV and NSV_Backup)
    if bronze.error_note:
        issues.append("S3 access failed while checking Bronze files.")
        has_root_cause_evidence = True
    elif bronze.queried:
        if not bronze.found_in_nsv and not bronze.found_in_backup:
            issues.append("The survey folder was not found in NSV or NSV_Backup in Bronze.")
            has_root_cause_evidence = True
        if bronze.zero_byte_files:
            for fname in bronze.zero_byte_files[:5]:
                issues.append(f"The Bronze file {fname} is empty (0 bytes).")
            has_root_cause_evidence = True

    # 4. Data Quality (DQ) failures
    if str(dq.status).strip().upper() == "FAIL":
        sections = parse_braced_list(dq.section)
        checks = parse_braced_list(dq.check)
        scopes = parse_braced_list(dq.scope)

        if sections == ["dlm_logs"] and run_status not in {"NOT_FOUND", "ERROR"}:
            issues.append("The Silver dq_report.csv file is missing.")
            has_root_cause_evidence = True
        elif run_status not in {"NOT_FOUND", "ERROR"}:
            count = dq.fail_count or len(sections) or 1
            noun = "check" if count == 1 else "checks"
            topic = _summarize_dq_topics(sections, checks, scopes)
            issues.append(f"{count} Data Quality {noun} failed. The failed checks are related to {topic}.")
            has_root_cause_evidence = True

    # 5. Unconfirmed root cause note when Silver Parquets are missing without clear evidence
    if (
        str(ps.is_18_populated).strip().upper() == "NO"
        and not ps.s3_error
        and not has_root_cause_evidence
    ):
        issues.append("The reason could not be confirmed from the available logs and Bronze files.")

    if not issues:
        issues.append("No specific issue details were found in the available logs.")

    formatted = ", ".join(f"Issue {idx} : {msg}" for idx, msg in enumerate(issues, start=1))
    return "{ " + formatted + " }"


class IssueInvestigator:
    """Diagnoses surveys flagged by the primary monitoring stage."""

    def __init__(
        self,
        s3_service: Optional[S3Service],
        nsv_root: str,
        backup_root: str,
        workers: int = 8,
    ):
        self.s3_service = s3_service
        self.nsv_bucket, self.nsv_prefix = parse_s3_uri(nsv_root)
        self.backup_bucket, self.backup_prefix = parse_s3_uri(backup_root)
        self.workers = max(1, workers)

    def investigate(self, results: List[SurveyLogResult]) -> Tuple[List[Dict[str, Any]], int]:
        """Run parallel Bronze inspection for flagged surveys and return 12-column rows + error count."""
        flagged = [r for r in results if is_survey_flagged(r)]
        if not flagged:
            return [], 0

        inspections: Dict[int, BronzeInspection] = {}
        diag_errors = 0

        if self.s3_service is not None:
            with ThreadPoolExecutor(max_workers=self.workers) as pool:
                futures = {
                    pool.submit(
                        inspect_bronze_survey,
                        self.s3_service,
                        self.nsv_bucket,
                        self.nsv_prefix,
                        self.backup_bucket,
                        self.backup_prefix,
                        str(r.run_summary.zone or r.survey.resolved_zone or r.survey.spec.zone or "").strip(),
                        str(r.run_summary.phase or r.survey.spec.phase).strip(),
                        str(r.run_summary.cycle or r.survey.spec.cycle).strip(),
                        str(r.run_summary.upc or r.survey.spec.upc).strip(),
                    ): idx
                    for idx, r in enumerate(flagged)
                }
                for future in as_completed(futures):
                    idx = futures[future]
                    try:
                        inspections[idx] = future.result()
                    except Exception as exc:
                        diag_errors += 1
                        logger.error(f"Bronze inspection failed for flagged survey #{idx}: {exc}")
                        inspections[idx] = BronzeInspection(queried=True, error_note=str(exc))

        output_rows: List[Dict[str, Any]] = []
        for idx, res in enumerate(flagged):
            bronze = inspections.get(idx, BronzeInspection())
            rs = res.run_summary
            dq = res.dq_report

            tables_val: Any = ""
            if str(rs.tables).strip() != "":
                try:
                    tables_val = int(float(rs.tables))
                except ValueError:
                    tables_val = rs.tables

            dq_fail_val: Any = ""
            if str(rs.dq_fail).strip() != "":
                try:
                    dq_fail_val = int(float(rs.dq_fail))
                except ValueError:
                    dq_fail_val = rs.dq_fail

            output_rows.append(
                {
                    "zone": rs.zone or res.survey.resolved_zone or res.survey.spec.zone or "",
                    "phase": rs.phase or res.survey.spec.phase,
                    "cycle": rs.cycle or res.survey.spec.cycle,
                    "upc": rs.upc or res.survey.spec.upc,
                    "status": rs.status,
                    "tables": tables_val,
                    "18 parquets": explain_18_parquets(res, bronze),
                    "dq_fail": dq_fail_val,
                    "error": explain_error_simple(rs.error, rs.status),
                    "status_dq": dq.status,
                    "fail_count": dq.fail_count,
                    "Issue explanation": build_issue_explanation(res, bronze),
                }
            )

        return output_rows, diag_errors
