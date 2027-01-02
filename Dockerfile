# =============================================================================
# AIFactory — Chainguard distroless build
# =============================================================================
# Epic #26 (issue #27): port from the legacy Ubuntu Dockerfile to a
# Chainguard base. Each P0 chunk turns one or more tests in tests/docker/
# from skipped → passing.
# =============================================================================

# ---------------------------------------------------------------------------
# Stage 1: Build the React frontend
# ---------------------------------------------------------------------------
# Digest is the OCI image-index (manifest-list) sha256 so buildx can resolve
# the right platform manifest. The version tag is kept alongside the digest as
# a human hint and is ignored by docker when a digest is present.
# Builds are amd64-only; arm64 support removed (not needed).
# The Rollup optional-dep workaround below is kept for safety.
#
# Why not cgr.dev/chainguard/node (issue #1091): this stage was pinned to
# `node:latest-dev@sha256:...`, which cannot work. Chainguard rebuilds
# `latest-*` continuously and garbage-collects superseded digests, so the pin
# 404s within days and `load metadata` fails before the build starts:
#   ERROR: cgr.dev/chainguard/node:latest-dev@sha256:ce3f18...: not found
# The usual answer -- pin a versioned tag by digest -- is not available: the
# public Chainguard catalog publishes only `latest`, `latest-dev`,
# `latest-slim`, `next` and `next-dev` for node. `node:22-dev`, `node:24-dev`
# and `node:24` all 404; versioned tags are a paid Production-tier feature
# under a customer-specific org path. Docker Official Images do retain
# superseded digests for versioned tags (node:24.0.0-bookworm-slim from May
# 2025 still resolves), so a pin here survives while staying reproducible.
#
# Constraints this tag has to satisfy:
#   - node >= 24.0.0, npm >= 10 (root package.json `engines`)
#   - glibc, so the `-gnu` Rollup native binaries installed below are correct;
#     an Alpine/musl variant would need `@rollup/rollup-linux-x64-musl`
# Nothing from this stage ships: only apps/web-server/static is copied into
# the runtime stage, so the base's CVE posture is not part of the attack
# surface. The runtime stage stays on Chainguard, where it does matter.
# Digest bumps land via Dependabot PRs (.github/dependabot.yml).

FROM docker.io/node:24-bookworm-slim@sha256:2fe369e969550cde8e867afc3fe370b260140cab4a23d467074295b42163d553 AS frontend-build

USER root
WORKDIR /build

# Workspace-aware install via root package + the frontend's package.json
COPY package.json package-lock.json ./
COPY apps/frontend-web/package.json apps/frontend-web/

# npm ci leaves out Rollup's per-platform optional-dep native binaries when the
# build target's arch differs from the lockfile-generation host (npm/cli #4828),
# breaking multi-arch Docker builds with:
#   Error: Cannot find module @rollup/rollup-linux-arm64-gnu
# Workaround: install with `npm ci`, then explicitly install both Linux
# rollup native binaries with --no-save so the lockfile stays canonical.
RUN npm ci --workspace=apps/frontend-web \
 && cd apps/frontend-web \
 && npm install --no-save --force \
      @rollup/rollup-linux-x64-gnu \
      @rollup/rollup-linux-arm64-gnu

COPY apps/frontend-web/ apps/frontend-web/
# tsc typechecks the banner test, which imports the shared questions API contract (#3906)
COPY tests/fixtures/questions_api.json tests/fixtures/

# vite.config.ts: build.outDir = '../web-server/static'
RUN mkdir -p apps/web-server/static \
 && cd apps/frontend-web \
 && npm run build

# ---------------------------------------------------------------------------
# Stage 2: Runtime (Chainguard Python, dev variant for now — minimal split
# happens in P0.5 once we know what the runtime *actually* needs)
# ---------------------------------------------------------------------------
# Runtime Node comes from the official image, not apk (Factory#1710). Same
# digest as frontend-build, so both move together in one Dependabot bump.
FROM docker.io/node:24-bookworm-slim@sha256:2fe369e969550cde8e867afc3fe370b260140cab4a23d467074295b42163d553 AS node-runtime

# ---------------------------------------------------------------------------
# py-build: compiles the Python venv (#1842). Compilers and -dev headers stay
# here; only the finished venv is copied into `runtime`.
# ---------------------------------------------------------------------------
FROM ghcr.io/olafkfreund/aifactory-base:py-build-20270102-329197e-53258700572-1@sha256:6c50d278334913ef9f7a3c2ce5319d65abe6eb28b114b0bb829de0760670acb5 AS py-build

USER root

