---
status: draft
issue: 2506
intent: intent/2026-12-25-2506-compose-env-data.md
---

# Spec: compose .env and data folder ownership

## Design

In `docker-compose.yml`, plus one line each in `.dockerignore` and `.gitignore`.

1. `app.env_file: [{path: .env, required: false}]`. Needs Docker Compose 2.24.0.
   `podman-compose` needs 1.2.0: 1.1.0 and older fail on this form, 1.2.0 reads
   `required: false` (both read in their source).
2. `app.environment` also fixes `APP_HOST=0.0.0.0`, `APP_PORT=3101`,
   `APP_PROJECTS_DATA_DIR=/home/nonroot/.aifactory` and
   `APP_BACKEND_PATH=/home/projects/MagesticAI/apps/backend`, next to
   `APP_DEBUG=false`. `environment` wins over `env_file` and over the image. These
   must match the port mapping, the volume and the image layout; a host path from
   `.env` would break the app or write data outside the volume.
3. A one-shot `data-init` service, from the same image (`aifactory:local`, `pull_policy: never`): root,
   all capabilities dropped except `CHOWN`, no network. It mounts the data folder
   at `/data`, not under `/home/nonroot`: the image has that home as 0700, uid
   65532, and root without `DAC_OVERRIDE` cannot enter it. It runs
   `chown 65532:65532` on the folder itself, only when root owns it and it is
   empty. Not recursive. A folder with files or another owner is left alone.
4. `app.command` waits until the folder is writable, printing one line every two
   seconds, then `exec`s the image's own command. No `depends_on`.

Why no `depends_on`: `podman-compose` turns it into `podman run --requires`.
Podman 6.2.1 `handleRestartPolicy` (libpod/container_internal.go) refuses to
restart a container whose dependency is not running, so a finished init
container would disable `restart: unless-stopped`.

Under rootless Docker or Podman, "root" in the container is the host user. So
the check also covers an empty `./data` that the host user made. The emptiness
test keeps it away from live data, for example with a `user` or `userns_mode`
override on `app` only.

5. `.dockerignore` gets `data/` and `.gitignore` gets `/data/`. The folder holds
   the token and database, and `COPY .` would take it into the next build.

`.env.example` is checked against the server. One comment is wrong once the value
takes effect: `APP_CORS_ORIGINS` replaces the localhost defaults
(`server/config.py` `_parse_cors_origins`), it does not add to them. The other
entries are read as described.

## Alternatives rejected

- Named volume as the default: an existing user's `./data` would silently be
  replaced by an empty volume.
- Documented `mkdir` and `chown` only: the command differs per engine and a
  reader who skips it still gets the crash loop.
- `depends_on: service_completed_successfully`: see above.
- App starts as root and drops to 65532: `docker exec` would then run as root
  without the capability to read the 0600 token file.
- `user:` from a new host-uid setting: a new setting, and the image home is owned by 65532.

## Risks

- Values in `.env` that were ignored now apply. `APP_API_TOKEN` replaces the
  generated token. `APP_DISABLE_AUTH=true` makes the server refuse to start
  unless `APP_ALLOW_INSECURE_AUTH` is set (#324). Both are in the changelog and
  `ContainerAPP.md`. So are a wildcard `APP_CORS_ORIGINS` or an incomplete KMS
  setting (the server stops) and `DATABASE_URL` (another database).
- Compose expands `$` in unquoted `.env` values. Noted in `.env.example`.
- Docker Compose older than 2.24.0 and `podman-compose` older than 1.2.0 fail
  on the file. Documented.
- `app.command` repeats the Dockerfile `CMD`; a test keeps them equal.
- A root-owned folder that is not empty (files from an earlier run as root, or
  `lost+found` on a disk mounted there) is not changed. The app waits, and
  `ContainerAPP.md` gives the recursive `chown`.
- A `user` or `userns_mode` override on `app` must be set on `data-init` too, or
  an empty folder is given to the wrong uid. Documented.
- Under `podman-compose`, `data-init` runs again only if the whole stack is
  started again; it is harmless to repeat.
- SELinux hosts without a volume label are not changed by this work.

## Verification

- O1: `tests/test_compose_file.py`; `docker compose config` with and without `.env`.
- O2: the same test runs both shell scripts on the host.
- O3: the test runs `data-init` with owners 1000 and 65532, and with a root-owned
  folder that has a file, and sees no `chown`.
- O4: after the merge, a real start with Docker and with Podman.
