{
  description = "AIFactory: the developer shell, with the Python and Node versions of the image";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixpkgs-unstable";
    systems.url = "github:nix-systems/default";
  };

  outputs =
    { nixpkgs
    , systems
    , ...
    }:
    let
      forEachSystem = nixpkgs.lib.genAttrs (import systems);
      # Makes .venv with the package versions of requirements.lock. Run it again after the lock changed.
      bootstrapVenv = pkgs: pkgs.writeShellScriptBin "bootstrap-venv" ''
        set -e
        cd "$(git rev-parse --show-toplevel)"
        if [ ! -d .venv ]; then
          uv venv .venv --python ${pkgs.python315}/bin/python3.15
        elif ! grep -qs '^version.* = 3[.]15' .venv/pyvenv.cfg; then
          echo ".venv is not Python 3.15: remove it, then run bootstrap-venv again." >&2
          exit 1
        fi
        # The override leaves out real_ladybug, which takes 20 minutes to build (Factory#4000).
        export UV_OVERRIDE=.github/uv-overrides.txt UV_CONSTRAINT=requirements.lock
        uv pip install --python .venv/bin/python -r apps/backend/requirements.txt \
          -r apps/web-server/requirements.txt -r tests/requirements-test.txt
        .venv/bin/python -c 'import real_ladybug' 2>/dev/null ||
          echo "The graph memory needs one more package: run ladybug-install."
      '';

      # real_ladybug has no ready-made Python 3.15 package: takes the built one out of the released
      # image (x86-64 Linux). Fails when the image has another version than the lock.
      ladybugInstall = pkgs: pkgs.writeShellScriptBin "ladybug-install" ''
        set -e
        cd "$(git rev-parse --show-toplevel)"
        version=$(sed -n 's/^real-ladybug==\([^ ]*\).*/\1/p' requirements.lock)
        packages=lib/python3.15/site-packages
        id=$(docker create --pull always ghcr.io/olafkfreund/aifactory:latest)
        trap 'docker rm "$id" >/dev/null' EXIT
        for part in "real_ladybug-$version.dist-info" real_ladybug; do
          docker cp -q "$id:/home/projects/MagesticAI/.venv/$packages/$part" ".venv/$packages/"
        done
      '';

      mkDevShell = pkgs: extra:
        pkgs.mkShell {
          name = "aifactory-dev";

          packages = extra ++ [ (bootstrapVenv pkgs) (ladybugInstall pkgs) ] ++ (with pkgs; [
            python315
            nodejs_24
            uv
            just
            git
            gh
          ]);

          # .venv comes first on PATH, also before bootstrap-venv has made it.
          shellHook = ''
            export LD_LIBRARY_PATH="${pkgs.lib.makeLibraryPath (with pkgs; [
              stdenv.cc.cc.lib
              zlib
              libffi
              openssl
            ])}:''${LD_LIBRARY_PATH:-}"
            root=$(git rev-parse --show-toplevel)
            if [ -d "$root/.venv" ] && ! grep -qs '^version.* = 3[.]15' "$root/.venv/pyvenv.cfg"; then
              echo "$root/.venv is not Python 3.15: remove it, then run bootstrap-venv." >&2
            else
              export VIRTUAL_ENV="$root/.venv" PATH="$root/.venv/bin:$PATH"
              [ -d "$root/.venv" ] ||
                echo "AIFactory shell: run bootstrap-venv (Python packages) and npm ci (front end)." >&2
            fi
            unset root
          '';
        };
    in
    {
      devShells = forEachSystem (system: {
        default = mkDevShell nixpkgs.legacyPackages.${system} [ ];
        # CodeQL is not free software, so it has its own shell (.github/codeql/VALIDATION.md).
        codeql =
          let
            pkgs = import nixpkgs {
              inherit system;
              config.allowUnfreePredicate = pkg: nixpkgs.lib.getName pkg == "codeql";
            };
          in
          mkDevShell pkgs [ pkgs.codeql ];
      });
    };
}