# xmlsec's build links -lxmlsec1-openssl; Wolfi ships only the versioned soname.
# Resolved at build time so a Wolfi xmlsec rev does not break cold builds.
RUN so="$(cd /usr/lib && ls libxmlsec1-openssl.so.* 2>/dev/null | head -1)" \
 && [ -n "$so" ] || { echo "no /usr/lib/libxmlsec1-openssl.so.* (xmlsec-openssl)"; exit 1; } \
 && ln -sf "$so" /usr/lib/libxmlsec1-openssl.so \
 && test -e /usr/lib/libxmlsec1-openssl.so

COPY requirements.lock requirements-build.lock /tmp/

RUN python3 -m venv /home/projects/MagesticAI/.venv

# Install from the hash-pinned lock, NOT from the two requirements.txt files
# (#1284). Those declare `>=` floors, so installing from them made every image
# build resolve whatever PyPI served that minute and recorded nothing about what
# landed — the only class of external reference in this repo that was still
# mutable, in the one process that holds the agent's credentials.
#
# requirements.lock is the compiled closure of exactly those two files, so the
# declared floors are unchanged; --require-hashes is what makes it load-bearing.
# Without that flag pip would happily accept a substituted artifact, and the file
# would be documentation rather than a control. It also makes pip fail closed on
# an out-of-date lock: a dependency added to requirements.txt but not compiled in
# is absent here, the import fails at runtime, and the ci.yml `deps-lock-drift`
# job is what catches that in review instead.
#
# Regeneration commands live in the lockfile headers.
#
# --require-hashes covers only the named files, so the sdist builds below run
# with --no-build-isolation: otherwise pip fetches each sdist's build backend
# (setuptools, Cython, setuptools_scm, ...) unhashed. They come from the hashed
# requirements-build.lock instead and are uninstalled afterwards, except any the
# runtime lock also needs, so `runtime` does not ship them.
#
# --no-binary: xmlsec and real-ladybug have no cp315 wheel; lxml must link the
# same system libxml2 as xmlsec, or `import xmlsec` fails with "libxml2 library
# version mismatch". lxml is installed first because xmlsec compiles against
# its headers (xmlsec's own build pin, lxml==6.0.2, is not used).
# CXXFLAGS: real-ladybug's vendored thrift headers miss <cstdint> under GCC 16;
# drop it once upstream fixes the include.
RUN set -e; pip=/home/projects/MagesticAI/.venv/bin/pip; cd /tmp; \
    $pip install --no-cache-dir --require-hashes -r requirements-build.lock; \
    awk '/^lxml==/{p=1;print;next} p&&/^[^ ]/{exit} p' requirements.lock > lxml.lock; \
    grep -q '^lxml==' lxml.lock; \
    $pip install --no-cache-dir --require-hashes --no-build-isolation \
        --no-binary lxml --no-deps -r lxml.lock; \
    CXXFLAGS="-include cstdint" $pip install --no-cache-dir --require-hashes \
        --no-build-isolation --no-binary lxml,xmlsec,real-ladybug \
        -r requirements.lock; \
    names() { sed -n 's/^\([A-Za-z0-9._-]*\)==.*/\1/p' "$1" | sort; }; \
    names requirements-build.lock > build.names; names requirements.lock > run.names; \
    grep -vxFf run.names build.names | xargs -r $pip uninstall -y; \
    $pip uninstall -y pip

FROM ghcr.io/olafkfreund/aifactory-base:runtime-20270102-329197e-53258700572-1@sha256:f075db15761e6f540a18bfcfce4a4ab4f996f858a3b777df3948d2adf50147d8 AS runtime

USER root

