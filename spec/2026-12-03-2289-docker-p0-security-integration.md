---
status: approved
approved_digest: d748737332ec04c2
intent_digest: 9748d8c4f31e61f2
issue: 2289
intent: intent/2026-12-03-2289-docker-p0-security-integration.md
---

# Spec: Clear the AIFactory Docker P0 security gate

## Design

- Use one integration branch from `dev`. Bring over the OpenSSL package floors in `docker/base.Dockerfile` and the four application `FROM` pins from [#2288 at 0c2b76f6](https://github.com/olafkfreund/AIFactory/pull/2288/commits/0c2b76f6244070a501efe31d1a55e729561f0151). Reuse the verified candidate digests.
- Carry the React Router update from [#2280 at 72bf93b6](https://github.com/olafkfreund/AIFactory/pull/2280/commits/72bf93b6bdeb499fe4d5fac53cd8179b76867c26) as a matching set. It raises the frontend manifest to `^8.5.1`, updates the root lockfile, and keeps the dependency inventory in sync.
- Pin `tar` 8.0.2 in npm 11.19.1 in the application runtime. Reuse the compatibility helper and SHA-512 tarball integrity pin from [TFactory #1739](https://github.com/olafkfreund/TFactory/pull/1739), merged at `fc80b7c9ffa3e8e03daa7aec1b0cbe3ddf7d967b`. The helper must check the expected npm and tar identities and the hashes of the npm caller files before applying the compatibility changes.
- Adapt the TFactory layer layout to AIFactory's existing global npm install. Bind-mount the original npm tree from the pinned Node stage, install npm 11.19.1, keep the existing `brace-expansion` and `undici` overrides, then apply the compatibility changes and replace `tar` before that layer is committed. Verify the replacement tarball before extraction, use a disposable npm cache for the operation, and remove temporary archives and cache material from the committed layer. Check all three overridden versions and run `npm --version` after the changes. The build-runtime image already copies the patched npm tree from runtime.
- Reuse the archive regression checks from TFactory #1739 in AIFactory's existing Docker P0 suite. Keep the assertions that cover changed npm callers and rejection behavior. Exercise these using ordinary local fixtures with networking disabled. The existing Trivy gates and thresholds apply to the combined head.

## Alternatives rejected

- Land the three fixes independently. The OpenSSL and frontend PRs each still fail the required P0 gate.
- Change only the application lockfile to update `tar`. The failing package is inside the npm distribution shipped in the runtime.
- Drop `tar` 8 into npm without the caller changes. npm 11.19.1 uses tar 7 stream interfaces in its archive consumers.
- Add temporary scan exceptions. Patched dependencies and a tested compatibility path are available.

## Risks

A change to npm's archive interfaces could break installs, packing, diffs, staged tarball downloads, or native header installation. Reuse the hash-guarded compatibility helper and exercise those paths, including errors where a checksum is wrong or a file is missing. A stale image pin or a changed advisory database could still block CI, so inspect the complete scans and record the exact head and image identities.

## Verification

- Check that the four OpenSSL pins and base recipe match #2288 and all pinned digests resolve. Confirm frontend dependency files match the #2280 change and run the existing frontend checks.
- Build the actual linux/amd64 runtime and run the offline npm regression checks as the shipped runtime user. Verify pack, install and clean install, diff, staged archive reading, and local and streamed native header installation. Assert that invalid archives, bad integrity and header checksums, and missing or unreadable packed files fail.
- Run Trivy 0.73.0 with the current fixable high and critical filters on the application runtime, the gateway, and the frontend lockfile. Confirm the scans examined packages, the original OpenSSL, tar and React Router findings are absent, and no other fixable high or critical findings remain.
- Verify the digest check, gateway startup and scan, runtime smoke, Docker P0 and the other required checks on the exact integration PR head. Publication and merge retain their separate approval gates.
