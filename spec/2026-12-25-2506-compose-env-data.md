---
status: approved
issue: 2506
intent: intent/2026-12-25-2506-compose-env-data.md
---

# Spec: compose .env and data folder ownership

## Design

In `docker-compose.yml`, plus one line each in `.dockerignore` and `.gitignore`.
No new service.

1. `app.env_file: [{path: .env, required: false}]`. Needs Docker Compose 2.24.0.
   `podman-compose` needs 1.2.0: 1.1.0 and older fail on this form, 1.2.0 reads
   `required: false` (both read in their source).
2. `app.environment` also fixes `HOME=/home/nonroot`, `APP_HOST=0.0.0.0`,
   `APP_PORT=3101`, `APP_PROJECTS_DATA_DIR=/home/nonroot/.aifactory` and
   `APP_BACKEND_PATH=/home/projects/MagesticAI/apps/backend`, next to
   `APP_DEBUG=false`. `environment` wins over `env_file` and over the image.
   These must match the port mapping, the volume and the image layout. `HOME`
   holds `.token`, `.jwt_secret` and the default SQLite database
   (`server/paths.py`), so a `HOME` from `.env` would write them outside the
   volume. `PATH` and `APP_DEFAULT_SHELL` are not fixed (a copy of the image's
   `PATH` would go stale); `.env.example` and `ContainerAPP.md` warn about them.
3. `app.command` is a small `sh` script. If the data folder is not writable it
   prints why and the one `docker run ... chown -R 65532:65532` command, and
   exits 1. Compose fills `${AIFACTORY_DATA_DIR:-./data}` into that command, so
   it mounts the same folder as the app. The text is in a quoted heredoc, so a
   path with a quote does not break the script. It says to add `sudo` if the
   stack was started with `sudo`, else the image or socket is not found.
   Otherwise it `exec`s the image's own command. `unless-stopped`
   retries, so the app starts by itself once the command has run. Nothing
   changes an owner without the user running that command.
4. `.dockerignore` gets `data/` and `.gitignore` gets `/data/`. The folder holds
   the token and database, and `COPY .` would take it into the next build.

`.env.example` is checked against the server. One comment is wrong once the value
takes effect: `APP_CORS_ORIGINS` replaces the localhost defaults
(`server/config.py` `_parse_cors_origins`), it does not add to them.
`ContainerAPP.md` also gets its false statements fixed (base image, user, venv,
data folder, `down -v`, when `.token` is generated).

## Alternatives rejected

- A one-shot root `data-init` service that takes an empty root-owned folder
  (the first draft). Its `aifactory:local` image is built by `app`, and that it
  exists first in every order (fresh clone, `up -d`, `up --build`, Compose and
  `podman-compose`) cannot be shown without running containers. It also needed
  its own emptiness, capability and `user` override rules.
- Named volume as the default: an existing user's `./data` would silently be
  replaced by an empty volume.
- `mkdir` and `chown` in the guide only: a reader who skips it gets a traceback loop.
- `depends_on`: `podman-compose` turns it into `--requires`, and Podman then does
  not apply the restart policy.
- App starts as root and drops to 65532: `docker exec` would then run as root
  without the capability to read the 0600 token file.
- `user:` from a new host-uid setting: a new setting, and the image home is owned by 65532.

## Risks

- A first start on Linux needs one manual command. The log gives it.
- Values in `.env` that were ignored now apply. `APP_API_TOKEN` replaces the
  generated token. `APP_DISABLE_AUTH=true` makes the server refuse to start
  unless `APP_ALLOW_INSECURE_AUTH` is set (#324). So do a wildcard
  `APP_CORS_ORIGINS` or an incomplete KMS setting; `DATABASE_URL` selects another
  database. All are in the changelog and `ContainerAPP.md`.
- Compose expands `$` in unquoted `.env` values. Noted in `.env.example`.
- Docker Compose older than 2.24.0 and `podman-compose` older than 1.2.0 fail
  on the file. Documented.
- `app.command` repeats the Dockerfile `CMD`; a test keeps them equal.
- The printed command may hold a relative path (`./data`): Docker CLI 23+ and
  Podman accept it. A `~/...` value of `AIFACTORY_DATA_DIR` is printed as is;
  the user writes the full path instead.
- The check looks at the folder only. Root-owned files inside a writable folder
  still give a `PermissionError`; the guide gives the same command.
- SELinux hosts without a volume label are not changed by this work.

## Verification

- O1: `tests/test_compose_file.py`; `docker compose config --quiet` with and
  without `.env`; after the merge, a `.env` value read in the running container.
- O2: the test runs the script on a writable and an unwritable folder, checks
  that the printed command is the one in `ContainerAPP.md`, and that it mounts
  the same folder as the app.
- O3: a test sees no other service, and no `chown` in the script outside the
  printed text.
- O4: after the merge, a real start with Docker and with Podman.
