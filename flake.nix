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
      mkDevShell = pkgs: extra:
        pkgs.mkShell {
          name = "aifactory-dev";

          packages = extra ++ (with pkgs; [
            python315
            nodejs_24
            uv
            just
            git
            gh

            # lxml and xmlsec are built from source, against one libxml2 (as in the image)
            pkg-config
            libxml2
            libxslt
            xmlsec
            libtool
            openssl
            zlib
            libffi
          ]);

          shellHook = ''
            export AIFACTORY_ROOT="$PWD"
            export LD_LIBRARY_PATH="${pkgs.lib.makeLibraryPath (with pkgs; [
              stdenv.cc.cc.lib
              zlib
              libffi
              openssl
              libxml2
              libxslt
              xmlsec
              libtool
            ])}:''${LD_LIBRARY_PATH:-}"

            # bootstrap-venv: .venv with the packages of requirements.lock. Run it again after the
            # lock changed.
            bootstrap-venv() (
              set -e
              cd "$AIFACTORY_ROOT"
              if [ ! -d .venv ]; then
                uv venv .venv --python python3.15
              elif ! .venv/bin/python -c 'import sys; sys.exit(sys.version_info[:2] != (3, 15))'; then
                echo ".venv is not Python 3.15: remove it, then run bootstrap-venv again."
                exit 1
              fi
              # The override leaves out real_ladybug, which takes 20 minutes to build (Factory#4000).
              export UV_OVERRIDE=.github/uv-overrides.txt UV_CONSTRAINT=requirements.lock
              uv pip install --python .venv/bin/python --no-binary lxml --no-binary xmlsec \
                -r apps/backend/requirements.txt -r apps/web-server/requirements.txt \
                -r tests/requirements-test.txt
              .venv/bin/python -c 'import real_ladybug' 2>/dev/null ||
                echo "The graph memory needs one more package: run ladybug-install."
            )

            # ladybug-install: real_ladybug has no ready-made Python 3.15 package. Takes the built
            # one out of the released image (x86-64 Linux).
            ladybug-install() (
              set -e
              cd "$AIFACTORY_ROOT"
              site=$(.venv/bin/python -c 'import site; print(site.getsitepackages()[0])')
              id=$(docker create ghcr.io/olafkfreund/aifactory:latest)
              docker cp -q "$id:/home/projects/MagesticAI/.venv/lib/python3.15/site-packages/real_ladybug" "$site/"
              docker rm "$id" >/dev/null
            )
            export -f bootstrap-venv ladybug-install

            if [ -d .venv ]; then
              source .venv/bin/activate
            else
              echo "AIFactory shell: run bootstrap-venv (Python packages) and npm ci (front end)."
            fi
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
