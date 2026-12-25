---
status: draft
issue: 2506
spec: spec/2026-12-25-2506-compose-env-data.md
tiers:
  1: "heavy — deployment file, secrets now reach the container, a root init container"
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
- Keep the `./data` bind mount. A one-shot `data-init` service (`pull_policy: never`, root, only
  `CHOWN`, no network) mounts it at `/data` (`/home/nonroot` is 0700, so root
  without `DAC_OVERRIDE` cannot enter it). It chowns the folder itself, not
  recursively, only when its owner is uid 0 and it is empty.
- `data/` stays out of the image build context and out of git.
- No `depends_on`: under `podman-compose` it becomes `--requires`, and Podman
  then does not apply the restart policy. `app.command` waits for a writable
  folder instead, then execs the Dockerfile `CMD`.
- AIFactory only; TFactory and PFactory follow. The PR says `Refs #2506`.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 `.env` reaches the app, and is optional | `tests/test_compose_file.py`; `docker compose config --quiet` with and without `.env` | pre-merge |
| O2 no crash on a root-owned data folder | `tests/test_compose_file.py` runs both shell scripts | pre-merge |
| O3 a working data folder is left alone | `tests/test_compose_file.py`, owners 1000 and 65532, and root with files | pre-merge |
| O4 a real first start works with Docker and Podman | start on a fresh clone, then read `/api/health` | post-merge |

## Steps

1. `docker-compose.yml`, `tests/test_compose_file.py` (new): add the test first
   and see it fail. Then add the `data-init` service before `app`; on `app` add
   `env_file`, the four `environment` entries and the waiting `command`; update
   the header comments (compose 2.24.0, podman-compose 1.2.0). Keep `user`, `cap_drop` and `restart`
   of `app`. Write `$$` for a literal `$`. Add `data/` to `.dockerignore` and
   `/data/` to `.gitignore`. → verify by
   `pytest tests/test_compose_file.py` and `docker compose config --quiet`.
   Deps: none
   Traps: `data-init` must not mount under `/home/nonroot`; no `depends_on`; the exec line must equal the Dockerfile's last `CMD`;
   `docker compose config` with a real `.env` prints its values, so use
   `--quiet`; run no container.
   Skills: none
2. `.env.example`, `ContainerAPP.md`, `CHANGELOG.md` (`[Unreleased]`, `Fixed`):
   say that every `.env` value is passed in and `$` needs single quotes; that
   `apps/*/.env` are not read by compose; that `APP_CORS_ORIGINS` replaces the
   localhost defaults; add a "Data folder" section with the manual `chown`
   command (also for `PermissionError`); name the fixed variables; say to set
   `user` and `userns_mode` overrides on `data-init` too; say to check `.env`
   before upgrading (`APP_API_TOKEN`, `APP_DISABLE_AUTH`, wildcard
   `APP_CORS_ORIGINS`, incomplete KMS setting, `DATABASE_URL`); drop the fixed
   variables from the "Key vars" table; say to start the whole project and to
   replace `$PWD/data` when `AIFACTORY_DATA_DIR` is set. → verify by reading against
   `apps/web-server/server/config.py`.
   Deps: 1
   Traps: never put a secret value in the files.
   Skills: none

## Post-merge

1. On a fresh clone on Linux with no `data/` and no `.env`, run
   `docker compose up -d --build`; `curl -fsS http://localhost:3101/api/health`
   succeeds and `docker compose logs app` has no `PermissionError`.
2. The same with `podman-compose up -d --build` (rootless). Then
   kill the server process and check that the app restarts, and that
   `podman inspect -f '{{.HostConfig.RestartPolicy.Name}}' aifactory` says
   `unless-stopped`.
3. Upgrade of an existing install, on rootful and rootless: start the old compose
   file with a data folder in use, note its owner, then update and run
   `docker compose up -d --build`. The owner is unchanged, the old token works
   and the projects are still listed.
4. Copy the change to TFactory and PFactory (data path, `APP_BACKEND_PATH` and
   `CMD` differ; check the mode of their image home folder).

## Tests

- `pytest tests/test_compose_file.py` → 11 passed (11 failed before the fix).
- `docker compose config --quiet` → no output, with and without `.env`.

## Rollback

Revert the commit. No data step is needed: leave the folder owned by uid 65532
(the old file also runs as 65532). `.env` values stop reaching the app again, so
a token set by `APP_API_TOKEN` falls back to `.token`. Credentials saved while
`KMS_FERNET_KEY` came from `.env` cannot be read until that key is set another
way, or they are entered again.

## Deviations

None yet.

## Evidence

## Review triage
