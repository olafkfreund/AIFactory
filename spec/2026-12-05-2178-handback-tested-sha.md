---
status: approved
issue: 2178
intent: intent/2026-12-05-2178-handback-tested-sha.md
---

# Spec: refuse a stale TFactory handback; detect a head change during the ready flip

## Design

### 1. Stale handback (`apps/backend/qa/correction.py`, `apply_correction`)

Revised after the second Codex plan review: the Job-based correction backend pushes its fix
from a disposable clone, so the local branch does not move and ancestry alone misses it. A
marker written at the push covers both backends.

**Rule.** A handback with a `tested_sha` (already 40-hex checked) is stale when either proof
holds:

- **Superseded marker.** The file `<spec>/handback_superseded/<tested_sha, lower case>` exists.
  `publish_correction` creates it for the receipt's `pre_fix_sha` right after it pushes a fix
  on top of that commit. Both correction backends push through `publish_correction`
  (`correction.py:57`, `agent_job_backend.py:581`), so this does not depend on the local
  branch.
- **Ancestry.** `_locate_build_commit(spec, spec.name)` resolves `(repo, head)`,
  `tested_sha.lower() != head.lower()`, and
  `git -C <repo> merge-base --is-ancestor <tested_sha> <head>` exits 0. This covers a local
  head moved by something other than a TFactory correction, for example the PR-review fixer.

So the handback is refused only when AIFactory can prove the task head has moved past the
tested commit. Every other outcome is accepted as today: no marker and the head cannot be
resolved, git exits 1 (not an ancestor), git exits 128 (the commit is unknown locally), or
git cannot run. The git reads run in a worker thread (`asyncio.to_thread`), so a slow
repository does not block the web server's event loop.

**Why ancestry and not plain inequality.** The local head is not always the commit TFactory
was handed:

- On the adopted, packed build path the Job pushes the build and records its SHA
  (`_recorded_build_sha`, `tfactory_client.py:392` and `:944`). The local branch can still sit
  on the approved head, an ancestor of the tested commit. Inequality would refuse a valid
  first handback.
- TFactory's test write-back commit (#2258) is a child of the build head and exists only on
  origin. If TFactory sends it as `tested_sha`, it is not an ancestor of the local head.

Both cases fail the ancestor test, so both are accepted.

**Order.** The check runs after the receipt path is computed and before the receipt is
created. It is skipped when that receipt already exists, so a replay of an accepted handback
still takes the `duplicate` branch and still replays a pending fix-completed callback
(`tests/test_handback_contract.py:421`). `located` is computed when `tested_sha` or
`tfactory_task_id` is set (today: only for `tfactory_task_id`).

**Refusal.** `apply_correction` returns, and writes nothing:

```python
{"success": False, "rejected": True, "started": False, "stale": True,
 "message": "Stale tested SHA: the task head has moved past it"}
```

The route returns it with HTTP 200, like the existing `Invalid tested SHA` refusal. It is not
audited and no receipt is stored, because `started` is false (`execution.py:1940`).

**Explicit retry.** `apply_correction` gets a keyword `retry: bool = False` that skips the
stale check. The route passes `retry=approval_rejected(spec_dir)` for a confirmed request: the
existing retry after a rejected approval (`execution.py:1919`). In that case the rejected fixer
may already have committed, and the operator resends the same handback on purpose. No request
field is added and the OpenAPI files do not change.

### 2. Ready race (`apps/web-server/server/services/pr_endgame.py`)

GitHub's REST call and its `markPullRequestReadyForReview` mutation both lack a head
precondition, so the window cannot be closed. It can be detected.

- New helper `mark_pr_draft(owner, repo, pr, *, runner)` next to `mark_pr_ready` (`:919`):
  runs `gh pr ready <pr> --repo <owner>/<repo> --undo` and returns `.ok`.
- In `_finish_adopted_pr` (`:2321`), after `mark_pr_ready` succeeds, re-read `_pr_head`:
  - same head: label `factory:done` and return ready, as today;
  - different head, or unreadable: call `mark_pr_draft`. If it succeeds, sleep and poll again,
    so the new head goes through the gate. If it fails, leave the loop: the issue gets
    `factory:needs-human` and the result is `ready: False`.
- The `shortcut:` comment is rewritten to state the remaining limit: the PR is briefly ready
  on an unverified head, and reviewers may get one notification.

## Alternatives rejected

- **Make `tested_sha` required now.** TFactory does not send it; every handback would fail.
  It becomes required after TFactory#1744 ships. Follow-up, not in this task.
- **A `retry` field on `ApplyCorrectionRequest`.** `tested_sha` is optional, so a caller who
  wants to force a run can already omit it. The field would add an API and OpenAPI change
  with no new capability. The server-side rejected-approval retry is the explicit retry.
- **Refuse on plain inequality with the local head.** False refusals on the adopted packed
  path and for a write-back head; see above.
- **Compare with origin's branch tip.** A network call inside `apply_correction`, and the
  write-back commit moves the origin tip without making the handback stale.
- **Also accept `_recorded_build_sha`.** It is never updated after a fix, so it would accept
  exactly the stale first delivery this task is about.
- **GraphQL `markPullRequestReadyForReview`.** It has no expected-head input either; it would
  change the call and keep the race.
- **Leave item 2 as an accepted limit.** The detection is about 15 lines and stops a
  `factory:done` label on an unverified head.

## Risks

- A stale handback is not detected when no correction was pushed on top of the tested commit
  and the local repository cannot prove ancestry: history was rewritten, or the head moved on
  origin only (a human push, or the Job backend's PR-review fix). This is today's behaviour,
  not a regression.
- If the fix was pushed and its receipt was later released, a replay of that handback now
  answers `stale` and no longer starts a second fixer.
- If the head changes on the watcher's last poll and the undo succeeds, the PR stays draft
  and the issue gets `factory:needs-human`; the new head is not verified in this run.
- The check is dormant until TFactory sends `tested_sha` (TFactory#1744). TFactory must treat
  `stale: true` as "superseded", not as an error to retry; the issue says so.
- One extra `git` process per handback that carries `tested_sha`.
- A PR can flip ready, then draft, then ready again when a push races the flip. If a transient
  `gh` failure makes the head unreadable after the flip, the PR also goes back to draft and
  is verified again on the next poll.

## Verification

- `tests/test_handback_contract.py`, new tests on a real two-commit git repository:
  stale ancestor is rejected with no `QA_FIX_REQUEST.md` and no `handback_receipts` entry;
  a superseded marker rejects with no repository at all; `publish_correction` writes the
  marker after a push;
  the head SHA starts the fixer, also in upper case; `retry=True` starts the fixer on a stale
  SHA; a SHA unknown to the repository starts the fixer; a replay of an accepted handback
  after the head moved answers `duplicate`.
- `apps/web-server/tests/test_pr_endgame.py`, new tests: the head changes after the flip, so
  `--undo` runs, the loop verifies the new head and the result is ready on it; `--undo`
  fails, so the result is `ready: False`.
- Existing: `tests/test_handback_contract.py`, `tests/audit/test_task_action_audit.py`,
  `apps/web-server/tests/test_w2_approved_branch_handoff.py`,
  `apps/web-server/tests/test_pr_endgame.py` stay green.
- `git diff --stat origin/dev -- apps/web-server/openapi.yaml apps/web-server/openapi-optin.yaml`
  is empty.
