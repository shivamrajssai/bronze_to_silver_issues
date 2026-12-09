from pathlib import Path
import tempfile
import unittest

import openpyxl

from bronze_to_silver_issues.issue_investigator import ISSUE_REPORT_HEADERS
from bronze_to_silver_issues.log_parser import (
    DQReportData,
    ParquetStatusData,
    RunSummaryData,
    SurveyLogResult,
)
from bronze_to_silver_issues.report_builder import ReportBuilder
from bronze_to_silver_issues.survey_finder import ResolvedSurvey, SurveySpec


class TestReportBuilder(unittest.TestCase):
    def setUp(self):
        spec1 = SurveySpec(zone="B", phase="1", cycle="2", upc="N_02001_02008_RJ")
        res1 = SurveyLogResult(
            survey=ResolvedSurvey(spec=spec1, resolved_zone="B", full_prefix="...", found_in_s3=True),
            run_summary=RunSummaryData(
                started="11/20/2026 19:55",
                finished="11/20/2026 20:22",
                seconds="1633",
                zone="B",
                phase="1",
                cycle="2",
                upc="N_02001_02008_RJ",
                status="SUCCESS",
                tables="18",
                rows="453822",
                dq_pass="144",
                dq_warn="0",
                dq_fail="0",
                dq_skip="4",
                error="",
            ),
            parquet_status=ParquetStatusData(
                parquet_count=18,
                is_18_populated="YES",
                missing_parquets="None",
                missing_files=[],
                is_red_cell=False,
            ),
            dq_report=DQReportData(status="PASS", fail_count=0),
        )

        spec2 = SurveySpec(zone="A", phase="1", cycle="1", upc="N_01001_01001_DL")
        res2 = SurveyLogResult(
            survey=ResolvedSurvey(spec=spec2, resolved_zone="A", full_prefix="...", found_in_s3=True),
            run_summary=RunSummaryData(
                started="11/20/2026 10:00",
                finished="11/20/2026 10:20",
                seconds="1200",
                zone="A",
                phase="1",
                cycle="1",
                upc="N_01001_01001_DL",
                status="FAILED",
                tables="17",
                rows="100000",
                dq_pass="120",
                dq_warn="2",
                dq_fail="1",
                dq_skip="0",
                error="Some error",
            ),
            parquet_status=ParquetStatusData(
                parquet_count=17,
                is_18_populated="NO",
                missing_parquets="master_pothole.parquet",
                missing_files=["master_pothole.parquet"],
                is_red_cell=True,
            ),
            dq_report=DQReportData(
                status="FAIL",
                fail_count=1,
                section="{ V1 Tables }",
                check="{ table written with rows }",
                scope="{ master_pothole }",
                detail="{ 0 rows }",
            ),
        )

        issue_rows = [
            {
                "zone": "A",
                "phase": "1",
                "cycle": "1",
                "upc": "N_01001_01001_DL",
                "status": "FAILED",
                "tables": 17,
                "18 parquets": "NO - 17 of 18 parquets exist. Missing: master_pothole.parquet.",
                "dq_fail": 1,
                "error": "The job failed: Some error",
                "status_dq": "FAIL",
                "fail_count": 1,
                "Issue explanation": "{ Issue 1 : The Silver pipeline failed., Issue 2 : master_pothole.parquet is missing in Silver. }",
            }
        ]
        self.builder = ReportBuilder([res1, res2], issue_rows=issue_rows)

    def test_excel_two_sheets_headers_and_highlighting(self):
        wb = self.builder.build_excel_workbook()
        self.assertEqual(wb.sheetnames, ["Survey Logs Check", "Bronze_Silver_Issues"])

        ws1 = wb["Survey Logs Check"]
        self.assertEqual(ws1["A1"].value, "run_summary")
        self.assertEqual(ws1["P1"].value, "Parquet status")
        self.assertEqual(ws1["R1"].value, "dq_report")

        self.assertEqual(ws1["P2"].value, "18 parquets")
        self.assertEqual(ws1["Q2"].value, "Missing parquets")
        self.assertEqual(ws1["R2"].value, "status")

        self.assertEqual(ws1["P3"].value, "YES")
        self.assertEqual(ws1["Q3"].value, "None")
        self.assertEqual(ws1["P3"].fill.start_color.rgb, "00C6EFCE")
        self.assertEqual(ws1["Q3"].fill.start_color.rgb, "00C6EFCE")

        self.assertEqual(ws1["P4"].value, "NO")
        self.assertEqual(ws1["Q4"].value, "master_pothole.parquet")
        self.assertEqual(ws1["P4"].fill.start_color.rgb, "00FFC7CE")
        self.assertEqual(ws1["Q4"].fill.start_color.rgb, "00FFC7CE")
        self.assertEqual(ws1["R4"].value, "FAIL")
        self.assertEqual(ws1["R4"].fill.start_color.rgb, "00FFC7CE")

        ws2 = wb["Bronze_Silver_Issues"]
        self.assertEqual([ws2.cell(row=1, column=i).value for i in range(1, 13)], ISSUE_REPORT_HEADERS)
        self.assertEqual(ws2.max_row, 2)

    def test_save_excel_creates_only_xlsx_no_csv(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            xlsx_path = Path(tmpdir) / "consolidated.xlsx"
            self.builder.save_excel(str(xlsx_path))
            self.assertTrue(xlsx_path.exists())
            self.assertEqual(list(Path(tmpdir).glob("*.csv")), [])


if __name__ == "__main__":
    unittest.main()
