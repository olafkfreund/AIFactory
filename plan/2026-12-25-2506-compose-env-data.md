---
status: approved
issue: 2506
spec: spec/2026-12-25-2506-compose-env-data.md
tiers:
  1: "heavy — deployment file, secrets now reach the container"
  2: "light — documentation and comments, checked by reading against server/config.py"
reviewers:
  - agy (plan)
  - agy (diff)
files:
  - docker-compose.yml
  - tests/test_compose_file.py
  - .env.example
  - ContainerAPP.md
  - CHANGELOG.md
  - .dockerignore
  - .gitignore
  - intent/2026-12-25-2506-compose-env-data.md
  - spec/2026-12-25-2506-compose-env-data.md
  - plan/2026-12-25-2506-compose-env-data.md
dependencies: []
---

# Plan: compose .env and data folder ownership

`reviewers:` agy (plan) because the step is heavy; agy (diff) for a second
provider on the change. No handed-off steps.

Decided by the manager on the owner's pre-approval of 2026-12-23:

- `env_file` `.env` with `required: false` (Docker Compose 2.24.0 or newer;
  `podman-compose` 1.2.0 or newer, older ones fail on this form).
- `APP_HOST`, `APP_PORT`, `APP_PROJECTS_DATA_DIR`, `APP_BACKEND_PATH` and
  `APP_DEBUG` are fixed in `environment`, which wins over `.env`.
- `HOME=/home/nonroot` is fixed there too: the token and database live under it.
  `PATH` and `APP_DEFAULT_SHELL` are only warned about.
- Keep the `./data` bind mount. No extra service and no `depends_on`:
  `app.command` stops with the one `chown` command when the folder is not
  writable, else execs the Dockerfile `CMD`. Only the user re-owns files. This
  replaces the drafted `data-init` service (spec, "Alternatives rejected").
- The printed command mounts `${AIFACTORY_DATA_DIR:-./data}`, filled in by
  compose, inside a quoted heredoc. It says to add `sudo` if the stack was
  started with `sudo`.
- `data/` stays out of the image build context and out of git.
- AIFactory only; TFactory and PFactory follow. The PR says `Refs #2506`.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 `.env` reaches the app, and is optional | `tests/test_compose_file.py`; `docker compose config --quiet` with and without `.env` | pre-merge |
| O2 a clear stop, not a traceback, on an unwritable data folder | `tests/test_compose_file.py` runs the script and compares the command with `ContainerAPP.md` | pre-merge |
| O3 no file is re-owned without the user | `tests/test_compose_file.py`: only the `app` service, no `chown` outside the printed text | pre-merge |
| O1, O4 a real start with Docker and Podman, with a `.env` value | Post-merge 1 to 3 | post-merge |

## Steps

1. `docker-compose.yml`, `tests/test_compose_file.py` (new): add the test first
   and see it fail. Then on `app` add `env_file`, the five `environment` entries
   and the `command` script; update the header comments (compose 2.24.0,
   podman-compose 1.2.0). Keep `user`, `cap_drop` and `restart`. Write `$$` for a
   literal `$`; the data folder path alone is written with one `$`, so compose
   fills it in. Add `data/` to `.dockerignore` and `/data/` to `.gitignore`.
   → verify by `pytest tests/test_compose_file.py` and
   `docker compose config --quiet`.
   Deps: none
   Traps: the exec line must equal the Dockerfile's last `CMD`;
   `docker compose config` with a real `.env` prints its values, so use
   `--quiet`; run no container.
   Skills: none