# Node from the official image (Factory#1710). apk `nodejs` is rebuilt on the
# rolling index against the newest glibc, while this base pins glibc exactly in
# /etc/apk/world, and apk deps are unversioned sonames. apk node needed exactly
# the image's GLIBC_2.44 (zero headroom) and broke every PR on 2026-09-03. The
# official binary needs GLIBC_2.28 and only libc/libm/libdl/libpthread/
# libstdc++/libgcc_s/libatomic (all in the base); libuv/OpenSSL/ICU are bundled.
COPY --from=node-runtime /usr/local/bin/node /usr/local/bin/node
# Keep the original npm and its vulnerable bundled dependencies out of lower layers.
# The compatibility helper verifies the original tar callers before migrating them.
# The bundled brace-expansion, undici and http-cache-semantics (CVE-2026-93750)
# versions also fail the Trivy gate (Factory#1710, #1634, #2361). Drop each override once npm bundles its fixed version.
RUN --mount=type=bind,from=node-runtime,source=/usr/local/lib/node_modules/npm,target=/tmp/npm-original \
    --mount=type=bind,source=docker/npm-tar-compat.cjs,target=/tmp/npm-tar-compat.cjs \
    set -eu; \
    root=/usr/local/lib/node_modules/npm; \
    work=$(mktemp -d); \
    export npm_config_cache="$work/cache"; \
    mkdir -p "$root"; \
    cp -a /tmp/npm-original/. "$root/"; \
    ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm; \
    ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx; \
    npm install -g npm@11.19.1; \
    for p in brace-expansion@5.0.12 undici@6.29.1 http-cache-semantics@4.3.0; do \
        dest="$root/node_modules/${p%@*}"; \
        npm pack "$p" --ignore-scripts --pack-destination "$work" >/dev/null; \
        rm -rf "$dest"; \
        mkdir "$dest"; \
        tar xzf "$work/${p%@*}-${p#*@}.tgz" -C "$dest" --strip-components=1; \
    done; \
    npm pack tar@8.1.5 --ignore-scripts --pack-destination "$work" >/dev/null; \
    node -e "const hash = require('node:crypto').createHash('sha512').update(require('node:fs').readFileSync(process.argv[1])); \
        require('node:assert/strict').equal(hash.digest('base64'), '59kJNNa8gqGzB/R+qFijxZx6HY0ItDoEutkEG9BY00b4vbJ9F3QdP4jLg9LkP6sG0fPSBL9wVSCrEhFRHEbjaA==')" "$work/tar-8.1.5.tgz"; \
    node /tmp/npm-tar-compat.cjs "$root"; \
    rm -rf "$root/node_modules/tar"; \
    mkdir "$root/node_modules/tar"; \
    tar xzf "$work/tar-8.1.5.tgz" -C "$root/node_modules/tar" --strip-components=1; \
    for p in brace-expansion@5.0.12 undici@6.29.1 http-cache-semantics@4.3.0 tar@8.1.5; do \
        node -e "require('node:assert/strict').equal(require(process.argv[1]).version, process.argv[2])" \
            "$root/node_modules/${p%@*}/package.json" "${p#*@}"; \
    done; \
    npm --version; \
    rm -rf "$work"
# .nvmrc is the one declaration of the Node major: fail the build on drift.
COPY .nvmrc /tmp/.nvmrc
RUN want="$(tr -dc '0-9.' < /tmp/.nvmrc | cut -d. -f1)" \
 && have="$(node -p 'process.versions.node.split(".")[0]')" \
 && [ -n "$want" ] && [ "$want" = "$have" ] \
 || { echo "Node major drift: .nvmrc=$want runtime=$have (Factory#1710)"; exit 1; } \
 && rm /tmp/.nvmrc

# Node must come only from the node-runtime COPY above, never from apk: an apk
# nodejs would be rebuilt against a glibc newer than this base pins and break
# the build (Factory#1710). Check the packages baked into the runtime base.
RUN if apk info 2>/dev/null | grep -q '^nodejs'; then \
      echo "apk nodejs is installed; runtime Node must come from node-runtime (Factory#1710)"; exit 1; \
    fi

# RFC-0016 #674: the per-language build toolchains (go/rust/maven/openjdk/cmake/
# build-base) that USED to be baked here have been REMOVED. AIFactory builds and
# gates now run on the Nix Job-per-task substrate (AIFACTORY_SANDBOX_BACKEND=
# nixjob): each task's flake — materialized from the contract `environment` —
# supplies the exact toolchain inside an ephemeral k8s Job on the thin nix-base
# image, backed by a warm /nix store. This image is now a THIN control-plane
# image (agent + git + node + sandbox), not a multi-language build host. The
# `binutils>=2.46-r2` Trivy patch went with build-base (binutils was only present
# as its dependency on the fat base), so it is removed too. Live-proven 2026-06-20:
# a real Go gate ran green via the nixjob backend (go1.26.3 from Nix, not this
# image). DO NOT re-add toolchains here — add packages to the task flake instead.

