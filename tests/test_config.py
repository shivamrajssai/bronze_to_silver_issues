import os
from pathlib import Path
import tempfile
import unittest

from bronze_to_silver_issues.config import EXPECTED_PARQUET_FILES, AppConfig


class TestConfig(unittest.TestCase):
    def test_default_config(self):
        cfg = AppConfig()
        self.assertEqual(len(EXPECTED_PARQUET_FILES), 18)
        self.assertEqual(cfg.s3.expected_parquet_count, 18)
        self.assertEqual(cfg.s3.candidate_zones, ["B", "A", "C", "D", "E"])
        self.assertIn("Source=NSV", cfg.s3.resolved_bronze_nsv_root)
        self.assertIn("Source=NSV_Backup", cfg.s3.resolved_bronze_backup_root)

    def test_load_from_yaml_and_env_override(self):
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as f:
            f.write(
                "s3:\n"
                "  base_prefix: s3://custom-bucket/Silver/\n"
                "  expected_parquet_count: 18\n"
                "execution:\n"
                "  diagnosis_workers: 4\n"
            )
            yaml_path = f.name

        try:
            cfg = AppConfig.load_from_yaml(yaml_path)
            self.assertEqual(cfg.s3.base_prefix, "s3://custom-bucket/Silver/")
            self.assertEqual(cfg.execution.diagnosis_workers, 4)

            os.environ["BRONZE_S3_ROOT"] = "s3://env-bronze/root"
            try:
                self.assertEqual(cfg.s3.resolved_bronze_nsv_root, "s3://env-bronze/root/Source=NSV")
            finally:
                os.environ.pop("BRONZE_S3_ROOT", None)
        finally:
            Path(yaml_path).unlink()


if __name__ == "__main__":
    unittest.main()