2. `.env.example`, `ContainerAPP.md`, `CHANGELOG.md` (`[Unreleased]`, `Fixed`):
   say that every `.env` value is passed in and `$` needs single quotes; that
   `apps/*/.env` are not read by compose; that `APP_CORS_ORIGINS` replaces the
   localhost defaults; not to set `PATH`, and that the image has no `zsh`. In
   `ContainerAPP.md` add a "Data folder" section with the same `chown` command as
   the script (also for `PermissionError`); name the fixed variables and drop
   them from the "Key vars" table; say to check `.env` before upgrading
   (`APP_API_TOKEN`, `APP_DISABLE_AUTH`, wildcard `APP_CORS_ORIGINS`, incomplete
   KMS setting, `DATABASE_URL`). Fix its false statements: base image, runtime
   user, venv path, data folder, `down -v` (a bind mount stays), `.token` not
   generated when `APP_API_TOKEN` is set.
   → verify by reading against `apps/web-server/server/config.py`, `paths.py`,
   `database/engine.py`, `crypto/kms/__init__.py`, `crypto/kms/fernet.py`,
   `Dockerfile`, `docker/base.Dockerfile` and `docker-compose.yml`.
   Deps: 1
   Traps: never put a secret value in the files.
   Skills: none

## Post-merge

1. On a fresh clone on Linux with no `data/`, and `.env` holding only
   `APP_MAX_TERMINALS=7`, run `docker compose up -d --build`. `docker compose logs
   app` shows the message. Run the printed command; the app then starts by
   itself, `curl -fsS http://localhost:3101/api/health` succeeds, and
   `docker compose exec app printenv APP_MAX_TERMINALS` prints `7`.
2. The same with `podman-compose up -d --build` (rootless, `podman run` and
   `podman exec`).
3. Upgrade of an existing install, on rootful and rootless: start the old compose
   file with a data folder in use, note its owner, then update and run
   `docker compose up -d --build`. The owner is unchanged, the old token works
   and the projects are still listed.
4. Copy the change to TFactory and PFactory (data path, `APP_BACKEND_PATH` and
   `CMD` differ).

## Tests

- `pytest tests/test_compose_file.py` → 8 passed (8 failed before the fix).
- `docker compose config --quiet` → no output, with and without `.env`.

## Rollback

Revert the commit. No data step is needed: a folder owned by uid 65532 stays
right for the old file. `.env` values stop reaching the app again, so a token set
by `APP_API_TOKEN` falls back to `.token`. Credentials saved while
`KMS_FERNET_KEY` came from `.env` cannot be read until that key is set another
way, or they are entered again.

## Deviations

None yet.

## Evidence

- 1 red: `pytest tests/test_compose_file.py` on dev → 8 failed
- 1: `pytest` on the new file and every root test that names compose, .env.example, .dockerignore or .gitignore → 1650 passed, 1 failed (test_network_check_accepts_chart_and_rejects_broad_policies, a `helm template` call that also fails on dev here)
- 1: `docker compose config --quiet` → exit 0
- 2: ContainerAPP.md
- O1: `pytest tests/test_compose_file.py` → 8 passed
- O2: `pytest tests/test_compose_file.py` → 8 passed
- O3: `pytest tests/test_compose_file.py` → 8 passed

## Review triage

- agy-plan r1: 7 findings
- agy-plan r1 F1 [blocker] data-init could run before app built aifactory:local => fixed (docker-compose.yml: data-init removed; app stops with the one chown command; spec/2026-12-25-2506-compose-env-data.md)
- agy-plan r1 F2 emptiness check: dotfiles, owner-before-read, O3 cases unspecified => fixed (docker-compose.yml: the check and data-init are gone; no owner is changed by the stack; tests/test_compose_file.py checks this)
- agy-plan r1 F3 host test cannot chown; no post-merge proof a .env value reaches the app => fixed (tests/test_compose_file.py needs no chown or stat; plan/2026-12-25-2506-compose-env-data.md Post-merge 1 reads APP_MAX_TERMINALS in the container)
- agy-plan r1 F4 ContainerAPP.md false statements on base image, user, venv, data folder, down -v, .token => fixed (ContainerAPP.md)
- agy-plan r1 F5 HOME, PATH, APP_DEFAULT_SHELL from .env can break the container => fixed (docker-compose.yml pins HOME; ContainerAPP.md and .env.example warn on PATH and zsh)
- agy-plan r1 F6 wait loop as PID 1 ignores SIGTERM => fixed (docker-compose.yml: no loop; the script exits 1 or execs the server)
- agy-plan r1 F7 step 2 check names only config.py => fixed (plan/2026-12-25-2506-compose-env-data.md step 2 lists all files)
- agy-diff r1: 0 findings