# Epic #44 R3 — optionally bundle the rmux binary.
#
# Build args:
#   WITH_RMUX=false   (default — bank-pilot image; no rmux binary at all)
#   WITH_RMUX=true    (dev/demo image; pins rmux v0.3.1 by SHA-256)
#
# CI matrix builds both: ``aifactory:vX`` (default) and ``aifactory:vX-rmux``.
# Bank-pilot image's Trivy report + Syft SBOM contain no rmux components.
#
# Arch support: only ``x86_64-unknown-linux-gnu`` is available upstream as
# of v0.3.1 (no aarch64 Linux build yet — tracked in Helvesec/rmux roadmap).
# ARM64 builds fail-fast with a clear message rather than silently install
# the wrong binary.
ARG WITH_RMUX=false
ARG RMUX_VERSION=0.3.1
# SHA-256 of rmux-v0.3.1-x86_64-unknown-linux-gnu.tar.gz from upstream
# SHA256SUMS file.  Bump together with RMUX_VERSION on upgrades.
ARG RMUX_SHA256_AMD64=511d3caceea4fcbc1458877a192efffcde5ceb1455f040f1a79c63ab00804cf8
RUN set -eu; \
    if [ "$WITH_RMUX" = "true" ]; then \
      arch="$(uname -m)"; \
      case "$arch" in \
        x86_64) \
          target="x86_64-unknown-linux-gnu"; \
          sha="${RMUX_SHA256_AMD64}" \
          ;; \
        *) \
          echo "WITH_RMUX=true: unsupported arch '$arch' (rmux v${RMUX_VERSION} ships x86_64 Linux only)" >&2; \
          exit 1 \
          ;; \
      esac; \
      curl -fsSL --retry 5 --retry-max-time 300 "https://github.com/Helvesec/rmux/releases/download/v${RMUX_VERSION}/rmux-v${RMUX_VERSION}-${target}.tar.gz" \
           -o /tmp/rmux.tar.gz; \
      echo "${sha}  /tmp/rmux.tar.gz" | sha256sum -c -; \
      mkdir -p /tmp/rmux-extract; \
      tar -xzf /tmp/rmux.tar.gz -C /tmp/rmux-extract; \
      find /tmp/rmux-extract -name rmux -type f -executable -exec install -m 0755 {} /usr/local/bin/rmux \; ; \
      rm -rf /tmp/rmux.tar.gz /tmp/rmux-extract; \
      /usr/local/bin/rmux -V; \
    else \
      echo "rmux integration not bundled (WITH_RMUX=false — bank-pilot image)"; \
    fi

# Project layout (keeping the legacy path under /home/projects for minimum
# diff with the existing Dockerfile; P0.4 may relocate to /app under nonroot)
RUN mkdir -p /home/projects/MagesticAI \
 && chown -R nonroot:nonroot /home/projects

# Copy project sources (respects .dockerignore)
COPY --chown=nonroot:nonroot . /home/projects/MagesticAI/

# Copy built frontend assets from Stage 1
COPY --from=frontend-build --chown=nonroot:nonroot \
    /build/apps/web-server/static/ \
    /home/projects/MagesticAI/apps/web-server/static/

# Drop to nonroot for venv + npm config (writeable paths only)
USER nonroot

# Configure npm global install dir under the nonroot home
RUN mkdir -p /home/nonroot/.npm-global \
 && npm config set prefix /home/nonroot/.npm-global

# Bake the provider coder CLIs into the image so the control-plane boot never
# npm-installs them (mirrors TFactory #791: the install-clis init container hung
# 8+ min on a slow registry and stalled the rollout). .npm-global/bin is already
# on PATH (copilot is already baked below the same way). Versions pinned here.
#
# The pins are watched by the hub `agent-CLI freshness` job
# (Factory/scripts/check_cli_freshness.py --open-bump-pr), which proposes bumps
# as `chore/agent-cli-pins` across all three service repos at once and never
# merges them, plus factory-gitops/.github/workflows/cli-canary.yml, which
# asserts every repo pins all three CLIs identically and that each pin installs
# and launches.
#
# NOT Dependabot, whatever an earlier version of this comment claimed
# (factory-gitops#206). Dependabot's Dockerfile parser reads `FROM` lines only —
# no package-ecosystem parses shell arguments inside a RUN layer, so it cannot
# see the `@version` on the npm install below and never could. It does cover the
# `FROM` lines in this file, and nothing else in it.
#
# `install.cjs` is NOT redundant with the npm postinstall (Factory#383). The
# postinstall downloads the 275 MB platform-native binary correctly, but leaves
# `bin/claude.exe` as the 11-line stub that ships in the package — a script whose
# whole body prints "native binary not installed" and exits 1. So `claude` on
# PATH was broken in every control-plane pod while the binary underneath it ran
# fine, and the stub's own error blames --ignore-scripts / --omit=optional,
# neither of which is used here. Re-running install.cjs completes the swap.
#
# `claude --version` is the point of the fix, not decoration: this shipped broken
# because nothing asserted the CLI works. Full path, since PATH is set for the
# runtime user rather than for RUN.
#
# #1621 extends that assertion to codex and gemini. They had none, and they are
# exactly the two the build Job's install-clis initContainer was re-fetching per
# pod — its stale justification claimed this image lacked them. With that
# initContainer gone, a build gets its CLIs from here and nowhere else, so a
# missing one must fail the IMAGE build (once, in CI) rather than every build
# that needs it. The `antigravity` symlink is asserted through gemini, which it
# points at.
RUN npm install -g \
        @anthropic-ai/claude-code@2.1.358 \
        @openai/codex@0.180.0 \
        @google/gemini-cli@0.74.1 \
 && node /home/nonroot/.npm-global/lib/node_modules/@anthropic-ai/claude-code/install.cjs \
 && /home/nonroot/.npm-global/bin/claude --version \
 && /home/nonroot/.npm-global/bin/codex --version \
 && /home/nonroot/.npm-global/bin/gemini --version \
 && npm cache clean --force \
 && ln -sf /home/nonroot/.npm-global/bin/gemini /home/nonroot/.npm-global/bin/antigravity \
 && /home/nonroot/.npm-global/bin/antigravity --version

