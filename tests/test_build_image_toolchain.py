"""The coder's Go and Rust come from the nixpkgs revision the gates use (#2640)."""

import re
from pathlib import Path

from core.nix_provisioner import DEFAULT_NIXPKGS

_LAST_STAGE = (
    (Path(__file__).parents[1] / "Dockerfile").read_text().rsplit("\nFROM ", 1)[1]
)


def test_the_build_image_pins_the_nixpkgs_of_the_gates():
    pins = re.findall(r"github:NixOS/nixpkgs/[0-9a-f]{40}", _LAST_STAGE)
    assert pins == [DEFAULT_NIXPKGS]


def test_the_build_image_has_the_tools_of_go_and_rust():
    tools = set(re.findall(r"\$nixpkgs#(\w+)", _LAST_STAGE))
    assert tools == {"go", "rustc", "cargo", "clippy", "rustfmt"}
