"""Give the backend tests their own home folder (#2388)."""

import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[2] / "scripts"))
import temp_home  # noqa: E402, F401
