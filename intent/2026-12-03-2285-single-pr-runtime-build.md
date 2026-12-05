---
status: approved
approved_digest: 77067d8c13ca5aa2
issue: 2285
author: Olaf Krasicki-Freund
---

# Intent: Build the AIFactory PR runtime image once

## Problem

A normal AIFactory PR can build and load the same amd64 runtime target in two jobs. The required Docker P0 acceptance job and the standalone root-image build use separate cache scopes. The audit traced 24 minutes to the standalone build in run 46370229731 and 32 minutes to the required P0 build in cold run 46419033502.

## Proposed outcome

One build produces the runtime image used by the PR's acceptance tests, scans, and startup smoke. A representative PR shows one runtime build invocation and records comparable build timing. The gateway check continues to cover its separate image.

## Affected users and systems

AIFactory contributors, GitHub-hosted PR runners, image acceptance and security checks, and the maintainers of the required Docker P0 check.

## Constraints

Preserve the required check context, Node major validation, image pinning, daily security refresh, scans and gateway coverage. Keep release and deploy image reuse for a separate follow-up.

## Open questions

None for the problem framing.