# Google Antigravity CLI (`agy`) — a SEPARATE product from @google/gemini-cli,
# despite the `antigravity` alias above suggesting otherwise. That alias makes
# the "Antigravity" provider really gemini-cli under another name, so it can
# only reach the models gemini-cli knows (up to gemini-3.5-flash); the Gemini
# 3.6/3.7 family is served by the real CLI only.
#
# Installed as `agy` ALONGSIDE the alias rather than over it, deliberately: the
# real CLI needs its own sign-in, which no image can bake, so replacing the
# alias would trade a working Gemini path for one that fails on auth. Providers
# opt into `agy` per model; the alias keeps serving everything as before.
# NOTE the flag spellings differ — gemini-cli's `--yolo` is
# `--dangerously-skip-permissions` here — so a provider pointed at `agy` must
# build its own argv rather than reuse the gemini one.
#
# Distributed as a single glibc-linked Go binary via a GCS tarball, not npm; the
# canonical URL comes from the auto-updater manifest at
#   https://antigravity-cli-auto-updater-974169037036.us-central1.run.app/manifests/linux_amd64.json
# To bump: read `version` + `url` from that manifest and recompute the sha256.
# The checksum is verified rather than trusted — this is an unsigned binary from
# a mutable bucket, so a silent swap upstream must fail the build, not ship.
# `--version` is asserted for the same reason `claude --version` is above.
ARG ANTIGRAVITY_VERSION=1.1.16-6607970839166976
ARG ANTIGRAVITY_SHA256=7742953b7835b457e9102f1357a493913657dfd147435584f609d58356ec085a
RUN set -eu; \
    url="https://storage.googleapis.com/antigravity-public/antigravity-cli/${ANTIGRAVITY_VERSION}/linux-x64/cli_linux_x64.tar.gz"; \
    curl -fsSL --retry 5 --retry-max-time 300 -o /tmp/antigravity.tgz "$url"; \
    echo "${ANTIGRAVITY_SHA256}  /tmp/antigravity.tgz" | sha256sum -c -; \
    tar xzf /tmp/antigravity.tgz -C /tmp antigravity; \
    install -m 0755 /tmp/antigravity /home/nonroot/.npm-global/bin/agy; \
    rm -f /tmp/antigravity.tgz /tmp/antigravity; \
    /home/nonroot/.npm-global/bin/agy --version

# GitHub Copilot CLI — pre-installed so the CopilotAgenticProvider finds `copilot`
# on PATH (unlike claude-code, which the Claude runtime npm-installs on demand).
# The provider requires the CLI present; runtime selection is still gated by
# AIFACTORY_RUNTIMES + a Copilot subscription sign-in on the pod (AIFactory #790).
#
# Pre-bake the coder's MCP stdio servers too (#816). The Claude session spawns
# them via `npx` at connect (core/client.py); on a cold or network-restricted
# runner that npx fetch stalls and — historically — burned the whole build to the
# deadline. Installing them globally means npx resolves them locally and never
# hits the registry at connect. The connect watchdog (#816 fix #1) is the safety
# net; this removes the stall itself for batch/offline runs.
RUN npm install -g \
    @github/copilot \
    @upstash/context7-mcp \
    @playwright/mcp

# Supply-chain: @github/copilot vendors `foundry-local-sdk` (Microsoft Foundry
# *local-model* runtime) deep inside its platform bundle, and that subtree drags
# in a string of HIGH npm CVEs — adm-zip 0.5.17 (CVE-2026-39244, ZIP DoS),
# serialize-javascript 6.0.2 (GHSA-5c6j-r48x-rmvq, RCE), and more surface as each
# is patched. AIFactory only uses copilot as a GitHub-hosted agentic coder; the
# local-foundry path is never exercised, so the whole subtree is unused dead
# weight. Remove it outright to clear the entire vuln class at once, then smoke
# the CLI so the build fails if copilot actually needed it.
RUN set -eux; \
    find /home/nonroot/.npm-global -type d -name foundry-local-sdk -prune -exec rm -rf {} +; \
    left="$(find /home/nonroot/.npm-global -type d -name foundry-local-sdk)"; test -z "$left"; \
    test -x /home/nonroot/.npm-global/bin/copilot; \
    rm -rf /home/nonroot/.cache/copilot
# NB: do NOT execute `copilot` here — the CLI self-downloads its platform runtime
# bundle (which re-vendors foundry-local-sdk + adm-zip) into ~/.cache/copilot on
# first run, which would bake the vuln back into the image. `test -x` verifies the
# install without triggering that fetch; the runtime re-fetch is ephemeral pod
# cache, not part of the scanned image.

