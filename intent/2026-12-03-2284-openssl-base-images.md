---
status: approved
approved_digest: e2b088083db945ab
issue: 2284
author: olafkfreund
---

# Intent: Refresh AIFactory base images with patched OpenSSL

## Problem

AIFactory's gateway and runtime image checks report two high-severity OpenSSL advisories, CVE-2026-107494 and CVE-2026-124709. The affected images carry `openssl-4.0-libcrypto` and `openssl-4.0-libssl` at `4.0.3-r8`. A fresh scan of the candidate in #2276 and a local rebuild of its current gateway recipe both reproduced that version.

The signed Chainguard package index provides `4.0.4-r0`. Installing it explicitly in the locally rebuilt gateway image succeeded, and Python reported OpenSSL 4.0.4.

## Proposed outcome

AIFactory can build and pin its base images with patched OpenSSL. The gateway startup and request smoke pass, the runtime image passes its relevant smoke checks, and their scans clear both OpenSSL advisories. Any remaining advisories are visible in the existing gates so #2287 can be reassessed with current evidence.

## Affected users and systems

AIFactory's base-image publishing workflow, its digest-pinned images and their consumers, and PRs blocked by the gateway or runtime image scans.

## Constraints

Preserve digest pins and the existing smoke and security gates. Verify the installed package versions in the resulting images. Keep dependency changes for npm and the frontend in their own scope. Publish images and merge PRs through the normal owner-approved workflow.

## Open questions

None for the intent. The spec can determine which image stages need the package constraint and how to verify their digests.
