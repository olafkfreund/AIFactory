"""The backend tests never use the real home folder (#2388)."""

import sys
from pathlib import Path


def test_this_tree_uses_the_temporary_home():
    # Not a plain import: that would make this pass by itself.
    assert "temp_home" in sys.modules
    temp_home = sys.modules["temp_home"]
    assert Path.home() == Path(temp_home.HOME)
    assert Path.home() != Path(temp_home.REAL_HOME)
