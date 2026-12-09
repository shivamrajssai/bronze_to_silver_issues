#!/usr/bin/env python3
"""Convenience entry point for running the Consolidated Bronze-to-Silver Monitor & Issue Investigator."""

import sys
from pathlib import Path

src_dir = Path(__file__).resolve().parent / "src"
if str(src_dir) not in sys.path:
    sys.path.insert(0, str(src_dir))

from bronze_to_silver_issues.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
