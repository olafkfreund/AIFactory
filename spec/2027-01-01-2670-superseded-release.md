---
status: approved
issue: 2670
intent: intent/2027-01-01-2670-superseded-release.md
---

# Spec: refuse a superseded release before anything is pushed

## Design

1. `check-release-tag.sh`: unless `--commit-only`, compare the version with the
   highest `vX.Y.Z` tag on origin first, for a free tag too. A version that is
   not plain `x.y.z` is refused. Same script as PFactory#1368.
2. `release.yml`: `concurrency.group: release`, `cancel-in-progress: false`.

The workflow already serialises by `release-${{ github.ref }}`, and release
runs come only from pushes to `main`. The one group differs only for an attest
dispatch started from another ref.

## A half-made release, after this change

| Stopped | Rerun while newest | Rerun after a newer tag |
|---|---|---|
| before the tag | releases it all | refused, nothing pushed |
| tag pushed, no release page | keeps the tag, makes the page, builds | refused; the tag stays without a page |
| release page made, images not | refused: already has a release (as today) | refused |

In the last case, bump the version. In the second case after a newer tag, leave
the old tag or delete it by hand.

## Alternatives rejected

- Move `latest` after the release exists (PFactory's order problem): this
  repository already tags before it builds.
- A check before each image push: the group already keeps a newer release from
  running in between.

## Risks

- A deliberate patch release on an older line (1.2.4 after 1.3.0) is refused.
  The workflow releases only from `main`, so there is no such line today.
- GitHub keeps one pending run per group. An attest dispatch from another
  branch can now replace a pending release run, as one from `main` already can.
- Runs from before the fix are not protected (see the intent).
- Not covered: `deploy.yml` also pushes `latest`, `latest-gateway` and `latest-nix` on every
  merge to `main`. A rerun of an old Deploy run can still move them back.

## Verification

- O1: script tests with a local origin: free and existing tag below a newer tag
  are refused; above every tag passes.
- O2: script test: `1.2.3-rc.1`, `v1.2.3` and an empty version are refused.
- O3: a test reads the group from `release.yml`.
