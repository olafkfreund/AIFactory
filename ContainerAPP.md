# AIFactory Docker Container - Test & Deploy Steps

## Build & Run

```bash
cd <your-clone-dir>          # the directory you cloned AIFactory into

# Build and start (clean)
sudo docker compose down -v && sudo docker compose build && sudo docker compose up -d

# Start (no rebuild)
sudo docker compose up -d
```

## Access

- **URL:** `http://localhost:${HOST_PORT:-3101}`
- **Token:** `APP_API_TOKEN` from `.env` if set. Otherwise it is generated on the
  first run; retrieve it with:

```bash
sudo docker exec aifactory cat /home/nonroot/.aifactory/.token
```

## Data folder

`./data` (or `AIFACTORY_DATA_DIR`) holds the token and database, and uid 65532
must be able to write it. On Linux a missing folder is created owned by root (or
by your user with rootless Docker or Podman). The app then stops with
`AIFactory cannot start: ...` and `unless-stopped` retries it. Run this once
next to `docker-compose.yml`
(use `podman run` with Podman; add `sudo` if you started the stack with `sudo`;
replace `./data` with your `AIFACTORY_DATA_DIR` if you set it, the log message
already has it filled in). Do the same if the logs show
`PermissionError` under the data folder. It changes the owner and deletes nothing:

```bash
docker run --rm --user 0 -v "./data:/d" --entrypoint chown aifactory:local -R 65532:65532 /d
```

With rootless Docker or Podman the folder then belongs to a subordinate uid on
the host, so read the token with `docker exec` (or `podman exec`) as above.

If an override sets `user` or `userns_mode` on `app`, the folder must be
writable by that user instead.

`.gitignore` and `.dockerignore` skip `./data`. If `AIFACTORY_DATA_DIR` points
elsewhere inside the checkout, add that folder to both.

## Useful Commands

```bash
# Check container status
sudo docker compose ps

# View logs (last 30 lines)
sudo docker logs aifactory --tail 30

# Follow logs in real time
sudo docker logs aifactory -f

# Shell into container (as nonroot, uid 65532)
sudo docker exec -it aifactory bash

# Shell as root
sudo docker exec -it -u root aifactory bash

# Check Claude Code CLI inside container
sudo docker exec aifactory bash -l -c "claude --version"
```

## Stop & Clean Up

```bash
# Stop container (keeps volumes)
sudo docker compose down

# Also remove named volumes. ./data is a bind mount and stays.
sudo docker compose down -v

# Remove image too
sudo docker compose down -v --rmi all
```

## Environment Variables

Set them in `.env` next to `docker-compose.yml` (copy `.env.example`), then run
`docker compose up -d` again. Needs Docker Compose 2.24.0 or newer, or
`podman-compose` 1.2.0 or newer.
`APP_HOST`, `APP_PORT`, `APP_DEBUG`, `APP_PROJECTS_DATA_DIR` and
`APP_BACKEND_PATH` are fixed in `docker-compose.yml` and ignored in `.env`; use
`HOST_PORT` to change the port. `HOME` is fixed too. Do not set `PATH` (it
replaces the image's and breaks the agent CLIs), and keep `APP_DEFAULT_SHELL` to
a shell in the image (`/bin/zsh` is not).

Check an existing `.env` before upgrading, because its values now apply.
`APP_API_TOKEN` replaces the generated token. `APP_DISABLE_AUTH=true` makes the
server refuse to start unless `APP_ALLOW_INSECURE_AUTH=true` is also set. A
wildcard `APP_CORS_ORIGINS` or an incomplete KMS setting also stops the server,
and `DATABASE_URL` switches to that database.
Key vars:

| Variable | Default | Description |
|----------|---------|-------------|
| `APP_API_TOKEN` | (auto-generated) | Auth token for login |
| `APP_DEFAULT_SHELL` | `/bin/bash` | Default terminal shell |
| `APP_MAX_TERMINALS` | `20` | Max concurrent terminals |

## Architecture

- **Base image:** Chainguard Python (Wolfi)
- **Runtime user:** `nonroot` (uid 65532)
- **Python venv:** `/home/projects/MagesticAI/.venv`
- **Node.js:** Copied from build stage (for frontend build + npm available at runtime)
- **Frontend:** Pre-built static files served from `apps/web-server/static/`
- **Data directory:** `/home/nonroot/.aifactory` (bind mount of `./data` or `AIFACTORY_DATA_DIR`)

## Onboarding Flow

1. Login with token
2. Onboarding wizard launches automatically
3. Install Claude Code CLI (installs Node.js via fnm if needed, then `npm install -g @anthropic-ai/claude-code`)
4. Configure OAuth: runs `claude setup-token` in embedded terminal, auto-detects token from output
5. Add a project (default browse path: `/home`)
