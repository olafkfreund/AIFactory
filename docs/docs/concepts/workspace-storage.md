---
title: Workspace storage
sidebar_position: 11
---

# Workspace storage

Project workspaces live on local disk: `~/.aifactory/workspaces/<repo>/` on a laptop,
or the workspaces volume (PVC) on Kubernetes. That is the only copy AIFactory keeps.
Back up the volume with your cluster's own tools.

## The S3 snapshot upload was removed

Earlier releases could upload a copy of a project workspace to a bucket
(`APP_WORKSPACE_S3_URI_BASE`, chart key `workspaces.storage`). It ran almost
only for builds with a missing or invalid plan, and nothing restored a copy, so
it was removed (issue #2540).

- The old settings are ignored. You can delete them at your next upgrade.
- AIFactory deletes nothing from your bucket. Snapshots already there hold the
  whole project folder, including `.env` files and `.git`. Delete them, or keep
  read access restricted.
- With a static credentials Secret, the chart also set `AWS_ACCESS_KEY_ID` and
  `AWS_SECRET_ACCESS_KEY` in the app container. It no longer does. If something
  else there needs them, set them with `extraEnv`.
