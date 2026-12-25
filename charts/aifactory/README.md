# AIFactory Helm chart

Production Helm chart for self-hosted enterprise deployments of
AIFactory (Epic #26). PSS-restricted by default; NetworkPolicy-
enforced egress; integrates with the four major external-secret
backends (Vault, AWS Secrets Manager, Azure Key Vault, GCP Secrets
Manager).

## Quick start (POC mode — bundled Postgres)

```bash
helm dep update
helm install aifactory ./charts/aifactory \
  --set postgres.bundled=true \
  --set image.repository=ghcr.io/olafkfreund/aifactory \
  --set image.tag=1.0.0
```

## Production install (external Postgres + ExternalSecrets + OIDC)

See [guides/deployment/helm-install.md](../../guides/deployment/helm-install.md)
for the full operator runbook — per-cloud setup, secret seeding,
migration job mode, customCABundle for TLS-intercepting proxies.

## Values surface

`values.yaml` is the primary config surface. Schema-validated via
`values.schema.json` (so `helm lint --strict` catches typos).

| Section | Purpose |
| --- | --- |
| `image` | Container image reference (override repo for mirror registries). |
| `replicaCount` | Pinned to 1 for v1.0 (WebSocket fan-out limitation). |
| `resources` | CPU/memory requests + limits. |
| `podSecurityContext` / `containerSecurityContext` | PSS-restricted defaults. |
| `service` / `ingress` | Network exposure. |
| `serviceAccount` / `rbac` | Pod identity, and the namespace-scoped Role the RFC-0016 build lane needs (`rbac.jobSandbox.enabled`, on by default — see below). |
| `networkPolicy` | Default-deny + 443 egress allowlist. |
| `migrations` | With `autoApply=false`, a pre-install/pre-upgrade hook Job runs `alembic upgrade head` before pods roll (no init container). `jobActiveDeadlineSeconds` bounds the Job; `jobResources` overrides the web resources. The database Secret, custom CA Secret (`global.customCABundle.secretName`) and image pull Secrets must exist before the first install: chart-managed Secrets are unavailable at pre-install, so pre-create them or install once with `autoApply=true`. |
| `persistence.data` | Optional PVC for the app data directory (off; see below). |
| `postgres` | External (default) or bundled CNPG sub-chart. |
| `externalSecrets` | One of: vault / aws-sm / azure-kv / gcp-sm. |
| `oidc` | OIDC SSO settings (Epic #26 P3). |
| `kms` | At-rest encryption backend (Epic #26 P2 — see below). |
| `global.customCABundle` | TLS-intercepting proxy support. |

## At-rest encryption (`kms`)

**User story.** As an operator moving off the local Fernet key, I want
`kms.backend=aws_kms` to either work or tell me what is missing — never to give
me a running pod that quietly writes credentials in plaintext (#1290).

`kms.backend` is one of five values. Each needs something before the pod can
encrypt; selecting one without it fails `helm template` with the name of the
value you left out.

| `kms.backend` | You must also set | Where it lands |
| --- | --- | --- |
| `fernet` (default) | `kms.fernetKeyRef` (name/key of a Secret) | Secret ref |
| `aws_kms` | `kms.awsKmsKeyId` (ARN, id, or alias) | ConfigMap |
| `vault_transit` | `kms.vaultAddr` + `kms.vaultTokenRef.name` (Secret holding a token with transit encrypt/decrypt caps); `kms.vaultTransitKey` defaults to `aifactory-root` | URL in ConfigMap, token via Secret ref |
| `azure_kv` | `kms.azureKeyvaultUrl` + `kms.azureKeyvaultKey` (credentials come from the pod's managed identity via `DefaultAzureCredential`) | ConfigMap |
| `gcp_kms` | `kms.gcpKmsKeyName` (`projects/…/cryptoKeys/…`); credentials come from Workload Identity | ConfigMap |

Key **identifiers** are not secrets and ride the ConfigMap. The only two real
credentials — the Fernet key and the Vault token — come from Secret refs. Never
put either in a values file: it ends up in `helm get values` and in whatever git
repo holds the release.

**Unset behaviour.** Leave `kms` alone and you get `fernet` with the
`aifactory-kms` Secret, which is what the default install provisions.

**If the key does not actually arrive** (empty Secret, a values file setting it
to `""`, an unreachable KMS) the chart cannot see it — so the app refuses to
start when a *non-default* backend was selected and cannot be constructed. The
unconfigured default keeps its documented behaviour: it degrades to plaintext
with a one-time warning, because there nothing was ever provisioned to begin
with.

## App data persistence (`persistence.data`)

The portal writes to `/home/nonroot/.aifactory`. By default that is an
`emptyDir`, so an upgrade, a rollout or an eviction deletes it:

- `settings.json`, `claude-profiles.json`, `api-profiles.json`,
  `mcp-credentials.json`, `mcp-servers.json` and `.mcp-key`;
- `.jwt_secret` and `.token`: every session is logged out and the API token
  changes (the chart has no value for `APP_JWT_SECRET` or `APP_API_TOKEN`);
- with `workspaces.enabled=false` (the default), `workspaces/` (cloned
  repositories, task specs and worktrees) and `git-baselines/`.

The database (the project registry is there), Secrets the chart references and
the `workspaces.enabled` volume are kept either way. That volume does **not**
hold the settings, profiles or secrets above. With `workspaces.enabled=false`,
size the claim for the repositories.

To keep the folder on a PVC (`<release fullname>-data`), you need a values
file that holds every value the release has now. `helm upgrade -f` drops
earlier `--set` values, such as the quick start's `postgres.bundled=true`,
and the upgrade would then remove the database. Start from what the release
has (the file can hold secrets; if it says only `null`, empty it):

```bash
(umask 077; helm get values <release> -o yaml > release-values.yaml)
```

Then add this to the file. Put it in the file, not in `--set`: a later `helm upgrade -f
release-values.yaml` that does not carry it turns persistence off and **deletes the
claim and its data**.

```yaml
persistence:
  data:
    enabled: true
    # size: 10Gi, storageClass: "", or existingClaim: <your claim>
```

Enabling it replaces the pod, so copy the current contents out first and back
in afterwards. Let builds finish first, and do not use the portal or start
builds from the copy until the final restart has finished: changes made then are
lost. The
new pod starts on the empty volume, so it has no saved settings or clones and
makes a new token and JWT secret. The copy back overwrites those files, but the
running pod keeps the new ones in memory until the restart. The
archive holds secrets: keep it private, and delete it once you have checked
the data in the portal. Add `-n <namespace>` to the commands if the release is
not in your current namespace.

`<name>` is the Deployment (the release fullname, see `kubectl get deploy`).
Run both blocks in one shell. They pick the server pod by label: with bundled
Postgres, `kubectl exec deploy/<name>` can pick the database pod.

The commands expect one server pod; delete finished (`Evicted`) ones first. If
several are running, each has its own copy of the folder: set `old=pod/<pod>`
by hand to the one to keep, and set `replicaCount: 1` and
`autoscaling.enabled: false` in the values file until the data is back.

```bash
umask 077
set -C  # never overwrite an archive you already have
server=app.kubernetes.io/instance=<release>,app.kubernetes.io/component=server
old=$(kubectl get pod -l "$server" -o name)
kubectl exec "$old" -- sh -c 'cd /home/nonroot/.aifactory && find . -mindepth 1 -maxdepth 1 -exec tar -cf - {} +' > aifactory-data.tar
tar -tf aifactory-data.tar > /dev/null
```

Stop if any command printed an error: the upgrade destroys the only other
copy. Only when all succeeded:

```bash
test -n "$old" &&
  helm upgrade <release> charts/aifactory -f release-values.yaml &&
  kubectl rollout status deploy/<name> &&
  kubectl wait --for=delete "$old" --timeout=120s &&
  new=$(kubectl get pod -l "$server" -o name) &&
  kubectl exec -i "$new" -- sh -c 'umask 0 && tar -C /home/nonroot/.aifactory -xf -' < aifactory-data.tar &&
  kubectl rollout restart deploy/<name> &&
  kubectl rollout status deploy/<name>
```

If the second block stops anywhere, do **not** run the first block again: the
archive may be the only copy. Fix the cause, then run the remaining commands in
the same shell, starting with the one that failed.

If the copy back reports an error, keep `aifactory-data.tar`: it is the only
copy. For `Permission denied` under a read-only folder, run
`kubectl exec "$new" -- chmod u+w /home/nonroot/.aifactory/<folder>`,
then the last block's copy back, restart and status check again.

- The claim the chart creates is deleted by `helm uninstall`, by disabling
  persistence (including an upgrade that omits the value), by rolling back to
  a release without it, and by later setting `existingClaim`, even to the same
  name. Back it up first.
- More than one replica (or autoscaling) needs `accessMode: ReadWriteMany`. That
  only lets the volume attach: several replicas writing one data folder is not
  supported or tested.
- `podSecurityContext.fsGroup` (65532) makes the volume writable for the pod;
  the root filesystem stays read-only. Some storage ignores `fsGroup` (NFS, for
  example): there the claim root must already be writable by uid or gid 65532.
  With persistence on the chart also sets
  `fsGroupChangePolicy: OnRootMismatch` (unless you set one), so a restart does
  not make saved `0600` files group-readable; the app then refuses
  `mcp-credentials.json` and `mcp-servers.json`. Where `fsGroup` applies, an
  `existingClaim` whose root is not yet group 65532 and group-writable is
  changed recursively once on first mount: afterwards run `chmod 600` on
  `mcp-credentials.json`, `mcp-servers.json`, `.mcp-key`, `.jwt_secret` and
  `.token`.
- Build and gate Jobs (`kubejob`) mount the claim named by
  `AIFACTORY_SANDBOX_REPO_PVC`, default `aifactory-data`. The chart does not
  set it and has no value for it: the default matches the chart's claim only
  when the release fullname is `aifactory`. Otherwise set the variable on the
  Deployment yourself (`kubectl set env` or a post-renderer). With
  `ReadWriteOnce` these Jobs can only mount the claim on the server's node.
  If you made an `aifactory-data` claim yourself (not one this chart created),
  set it as `existingClaim`.

## RBAC for the build lane (`rbac.jobSandbox`)

**User story.** As someone self-hosting AIFactory, I want `helm install` to give
me a control plane that can actually run a build, rather than one that reaches
the API server and is refused on every call.

AIFactory does not run builds inside its own pod. Under RFC-0016 it creates a
Kubernetes **Job per task** and streams that Job's pod logs back
(`core/kube_sandbox.py`, `services/build_backend.py`,
`services/build_log_stream.py`). That needs a Role bound to the pod's
ServiceAccount, in the release namespace.

| Value | Default | Behaviour |
| --- | --- | --- |
| `rbac.jobSandbox.enabled` | `true` | Renders a namespace-scoped `Role` + `RoleBinding` granting `jobs` (create/get/list/watch/delete), `pods` (get/list/watch) and `pods/log` (get) to the chart's ServiceAccount. Nothing cluster-wide; no `secrets`. |
| `rbac.jobSandbox.enabled` | `false` | No Role is rendered. The control plane cannot create a build Job — use this only for an install that will never build (e.g. a read-only portal), and pair it with `serviceAccount.automountServiceAccountToken: false`. |
| `rbac.create` | `false` | **Inert.** No template references it. It predates the build lane and is kept only so an existing values file does not break. Setting it to `true` renders nothing — `rbac.jobSandbox.enabled` is the switch you want. |

This defaults ON, unlike TFactory's equivalent, because AIFactory has no
non-Kubernetes build lane to fall back to: an install with it off cannot run a
build at all.

## Requirements

- Kubernetes 1.27+
- Helm 3.16+
- (optional) `cloudnative-pg` chart repo (when `postgres.bundled=true`)
- (optional) External Secrets Operator installed cluster-wide
  (when `externalSecrets.enabled=true`)

## License

Dual-licensed: MIT OR GPL-3.0 — see [LICENSE](../../LICENSE).
