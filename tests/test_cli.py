from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock

import openpyxl
import pandas as pd

from bronze_to_silver_issues.cli import run_batch_check
from bronze_to_silver_issues.config import EXPECTED_PARQUET_FILES, AppConfig
from bronze_to_silver_issues.s3_service import S3Service


class TestCLIIntegration(unittest.TestCase):
    def test_run_batch_check_produces_single_two_sheet_xlsx(self):
        batch_content = (
            "zone,phase,cycle,upc\n"
            "B,1,2,N_02001_02008_RJ\n"
            "D,2,1,N_01003_01001_KA\n"
        )
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
            f.write(batch_content)
            batch_file = f.name

        with tempfile.TemporaryDirectory() as tmp_output:
            config = AppConfig()
            config.execution.local_output_dir = tmp_output

            mock_s3 = MagicMock(spec=S3Service)
            mock_s3.prefix_exists.return_value = True

            def read_csv_side_effect(bucket, key):
                if "run_summary.csv" in key:
                    status = "SUCCESS" if "N_02001_02008_RJ" in key else "FAILED"
                    return pd.DataFrame([{
                        "started": "11/20/2026 19:55",
                        "finished": "11/20/2026 20:22",
                        "seconds": 1633,
                        "zone": "B" if "N_02001_02008_RJ" in key else "D",
                        "phase": 1 if "N_02001_02008_RJ" in key else 2,
                        "cycle": 2 if "N_02001_02008_RJ" in key else 1,
                        "upc": "N_02001_02008_RJ" if "N_02001_02008_RJ" in key else "N_01003_01001_KA",
                        "status": status,
                        "tables": 18 if status == "SUCCESS" else 17,
                        "rows": 453822,
                        "dq_pass": 144,
                        "dq_warn": 0,
                        "dq_fail": 0 if status == "SUCCESS" else 1,
                        "dq_skip": 4,
                        "error": "" if status == "SUCCESS" else "KeyError: 'Cracking'",
                    }])
                if "N_02001_02008_RJ" in key:
                    return pd.DataFrame([{"section": "V1", "check": "ok", "scope": "t", "detail": "ok", "status": "PASS"}])
                return pd.DataFrame([{"section": "V9 Chainage", "check": "empty", "scope": "master_chainage", "detail": "0 rows", "status": "FAIL"}])

            def list_details_side_effect(bucket, prefix, suffix=None):
                if "N_02001_02008_RJ" in prefix and "dlm_kpi_new" in prefix:
                    return [{"key": f"{prefix}{n}", "name": n, "size": 100} for n in EXPECTED_PARQUET_FILES], None
                if "N_01003_01001_KA" in prefix and "dlm_kpi_new" in prefix:
                    present = [n for n in EXPECTED_PARQUET_FILES if n != "master_pothole.parquet"]
                    return [{"key": f"{prefix}{n}", "name": n, "size": 100} for n in present], None
                return [{"key": f"{prefix}D4.csv", "name": "D4.csv", "size": 0}], None

            mock_s3.read_csv.side_effect = read_csv_side_effect
            mock_s3.list_object_details.side_effect = list_details_side_effect

            try:
                results, issue_rows, local_xlsx = run_batch_check(
                    batch_file_path=batch_file,
                    config=config,
                    s3_service=mock_s3,
                )
                self.assertEqual(len(results), 2)
                self.assertEqual(len(issue_rows), 1)
                self.assertTrue(Path(local_xlsx).exists())
                self.assertEqual(list(Path(local_xlsx).parent.glob("*.csv")), [])

                wb = openpyxl.load_workbook(local_xlsx)
                self.assertEqual(wb.sheetnames, ["Survey Logs Check", "Bronze_Silver_Issues"])
                self.assertEqual(wb["Survey Logs Check"].max_row, 4)
                self.assertEqual(wb["Bronze_Silver_Issues"].max_row, 2)
            finally:
                Path(batch_file).unlink()


if __name__ == "__main__":
    unittest.main()
