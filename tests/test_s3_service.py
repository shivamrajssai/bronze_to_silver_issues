import unittest
from unittest.mock import MagicMock

from botocore.exceptions import ClientError

from bronze_to_silver_issues.s3_service import S3Service, parse_s3_uri


class TestS3Service(unittest.TestCase):
    def test_parse_s3_uri(self):
        bucket, key = parse_s3_uri("s3://my-bucket/DHMS/NSV/Silver/")
        self.assertEqual(bucket, "my-bucket")
        self.assertEqual(key, "DHMS/NSV/Silver/")

    def test_parse_s3_uri_invalid(self):
        with self.assertRaises(ValueError):
            parse_s3_uri("http://not-s3/bucket")

    def test_list_object_details_distinguishes_s3_error(self):
        mock_client = MagicMock()
        mock_paginator = MagicMock()
        mock_client.get_paginator.return_value = mock_paginator
        mock_paginator.paginate.side_effect = ClientError(
            {"Error": {"Code": "AccessDenied", "Message": "Access Denied"}},
            "ListObjectsV2",
        )

        svc = S3Service(s3_client=mock_client)
        objs, err = svc.list_object_details("bkt", "prefix/")
        self.assertEqual(objs, [])
        self.assertIsNotNone(err)
        self.assertIn("AccessDenied", err)


if __name__ == "__main__":
    unittest.main()
