---
title: Durable workspace storage (S3)
sidebar_position: 11
---

# Durable workspace storage

> *Snapshot project workspaces to S3-compatible storage. Opt-in. Partly wired: see the note below.*
>
> **What works today:** an upload starts only when a build's plan is found missing or invalid. The normal phase changes do not reach it, and nothing restores a snapshot. Do not rely on this to survive pod or volume loss. The trigger and the restore are tracked in issue #2540.

AIFactory's workspace storage today is a local-disk PVC: when a project is cloned, it lands at `~/.aifactory/workspaces/<repo>/` (laptop) or `/var/lib/aifactory/workspaces/<repo>/` (K8s). That works fine for single-replica and single-node setups — if the pod restarts on the same node, the PVC re-mounts and everything's still there.

The gap shows up in two places:

1. **Multi-replica.** Pod A clones a project; pod B serves the next request for that project. Without shared storage, pod B has no workspace. (A RWX volume helps but isn't always available — EFS, Azure Files, CephFS only.)
2. **Node death.** PVC is gone. All project state, all in-flight task progress, lost.

S3-compatible durable storage is meant to close both: upload each project's workspace dir to a configurable bucket at task phase changes, and restore it on a pod that lacks it. Today neither half is complete (see the note at the top), so the local disk or PVC is the only durable copy you can count on.

Disabled by default — laptop installs and single-replica K8s pilots have zero new infra dep.

## When you need this

The aims of the design. None of them is met yet.

- You're running AIFactory on K8s with `replicas > 1` and want cross-replica workspace access.
- You can't (or won't) provision RWX persistent storage and want a Helm-installable alternative.
- You want PVC-loss resilience (node failure shouldn't lose project state).
- You're going to deploy multi-tenant later — per-tenant S3 prefixes give you isolation at the storage layer without a per-tenant PVC per tenant.

You **don't** need it for:

- Laptop installs (default behavior unchanged).
- Single-replica K8s where PVC durability is sufficient.
- Single-node deployments where node death = whole cluster death anyway.

## Architecture in 3 bullets

- **What gets snapshotted:** the whole project workspace dir (cloned repo + all nested `.aifactory/specs/*/` + `.aifactory/worktrees/tasks/*/`). One snapshot per project — covers every task that lives under it.
- **When it fires:** meant for the `coding`, `review_pending`, `completed` and `failed` phase changes. Today the server sends other status names for normal phase changes, so only a missing or invalid plan (`failed`) starts an upload.
- **How it uploads:** on a background thread, one upload at a time in each server process, so the web server keeps answering. The status change that starts an upload does not wait for it. A stuck upload holds back later ones until a restart, and nothing logs that they wait. In the shipped container image, a server stop waits for running and queued uploads until the pod's grace period ends; elsewhere the stop may cut them. A cut upload has no manifest and counts as no snapshot. Two replicas can still upload one project at the same time.
- **When it restores:** not automatically. `WorkspaceStore.download_project` exists, but nothing calls it yet.

For the full design rationale (why snapshot instead of CSI mount, why per-project instead of per-task, etc.), see `docs/plans/2026-05-28-s3-workspaces-design.md`.

## Enable

### 1. Provision the bucket

```bash
# AWS
aws s3 mb s3://my-aifactory-prod
aws iam attach-role-policy --role-name aifactory-irsa-role \
  --policy-arn arn:aws:iam::aws:policy/AmazonS3FullAccess
# (or a tighter prefix-bounded policy — see "IAM scoping" below)

# MinIO
mc mb local/aifactory-prod
mc admin user add local aifactory <secret>
mc admin policy attach local readwrite --user aifactory

# GCS
gsutil mb gs://my-aifactory-prod

# Azure Blob
az storage container create --name aifactory --account-name myaccount
```

### 2. Set credentials (production path: IRSA / workload identity)

For EKS + IRSA:

```bash
eksctl create iamserviceaccount \
  --cluster=my-cluster \
  --namespace=aifactory \
  --name=aifactory \
  --attach-policy-arn=arn:aws:iam::123:policy/AIFactoryS3Workspaces \
  --override-existing-serviceaccounts \
  --approve
```

For static-creds (less-recommended; works on any cluster):

```bash
kubectl create secret generic aifactory-s3-creds \
  --from-literal=AWS_ACCESS_KEY_ID=AKIA... \
  --from-literal=AWS_SECRET_ACCESS_KEY=... \
  -n aifactory
```

### 3. Flip the chart toggle

Before you turn storage on, check two things.

A snapshot holds every regular file in the project, including `.env` files and `.git`. Restrict who can read the bucket.

The chart's default NetworkPolicy lets the app reach only DNS and public addresses on port 443. Add a `networkPolicy.egress.extraRules` entry first for an in-cluster or private endpoint (MinIO on 9000), or for credentials served by a metadata address (EC2 instance role, [GKE Workload Identity](https://docs.cloud.google.com/kubernetes-engine/docs/how-to/network-policy)). An endpoint it cannot reach holds up later uploads, not the server. For the MinIO example below:

```yaml
networkPolicy:
  egress:
    extraRules:
      - to: [{namespaceSelector: {matchLabels: {kubernetes.io/metadata.name: minio}}}]
        ports: [{protocol: TCP, port: 9000}]
```

```yaml
# values.yaml — IRSA path
workspaces:
  storage:
    enabled: true
    uriBase: "s3://my-aifactory-prod/workspaces"
    aws:
      useInstanceRole: true  # IRSA / instance-role on EKS / EC2

# OR Secret path
workspaces:
  storage:
    enabled: true
    uriBase: "s3://my-aifactory-prod/workspaces"
    aws:
      credentialsSecretName: "aifactory-s3-creds"
```

```yaml
# MinIO
workspaces:
  storage:
    enabled: true
    uriBase: "s3://my-minio-bucket/workspaces"
    aws:
      credentialsSecretName: "minio-creds"
      endpointUrl: "http://minio.minio.svc:9000"
      addressingStyle: "path"  # MinIO needs path-style
```

`helm upgrade` and the next pod rollout will land with `APP_WORKSPACE_S3_URI_BASE` and the AWS-style envs injected. Nothing is uploaded at boot. After an upload, the log shows:

```
workspace_store.upload_project: snapshotted /var/lib/aifactory/workspaces/my-repo (1843 files, 234567890 bytes) to s3://my-aifactory-prod/workspaces/default/<project-id>
```

(The `default` org segment is a placeholder until Epic #36 Tenant Isolation populates real `org_id` on each project.)

## Azure Blob / GCS

These backends work via fsspec's `adlfs` and `gcsfs` packages but aren't first-class in the chart. To use them:

1. Install the extra dep in your image overlay: `pip install adlfs` or `pip install gcsfs`.
2. Set `workspaces.storage.enabled: true` and `uriBase: "az://container/aifactory"` or `uriBase: "gs://my-bucket/workspaces"`.
3. Set the SDK's native env vars via `extraEnv` on the chart (app container only; do not repeat a name the chart already sets):
   - **Azure:** `AZURE_STORAGE_CONNECTION_STRING`. Azure workload identity does not work here: the chart cannot set the pod label it needs.
   - **GCS:** use Workload Identity Federation (annotate the ServiceAccount through `serviceAccount.annotations`). No `extraEnv` entry is needed. The chart cannot mount a JSON key for storage; do not use `mcpCredentials.providers.gcp` for it, because that key is given to the agents' GCP tools.

   Agents run in the app pod and may reach the same identity, so grant it access to the workspace bucket or container only.

   Take secrets from a Kubernetes Secret with `valueFrom`:

   ```yaml
   extraEnv:
     - name: AZURE_STORAGE_CONNECTION_STRING
       valueFrom:
         secretKeyRef:
           name: azure-storage
           key: connection-string
   ```

We don't ship typed chart blocks for either until a real pilot exercises them. PRs welcome.

## IAM scoping (least privilege)

The IRSA role / static-creds user needs only:

```json
{
  "Version": "2012-10-17",
  "Statement": [{
    "Effect": "Allow",
    "Action": ["s3:GetObject", "s3:PutObject", "s3:DeleteObject", "s3:ListBucket"],
    "Resource": [
      "arn:aws:s3:::my-aifactory-prod",
      "arn:aws:s3:::my-aifactory-prod/workspaces/*"
    ]
  }]
}
```

Per-tenant isolation lands properly with Epic #36 — for now everything goes under one `default` org segment.

## Failure modes

### S3 unreachable mid-task

The store is failure-safe by design. A failed upload logs a WARNING and the task continues running. There is no retry until another upload is started for that project.

### Half-written snapshot

The store writes `_manifest.json` LAST. `download_project` treats a snapshot with no manifest as incomplete and downloads nothing. Nothing calls it yet.

### Credential rotation

Update the Secret (or rotate the IRSA role), restart pods. The fsspec client gets re-instantiated on next access.

### S3 cost runaway

Each upload writes the whole workspace. As designed (3-4 uploads per task), a 500 MB workspace would write up to 2 GB per task. Today far fewer uploads happen. S3 PUT pricing is `$0.005 / 1000 requests` so request cost is negligible; storage cost is bounded by S3 lifecycle rules.

### Retention

The store doesn't manage retention. Configure S3 bucket-level lifecycle rules to expire snapshots after N days. Example (AWS):

```bash
aws s3api put-bucket-lifecycle-configuration --bucket my-aifactory-prod \
  --lifecycle-configuration file://lifecycle.json
```

Where `lifecycle.json` has a rule like "delete objects under `workspaces/` older than 30 days".

## What this does NOT do

- **Restore anything on pod death.** Neither agent runs nor workspaces are restored automatically.
- **Bypass audit logging.** Snapshot uploads happen alongside, not instead of, the regular `AuditLog` writes for task state changes.
- **Replace your backup story.** S3 versioning + cross-region replication + lifecycle rules are operator-managed.

## Related

- Epic [#35](https://github.com/olafkfreund/AIFactory/issues/35) — Enterprise hardening
- Issue [#40](https://github.com/olafkfreund/AIFactory/issues/40) — original two-half issue
- [Multi-replica deployment](./multi-replica) — companion spec (Redis pub/sub) you'll want alongside this
- Design doc — `docs/plans/2026-05-28-s3-workspaces-design.md`
- Cross-ref Epic [#36](https://github.com/olafkfreund/AIFactory/issues/36) — Tenant Isolation Mode (per-tenant `org_id` populates the storage prefix when it lands)