# Single Python venv shared by web-server and backend scripts (matches
# agent_service.py's sys.executable expectations). Built in `py-build` from the
# hash-pinned lock (#1284); copied after the source COPY so it is not clobbered.
#
# pip is removed from the venv in the same layer that finishes using it, and
# the base copies are removed in docker/base.Dockerfile. Ported from PFactory#679, which hit
# and solved this first; TFactory#1277 is the same two findings here.
#
# The two HIGH findings this clears are NOT project dependencies — neither
# requirements file nor requirements.lock carries msgpack or setuptools. Both
# are declared by pip 26.2.1's own vendored SBOM, `pip/_vendor/bom.cdx.json`
# (msgpack 1.1.2, GHSA-6v7p-g79w-8964; setuptools 70.3.0, CVE-2025-47273),
# which is what Trivy reads. A lock entry therefore cannot touch them: verified
# by installing `msgpack>=1.2.1` and `setuptools>=78.1.1` into this venv and
# re-scanning — pip ships 1.2.2 and 84.0.0 ALONGSIDE the vendored entries and
# Trivy still reports 1.1.2 and 70.3.0. No pip upgrade clears them either:
# 26.2.1 IS the latest release, and pip main still vendors setuptools 70.3.0.
#
# pip is build-time-only here — runtime never installs packages, and cluster
# egress allows apk + npm only, so an in-pod `pip install` could not reach PyPI
# anyway. The later `build-runtime` stage provisions via Nix and npm and
# never calls pip, so removing it here does not affect the -nix image.
COPY --from=py-build --chown=nonroot:nonroot \
    /home/projects/MagesticAI/.venv /home/projects/MagesticAI/.venv

# Git identity for in-container worktree operations
RUN git config --global user.name "AIFactory" \
 && git config --global user.email "aifactory@container" \
 && git config --global credential."https://github.com".helper "!gh auth git-credential"

# The credential helper above is what makes `git push` work at all. `gh` is
# authenticated from GITHUB_TOKEN in the pod env, but git cannot see gh's
# credential on its own, so a push to the https origin has no username to send
# and dies non-interactively with:
#   fatal: could not read Username for 'https://github.com': No such device or
#   address
# — which surfaced as an HTTP 409 on /worktree/create-pr: the build finished,
# every subtask passed, and the branch never left the pod.
#
# Set globally rather than per-command because AIFactory pushes from five
# separate call sites (pr_endgame, routes/pr, completion_orchestration), and a
# sixth added later would silently inherit the broken behaviour. No secret is
# stored — the helper shells out to gh, which reads its own token from the
# environment (cf. env-not-argv). TFactory scopes the same helper per-command
# instead, which suits its ephemeral verify Job; this is a long-lived pod.

# Persistent data directory
RUN mkdir -p /home/nonroot/.aifactory

# ---------------------------------------------------------------------------
# Environment
# ---------------------------------------------------------------------------
ENV APP_HOST=0.0.0.0 \
    APP_PORT=3101 \
    APP_BACKEND_PATH=/home/projects/MagesticAI/apps/backend \
    APP_PROJECTS_DATA_DIR=/home/nonroot/.aifactory \
    APP_DEFAULT_SHELL=/bin/bash \
    PYTHONUNBUFFERED=1 \
    PATH="/home/nonroot/.npm-global/bin:/home/projects/MagesticAI/.venv/bin:$PATH"

EXPOSE 3101

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD curl -f http://localhost:3101/api/health || exit 1

WORKDIR /home/projects/MagesticAI/apps/web-server

# Direct CMD — no shell wrapper. Egress control belongs in K8s NetworkPolicy
# (P4 of Epic #26), not in an entrypoint script. Runs as `nonroot` (uid 65532)
# from this point onwards.
#
# Explicitly clear the entrypoint inherited from cgr.dev/chainguard/python
# (which is `/usr/bin/python`) so `docker run image <cmd>` works portably.
# Absolute path to the venv python so we never depend on PATH ordering.
ENTRYPOINT []
CMD ["/home/projects/MagesticAI/.venv/bin/python", "-m", "server.main"]

# ---------------------------------------------------------------------------
# Stage: gateway (the ``-gateway`` image tag) -- Factory#1959
# ---------------------------------------------------------------------------
# Stdlib-only model gateway: one file, no venv, no app code. Built with
# ``--target gateway``; its base is refreshed by the weekly base workflow.
FROM ghcr.io/olafkfreund/aifactory-base:gateway-20270102-329197e-53258700572-1@sha256:2997920b2f4d419b9272239068d1648769ea615aebfa2a9cf78b45d0b0087b1d AS gateway

USER root

