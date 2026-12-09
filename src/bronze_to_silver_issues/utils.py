from __future__ import annotations

import logging
import sys


def setup_logging(verbose: bool = False) -> None:
    """Configure unified logging format for CLI and services."""
    level = logging.DEBUG if verbose else logging.INFO
    log_format = "[%(asctime)s] [%(levelname)s] %(name)s: %(message)s"
    logging.basicConfig(level=level, format=log_format, datefmt="%Y-%m-%d %H:%M:%S", stream=sys.stdout)
