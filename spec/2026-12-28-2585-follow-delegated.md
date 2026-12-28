---
status: approved
issue: 2585
intent: intent/2026-12-28-2585-follow-delegated.md
---

# Spec: delegated tasks are followed with no page open (#2585)

Decided by the manager on the owner's pre-approval of 2026-12-23.

## Design

- `delegation_tracker.follow_delegated_once`: reads the projects with
  `aload_projects`, skips those with no delegated item, and runs
  `scan_delegated_tasks` under `round_lock`, the Auto-Fix lock (#2538).
- `delegation_tracker.follow_loop`: one such round per
  `APP_DELEGATION_FOLLOW_INTERVAL_MINUTES` (default 5, `0` off), started and
  stopped in the server's lifespan.
- In the scan: the provider is built in a thread (it may run git), and the queue
  is read again after the provider call, so a status changed meanwhile is kept.
- The page's round keeps its call. It holds the same lock, so the two never
  overlap, the second one finds nothing left to move, and "Poll now" still
  checks at once, also with the interval at `0`.
- A transition writes the queue item and sends `task:status` to WebSocket
  clients. Nothing on the server listens to it, so no run starts.

### What counts as delivered

- Pull requests of every state are read. An open or merged one is delivered
  work. One closed without merging is also an answer: the item goes to
  `in_review` with its link, so a person sees what happened; it is never reported
  as unanswered. An open or merged match wins over a closed one.
- The author is compared without the `app/` prefix (`gh` prints
  `app/copilot-swe-agent`, REST prints `Copilot`).
- `#N` must not be followed by a digit.
- A pull request created more than 60 minutes before `delegatedAt` does not
  count. The hour is there because a resumed hand-over (#2545) stamps
  `delegatedAt` again while Copilot's session of up to 59 minutes runs.
- The list is narrowed with `since` (the oldest `delegatedAt` less that hour);
  only the REST provider honours it. A list of 200 is cut off, and then nothing
  is declined, unless it holds a pull request last updated before `since`
  (`gh` and GitLab list newest created first, so it reaches back far enough).
- A provider error leaves every item of the project as it is.
- The REST and `gh` providers come from the shared hub files (Factory#4077):
  bodies are asked for, and a project with its own token can list pull requests.

## Alternatives rejected

- Remove the page's call: "Poll now" would no longer check.
- A lock of its own: a second lock for the same queue, and the page's call
  would need it too.
- An external scheduler: more deployment for one small loop.

## Risks

- While the server checks a project, a page poll of it answers `busy` and an
  intake pass skips it until the next one.
- On the first check, a hand-over older than 24 hours with no pull request is
  `declined`.
- `gh` and GitLab ignore `since`: with 200 or more pull requests newer than the
  oldest hand-over, nothing in that project is declined until that item moves.
- The GitLab provider drops a merge request whose details fail to load and only
  logs it. The tracker notes such a failure and declines nothing in that check.
  The provider also loads the details of up to 200 merge requests of every state
  on each check; changing that needs the provider.
- The queue is read and written as everywhere in the server: a short blocking call
  to the project store. Writers that do not take the round lock can still race on
  another replica, as they can today.
- An older Copilot pull request for the same issue, more than an hour before a
  new hand-over, does not count, also when it is still open.

## Verification

`apps/web-server/tests/test_delegation_follow.py`, with the real queue code, lock
and lifespan; the provider and the event delivery are stand-ins. The error cases
use the real REST and `gh` providers with a stand-in transport and client.
