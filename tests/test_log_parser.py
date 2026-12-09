import unittest
from unittest.mock import MagicMock

import pandas as pd

from bronze_to_silver_issues.config import EXPECTED_PARQUET_FILES
from bronze_to_silver_issues.issue_investigator import (
    BronzeInspection,
    IssueInvestigator,
    build_issue_explanation,
    is_survey_flagged,
)
from bronze_to_silver_issues.log_parser import LogParser, format_bracket_list
from bronze_to_silver_issues.s3_service import S3Service
from bronze_to_silver_issues.survey_finder import ResolvedSurvey, SurveySpec


def _make_resolved(zone="B", phase="1", cycle="2", upc="N_02001_02008_RJ", found=True, method="direct", err=""):
    return ResolvedSurvey(
        spec=SurveySpec(zone=zone, phase=phase, cycle=cycle, upc=upc),
        resolved_zone=zone,
        full_prefix=f"DHMS/NSV/Silver/Zone={zone}/Phase={phase}/Cycle={cycle}/UPC={upc}/",
        found_in_s3=found,
        discovery_method=method,
        discovery_error=err,
    )


def _ok_run_summary(status="SUCCESS", tables=18, error=""):
    return pd.DataFrame([{
        "started": "2026-11-27 06:00:00",
        "finished": "2026-11-27 06:05:00",
        "seconds": 300,
        "zone": "B",
        "phase": 1,
        "cycle": 2,
        "upc": "N_02001_02008_RJ",
        "status": status,
        "tables": tables,
        "rows": 1000,
        "dq_pass": 10,
        "dq_warn": 0,
        "dq_fail": 0,
        "dq_skip": 0,
        "error": error,
    }])


