---
status: approved
issue: 2506
author: olafkfreund
---

# Intent: docker compose passes .env to the app and says how to start on a fresh Linux host

## Problem

`docker-compose.yml` has no `env_file`. Compose uses `.env` only to fill `${...}`
in the file, and `.dockerignore` keeps `.env` out of the image. So the API token,
CORS origins and other settings from `.env.example` never reach the app.

The file also bind-mounts `./data` and runs the app as uid 65532. Rootful Docker
on Linux creates a missing `./data` owned by root. The server cannot write its
token file, exits, and `restart: unless-stopped` loops.

Both are still true at `d0d1580c` (dev).

## Proposed outcome

- **O1.** A value set in `.env` reaches the app; with no `.env`, compose still works.
- **O2.** On a fresh Linux host a data folder the app cannot write stops the app
  with the one command that fixes it, not a traceback.
- **O3.** A data folder that already works keeps working; no data is moved, deleted or re-owned.
- **O4.** A real first start works with Docker and with Podman, after that one
  command where the folder needs it.

## Affected users and systems

People who run AIFactory with `docker compose` or `podman-compose`. Not the Helm
chart or the published image. TFactory and PFactory have the same compose file
and get the same change afterwards, so this issue stays open (Refs #2506).

## Constraints

- `docker-compose.yml` of AIFactory only; written so it can be copied.
- Works with rootful and rootless Docker and Podman.
- No secret value is printed.

## Open questions

None. Decided by the manager on the owner's pre-approval of 2026-12-23: AIFactory
only here; keep the existing `./data` folder and lose nothing.