# COPY creates /app without the execute bit here, so the nonroot user cannot
# traverse it; create it explicitly.
RUN mkdir -m 0755 /app
COPY --chmod=0644 apps/model-gateway/gateway.py /app/gateway.py
# Price source for spend attribution (GATEWAY_METRICS=on); the vendored hub catalog.
COPY --chmod=0644 apps/backend/core/model-catalog.json /app/model-catalog.json

USER 65532
EXPOSE 8080
ENTRYPOINT ["python", "/app/gateway.py"]

# ---------------------------------------------------------------------------
# Stage 3: build-runtime (the ``-nix`` variant) — runtime image + baked Nix
# ---------------------------------------------------------------------------
# RFC-0017 #190: packed (multi-node) build Jobs must NOT mount the warm-store
# ``aifactory-nix-store`` PVC — it is RWO ``local-path`` and its PV is
# nodeAffinity-pinned to one node, so mounting it re-pins every build Job there
# (defeating the /work depin). This variant bakes the Nix store INTO the image
# so a packed build Job sources nix from the image and carries zero node
# affinity. Pair it with ``AIFACTORY_PACKED_NIX_IN_IMAGE=true`` (which drops the
# PVC mount on the packed path) by pointing ``AIFACTORY_BUILD_IMAGE`` at a
# ``:vX-nix`` tag in gitops.
#
# Only the ``:vX-nix`` tag is built from this stage (CI passes target=runtime
# for the default + rmux images, target=build-runtime here). The default
# bank-pilot / rmux images are byte-for-byte unchanged — no nix, no size bump.
FROM ghcr.io/olafkfreund/aifactory-base:build-runtime-20270102-329197e-53258700572-1@sha256:abe9c486f2d2aafdf61de9a209ebecb814c814e31f6cb9b19ab906f2e3e56b8e AS build-runtime

USER root

COPY --from=runtime /usr/local/ /usr/local/
COPY --from=runtime --chown=65532:65532 /home/projects/ /home/projects/
COPY --from=runtime --chown=65532:65532 /home/nonroot/ /home/nonroot/

ENV APP_HOST=0.0.0.0 \
    APP_PORT=3101 \
    APP_BACKEND_PATH=/home/projects/MagesticAI/apps/backend \
    APP_PROJECTS_DATA_DIR=/home/nonroot/.aifactory \
    APP_DEFAULT_SHELL=/bin/bash \
    PYTHONUNBUFFERED=1 \
    PATH="/home/nonroot/.npm-global/bin:/home/projects/MagesticAI/.venv/bin:$PATH"

EXPOSE 3101

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD curl -f http://localhost:3101/api/health || exit 1

WORKDIR /home/projects/MagesticAI/apps/web-server

# Pull the Nix store directly from the substrate image via ``COPY --from=<ref>``
# (a LITERAL external image — a stage-local ARG here fails on the classic builder
# with "invalid reference format", so we hardcode the tag). This avoids adding a
# ``FROM <substrate>`` line, which would (a) be amd64-only and so fail the P0
# multi-arch invariant, and (b) be a floating-tag base the P0 digest-pin gate
# rejects. The ref mirrors ``DEFAULT_NIX_IMAGE`` in core/job_dispatch.py.
#
# Split the copy for build speed + cache reuse (smaller/faster than a single
# chowned tree):
#   * /nix/store — the multi-GB content-addressed blobs — copied UNCHOWNED.
#     Chowning it would rewrite every inode and bust BuildKit's layer reuse
#     (slow build, fat cache). Store paths are world-readable (mode 0444/0555),
#     so nonroot can read + exec them — which is all a WARM build (toolchains
#     already in the substrate) needs.
#   * /nix/var — the sqlite db, profiles and gcroots (small) — chowned to the
#     sandbox uid so nonroot nix can open its db + take locks.
# Limitation: the store is read-only to nonroot, so a COLD flake (a derivation
# not already in the substrate) can't write new paths. Warm builds — the packed
# multi-node case we're unblocking — work; cold-write support is a follow-up
# (writable overlay at Job runtime) tracked on the slice-3 issue.
#
# This pin DELIBERATELY lags the gate image (AIFactory#1541). Language toolchain
# closures (python/kotlin/swift) are warmed into factory-runner-nix for the GATE
# Job, which runs AIFACTORY_SANDBOX_IMAGE (pinned by digest in factory-gitops and
# bumped by factory-runners' CD after signing). Nothing in this image runs a
# language `nix develop`: the build Job is not nix-develop wrapped
# (build_backend.py, nix_develop=False) and gates run in their own Job (#1525).
# So the coder's own commands see this image's PATH only: see the RUN below.
COPY --from=ghcr.io/olafkfreund/factory-runner-nix:latest@sha256:28c94cf7552f81dcf24c556ae74a5220b84eb1ebe9e9bb6e58d67c346d143e1e /nix/store /nix/store
COPY --from=ghcr.io/olafkfreund/factory-runner-nix:latest@sha256:28c94cf7552f81dcf24c556ae74a5220b84eb1ebe9e9bb6e58d67c346d143e1e --chown=65532:65532 /nix/var /nix/var