class TestLogParserAndIssueInvestigator(unittest.TestCase):
    def test_format_bracket_list(self):
        self.assertEqual(format_bracket_list([]), "")
        self.assertEqual(format_bracket_list(["V1"]), "{ V1 }")
        self.assertEqual(format_bracket_list(["V1", "V9"]), "{ V1 : V9 }")

    def test_1_all_18_parquets_available(self):
        mock_s3 = MagicMock(spec=S3Service)
        dq_df = pd.DataFrame([{"section": "V1", "check": "ok", "scope": "t", "detail": "ok", "status": "PASS"}])
        mock_s3.read_csv.side_effect = lambda b, k: _ok_run_summary() if "run_summary.csv" in k else dq_df
        mock_s3.list_object_details.return_value = (
            [{"key": f"p/{name}", "name": name, "size": 100} for name in EXPECTED_PARQUET_FILES],
            None,
        )

        res = LogParser(mock_s3, "bkt").process_survey(_make_resolved())
        self.assertEqual(res.parquet_status.is_18_populated, "YES")
        self.assertEqual(res.parquet_status.missing_parquets, "None")
        self.assertFalse(is_survey_flagged(res))

    def test_2_one_missing_parquet(self):
        mock_s3 = MagicMock(spec=S3Service)
        dq_df = pd.DataFrame([{"status": "PASS"}])
        mock_s3.read_csv.side_effect = lambda b, k: _ok_run_summary(tables=17) if "run_summary.csv" in k else dq_df
        present = [n for n in EXPECTED_PARQUET_FILES if n != "master_pothole.parquet"]
        mock_s3.list_object_details.return_value = (
            [{"key": f"p/{n}", "name": n, "size": 100} for n in present],
            None,
        )

        res = LogParser(mock_s3, "bkt").process_survey(_make_resolved())
        self.assertEqual(res.parquet_status.is_18_populated, "NO")
        self.assertEqual(res.parquet_status.missing_parquets, "master_pothole.parquet")
        expl = build_issue_explanation(res, BronzeInspection(queried=True, found_in_nsv=True))
        self.assertIn("master_pothole.parquet is missing in Silver.", expl)
        self.assertIn("could not be confirmed", expl)

    def test_3_multiple_missing_parquets(self):
        mock_s3 = MagicMock(spec=S3Service)
        dq_df = pd.DataFrame([{"status": "PASS"}])
        mock_s3.read_csv.side_effect = lambda b, k: _ok_run_summary(tables=16) if "run_summary.csv" in k else dq_df
        missing_set = {"geometry_child.parquet", "master_ravelling.parquet"}
        present = [n for n in EXPECTED_PARQUET_FILES if n not in missing_set]
        mock_s3.list_object_details.return_value = (
            [{"key": f"p/{n}", "name": n, "size": 100} for n in present],
            None,
        )

        res = LogParser(mock_s3, "bkt").process_survey(_make_resolved())
        self.assertEqual(res.parquet_status.is_18_populated, "NO")
        self.assertEqual(res.parquet_status.missing_parquets, "geometry_child.parquet, master_ravelling.parquet")

    def test_4_unexpected_additional_parquets_still_validates_exact_18(self):
        mock_s3 = MagicMock(spec=S3Service)
        dq_df = pd.DataFrame([{"status": "PASS"}])
        mock_s3.read_csv.side_effect = lambda b, k: _ok_run_summary() if "run_summary.csv" in k else dq_df

        # Case A: 18 files total, but 1 expected is missing and 1 unexpected extra exists -> MUST be NO
        present = [n for n in EXPECTED_PARQUET_FILES if n != "master_pothole.parquet"] + ["extra_unknown.parquet"]
        mock_s3.list_object_details.return_value = (
            [{"key": f"p/{n}", "name": n, "size": 100} for n in present],
            None,
        )
        res_a = LogParser(mock_s3, "bkt").process_survey(_make_resolved())
        self.assertEqual(res_a.parquet_status.is_18_populated, "NO")
        self.assertEqual(res_a.parquet_status.missing_parquets, "master_pothole.parquet")

        # Case B: all 18 expected + 1 extra -> MUST be YES, Missing parquets = None
        present_b = list(EXPECTED_PARQUET_FILES) + ["extra_unknown.parquet"]
        mock_s3.list_object_details.return_value = (
            [{"key": f"p/{n}", "name": n, "size": 100} for n in present_b],
            None,
        )
        res_b = LogParser(mock_s3, "bkt").process_survey(_make_resolved())
        self.assertEqual(res_b.parquet_status.is_18_populated, "YES")
        self.assertEqual(res_b.parquet_status.missing_parquets, "None")

    def test_5_missing_silver_directory(self):
        mock_s3 = MagicMock(spec=S3Service)
        res = LogParser(mock_s3, "bkt").process_survey(_make_resolved(found=False, method="not_found"))
        self.assertEqual(res.run_summary.status, "NOT_FOUND")
        self.assertEqual(res.parquet_status.is_18_populated, "NO")
        self.assertEqual(len(res.parquet_status.missing_files), 18)
        expl = build_issue_explanation(res, BronzeInspection())
        self.assertIn("The survey folder was not found in Silver.", expl)

    def test_6_missing_run_summary(self):
        mock_s3 = MagicMock(spec=S3Service)
        mock_s3.read_csv.return_value = None
        mock_s3.list_object_details.return_value = ([], None)
        res = LogParser(mock_s3, "bkt").process_survey(_make_resolved())
        self.assertEqual(res.run_summary.status, "MISSING_LOG")
        expl = build_issue_explanation(res, BronzeInspection(queried=True, found_in_nsv=True))
        self.assertIn("The Silver run_summary.csv file is missing.", expl)

    def test_7_failed_execution_status(self):
        mock_s3 = MagicMock(spec=S3Service)
        dq_df = pd.DataFrame([{"status": "PASS"}])
        mock_s3.read_csv.side_effect = lambda b, k: (
            _ok_run_summary(status="FAILED", tables=0, error="KeyError: 'Cracking'")
            if "run_summary.csv" in k else dq_df
        )
        mock_s3.list_object_details.return_value = ([], None)
        res = LogParser(mock_s3, "bkt").process_survey(_make_resolved())
        expl = build_issue_explanation(res, BronzeInspection(queried=True, found_in_nsv=True))
        self.assertIn("The Silver pipeline failed because column 'Cracking' is missing.", expl)

    def test_8_and_9_missing_bronze_and_empty_bronze_files(self):
        mock_s3 = MagicMock(spec=S3Service)
        dq_df = pd.DataFrame([{"status": "PASS"}])
        mock_s3.read_csv.side_effect = lambda b, k: _ok_run_summary(tables=17) if "run_summary.csv" in k else dq_df
        present = [n for n in EXPECTED_PARQUET_FILES if n != "master_pothole.parquet"]
        mock_s3.list_object_details.return_value = (
            [{"key": f"p/{n}", "name": n, "size": 100} for n in present],
            None,
        )
        res = LogParser(mock_s3, "bkt").process_survey(_make_resolved())

        expl_missing_bronze = build_issue_explanation(res, BronzeInspection(queried=True))
        self.assertIn("not found in NSV or NSV_Backup in Bronze", expl_missing_bronze)

        expl_zero_byte = build_issue_explanation(
            res, BronzeInspection(queried=True, found_in_nsv=True, zero_byte_files=["D4.csv"])
        )
        self.assertIn("The Bronze file D4.csv is empty (0 bytes).", expl_zero_byte)

    def test_10_and_11_dq_failures_and_multiple_issues(self):
        mock_s3 = MagicMock(spec=S3Service)
        dq_df = pd.DataFrame([
            {"section": "V9 Chainage", "check": "master_chainage empty", "scope": "master_chainage", "detail": "0 rows", "status": "FAIL"},
            {"section": "V9 Chainage", "check": "gps missing", "scope": "master_chainage", "detail": "0 rows", "status": "FAIL"},
        ])
        mock_s3.read_csv.side_effect = lambda b, k: (
            _ok_run_summary(status="FAILED", tables=17, error="boom") if "run_summary.csv" in k else dq_df
        )
        present = [n for n in EXPECTED_PARQUET_FILES if n != "master_pothole.parquet"]
        mock_s3.list_object_details.return_value = (
            [{"key": f"p/{n}", "name": n, "size": 100} for n in present],
            None,
        )
        res = LogParser(mock_s3, "bkt").process_survey(_make_resolved())
        expl = build_issue_explanation(
            res, BronzeInspection(queried=True, found_in_nsv=True, zero_byte_files=["D4.csv"])
        )
        self.assertIn("The Silver pipeline failed.", expl)
        self.assertIn("master_pothole.parquet is missing in Silver.", expl)
        self.assertIn("The Bronze file D4.csv is empty (0 bytes).", expl)
        self.assertIn("2 Data Quality checks failed.", expl)
        self.assertIn("chainage validation", expl)

    def test_12_s3_access_error_distinguished_from_missing_files(self):
        mock_s3 = MagicMock(spec=S3Service)
        dq_df = pd.DataFrame([{"status": "PASS"}])
        mock_s3.read_csv.side_effect = lambda b, k: _ok_run_summary() if "run_summary.csv" in k else dq_df
        mock_s3.list_object_details.return_value = ([], "AccessDenied")
        res = LogParser(mock_s3, "bkt").process_survey(_make_resolved())
        self.assertEqual(res.parquet_status.missing_parquets, "S3_ERROR: AccessDenied")
        expl = build_issue_explanation(res, BronzeInspection(queried=True, error_note="AccessDenied"))
        self.assertIn("S3 access failed while checking Silver Parquet files.", expl)
        self.assertIn("S3 access failed while checking Bronze files.", expl)

    def test_issue_investigator_parallel_execution(self):
        mock_s3 = MagicMock(spec=S3Service)
        mock_s3.list_object_details.return_value = (
            [{"key": "bronze/D4.csv", "name": "D4.csv", "size": 0}],
            None,
        )
        dq_df = pd.DataFrame([{"status": "PASS"}])
        mock_s3.read_csv.side_effect = lambda b, k: _ok_run_summary(tables=17) if "run_summary.csv" in k else dq_df
        present = [n for n in EXPECTED_PARQUET_FILES if n != "master_pothole.parquet"]
        res = LogParser(mock_s3, "bkt").process_survey(_make_resolved())
        res.parquet_status.missing_files = ["master_pothole.parquet"]
        res.parquet_status.is_18_populated = "NO"

        inv = IssueInvestigator(
            s3_service=mock_s3,
            nsv_root="s3://bkt/raw/Source=NSV",
            backup_root="s3://bkt/raw/Source=NSV_Backup",
            workers=2,
        )
        rows, errs = inv.investigate([res])
        self.assertEqual(errs, 0)
        self.assertEqual(len(rows), 1)
        self.assertIn("D4.csv", rows[0]["Issue explanation"])


if __name__ == "__main__":
    unittest.main()
