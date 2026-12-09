from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock

from bronze_to_silver_issues.s3_service import S3Service
from bronze_to_silver_issues.survey_finder import SurveyFinder, SurveySpec


class TestSurveyFinder(unittest.TestCase):
    def test_parse_batch_file_with_header_and_comments(self):
        content = "# comment\nzone,phase,cycle,upc\nB,1,2,N/02001/02008/RJ\n"
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
            f.write(content)
            path = f.name
        try:
            specs = SurveyFinder.parse_batch_file(path)
            self.assertEqual(len(specs), 1)
            self.assertEqual(specs[0].zone, "B")
            self.assertEqual(specs[0].upc, "N/02001/02008/RJ")
        finally:
            Path(path).unlink()

    def test_parse_batch_file_omitted_zone(self):
        content = "1,2,N_02001_02008_RJ\n"
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
            f.write(content)
            path = f.name
        try:
            specs = SurveyFinder.parse_batch_file(path)
            self.assertEqual(len(specs), 1)
            self.assertIsNone(specs[0].zone)
        finally:
            Path(path).unlink()

    def test_resolve_survey_direct_and_candidate_discovery(self):
        mock_s3 = MagicMock(spec=S3Service)
        mock_s3.prefix_exists.side_effect = lambda b, p: "Zone=C/" in p and "N_01001_04003_MP" in p

        finder = SurveyFinder(
            s3_service=mock_s3,
            base_prefix="s3://bkt/Silver/",
            candidate_zones=["B", "A", "C"],
        )
        res = finder.resolve_survey(SurveySpec(zone=None, phase="1", cycle="1", upc="N/01001/04003/MP"))
        self.assertTrue(res.found_in_s3)
        self.assertEqual(res.resolved_zone, "C")
        self.assertEqual(res.discovery_method, "candidate_search")

    def test_resolve_survey_handles_discovery_error(self):
        mock_s3 = MagicMock(spec=S3Service)
        mock_s3.prefix_exists.side_effect = RuntimeError("Network timeout")

        finder = SurveyFinder(
            s3_service=mock_s3,
            base_prefix="s3://bkt/Silver/",
            candidate_zones=["B"],
        )
        res = finder.resolve_survey(SurveySpec(zone="B", phase="1", cycle="1", upc="N/01001/04003/MP"))
        self.assertFalse(res.found_in_s3)
        self.assertEqual(res.discovery_method, "error")
        self.assertIn("Network timeout", res.discovery_error)


if __name__ == "__main__":
    unittest.main()
