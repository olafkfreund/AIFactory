# The flake's shell, for `nix-shell` and a .envrc with `use nix`.
(builtins.getFlake "git+file://${toString ./.}").devShells.${builtins.currentSystem}.default