# Go and Rust for the coder's own commands (#2640): without them it can neither
# compile nor test what it writes, nor create go.sum or Cargo.lock. The revision is
# DEFAULT_NIXPKGS (core/nix_provisioner.py), so the coder and the gates use the same
# versions; tests/test_build_image_toolchain.py keeps the two equal.
# --max-jobs 0: ready, signed packages only. The out-links are garbage collection roots.
RUN set -e; export HOME=/tmp/nix-root; mkdir -p "$HOME"; \
    nixpkgs=github:NixOS/nixpkgs/567a49d1913ce81ac6e9582e3553dd90a955875f; \
    /nix/var/nix/profiles/default/bin/nix \
      --extra-experimental-features "nix-command flakes" \
      --option build-users-group "" --option sandbox false \
      build --max-jobs 0 --out-link /nix/var/nix/gcroots/coder \
      "$nixpkgs#go" "$nixpkgs#rustc" "$nixpkgs#cargo" "$nixpkgs#clippy" "$nixpkgs#rustfmt"; \
    for out in /nix/var/nix/gcroots/coder*; do \
      ln -s "$(readlink -f "$out")"/bin/* /usr/local/bin/; \
    done; \
    chown -R 65532:65532 /nix/var; rm -rf "$HOME"

# Browser evidence (screencasts + screenshots) for the coder image only -- the
# API server in the `runtime` stage has no use for a browser and should not
# carry its CVE surface.
#
# Egress from the build Job reaches exactly two places: the Wolfi apk mirror and
# the npm registry. Every binary CDN is blocked -- Playwright's own browser
# download opens, delivers ~9MB of a ~170MB Chromium, then stalls forever, and
# `ffmpeg-static` fails the same way against GitHub releases. So both the
# browser and its encoder have to arrive through the two channels that work:
#   * chromium            -- from apk.
#   * @ffmpeg-installer   -- ships the binary INSIDE the npm tarball (no
#                            postinstall download), and unlike Wolfi's ffmpeg it
#                            carries libvpx, which Playwright's webm pipeline
#                            requires (`-deadline` is a libvpx private option;
#                            without it ffmpeg exits before writing a frame).
#
# Playwright resolves these from versioned cache dirs BEFORE consulting any
# PLAYWRIGHT_*_EXECUTABLE_PATH env var, so pointing at them needs symlinks, not
# environment. The revisions are derived from `--dry-run` rather than hardcoded
# so a playwright bump re-links instead of silently falling back to a download
# that cannot finish.
RUN npm install -g playwright@1.49.0 @ffmpeg-installer/linux-x64 \
 && FF="$(find /usr/local/lib/node_modules/@ffmpeg-installer -name ffmpeg -type f | head -1)" \
 && test -n "$FF" && chmod 0755 "$FF" \
 && export PLAYWRIGHT_BROWSERS_PATH=/home/nonroot/.cache/ms-playwright \
 && npx playwright install --dry-run chromium-headless-shell 2>/dev/null \
      | awk '/Install location/{print $NF}' \
      | while read -r d; do \
          case "$d" in \
            *chromium_headless_shell-*) mkdir -p "$d/chrome-linux" \
              && ln -sf /usr/bin/chromium-browser "$d/chrome-linux/headless_shell" ;; \
            *ffmpeg-*) mkdir -p "$d" && ln -sf "$FF" "$d/ffmpeg-linux" ;; \
          esac; \
        done \
 && chown -R 65532:65532 /home/nonroot/.cache \
 && test -L "$(find /home/nonroot/.cache/ms-playwright -name headless_shell | head -1)" \
 && test -L "$(find /home/nonroot/.cache/ms-playwright -name ffmpeg-linux | head -1)"

USER nonroot

# nix resolves from the baked default profile; flakes on; reuse the apk cert
# bundle already present in the runtime stage (ca-certificates).
ENV PATH="/nix/var/nix/profiles/default/bin:${PATH}" \
    NIX_CONFIG="experimental-features = nix-command flakes" \
    NIX_SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt \
    SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt

# Build-time smoke: nix is on PATH AND nonroot can open the db / read the store
# (validates the /nix/var chown + world-readable store via a pure eval).
RUN nix --version && [ "$(nix eval --expr '1 + 1')" = "2" ]
RUN go version && cargo --version && rustc --version && cargo clippy --version && cargo fmt --version

ENTRYPOINT []
CMD ["/home/projects/MagesticAI/.venv/bin/python", "-m", "server.main"]
