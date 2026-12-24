"""Give the backend tests their own home folder (#2388)."""

import importlib
import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[2] / "scripts"))
importlib.import_module("temp_home")  # sets HOME (#2388)
