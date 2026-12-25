"""Starts Mira on Telegram without a window. Problems are written to data/mira.log."""
import os
import sys
from pathlib import Path

here = Path(__file__).resolve().parent
os.chdir(here)
sys.path.insert(0, str(here))

from mira.cli import main  # noqa: E402

raise SystemExit(main(["--telegram", "--background"]))
