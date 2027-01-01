---
status: approved
issue: 2666
author: olafkfreund
---

# Intent: a long build delivers its work, and a failed delivery is visible

## Problem

A build Job gets its GitHub token once, when it starts. The token lives one hour and is not new at that moment, so the
Job has at most 60 minutes, often only 30. Run `e2e-20270101-pulseboard-5` finished after 57 minutes. Its push was
refused with `Invalid username or token`, the Job ended, and the only copy of the finished work was gone.

Nobody was told. The server saw the failed push, but the task then said "approve the plan", and the card in CFactory
still said `dispatched` 25 minutes later.

A build that stops to ask a question saves its work with the same old token, so it can fail in the same way.

## Proposed outcome

- **O1.** A build that ends after its token has expired delivers its branch, with no person involved.
- **O2.** When a build finished but could not push, its work is kept and can be delivered later without a new build,
  also after a restart of the server. The limits are listed below.
- **O3.** When delivery fails for good, the task says that the push failed and why, and the card in CFactory leaves
  `dispatched`. The card needs the CFactory change that is made beside this one.
- **O4.** A build that stops for a question after its token has expired keeps its work, and the answer continues from
  that work.
- **O5.** What the server delivers can only add commits to the one branch that the server expects for that task.
- **O6.** A push that is refused for another reason (no access, a protected branch, a network failure) keeps its own
  message.

## Affected users and systems

- Everyone whose build runs as a Kubernetes Job on the packed path (the live setup).
- AIFactory: the build Job, the web server, the object store, the task page.
- CFactory: reads the event and the task list. Its part (spec, section 6) is its own issue, released together with this.

## Constraints

- The Job runs code that an agent wrote. It must not get a stronger, longer or renewable credential.
- What the Job hands over is untrusted input for the server.
- No forced push, and no push to a base branch.
- An uncertain push must be safe to repeat.
- Builds that finish in time behave as they do now.

## Limits

In the first three cases the task says that no copy was kept.

- **A Job that is killed** (time limit, node failure, out of memory) loses its work, as today. The copy is made only
  when a finished build, or a stop for a question, could not push.
- **Work larger than 100 MiB** (compressed, only the new commits) is not kept.
- **Changed Git LFS files** are not in the copy, so such a build is not kept.
- **How long a copy stays:** without an end today. The bucket `factory-artifacts` deletes only the roles `log` (30 days)
  and `evidence` (396 days); there is no rule for `build` (factory-gitops `apps/minio/manifests/manifests.yaml`, as
  fetched on 2027-01-01). A later rule for `build` sets the time limit for a late delivery.

## Open questions

None.
