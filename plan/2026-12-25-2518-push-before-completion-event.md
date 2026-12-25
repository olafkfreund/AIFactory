---
status: draft
issue: 2518
spec: spec/2026-12-25-2518-push-before-completion-event.md
author: olafkfreund
tiers:
  1: "heavy - changes the function that pushes with credentials, and adds its refusals and the commit pin"
  2: "heavy - a new place that publishes code with credentials, behind pause and QA gates, on a path two callers reach"
  3: "light - changelog entry and one paragraph of documentation"
reviewers:
  - agy  # plan review; the publish conditions, before approval
  - agy  # diff review; provider other than the implementer
files:
  - intent/2026-12-25-2518-push-before-completion-event.md
  - spec/2026-12-25-2518-push-before-completion-event.md
  - plan/2026-12-25-2518-push-before-completion-event.md
  - apps/backend/pfactory/tfactory_client.py
  - apps/web-server/server/services/completion_orchestration.py
  - apps/web-server/server/services/completion.py
  - apps/web-server/server/services/completion_event.schema.json
  - tests/test_completion_names_pushed_branch.py
  - docs/docs/task-lifecycle.md
  - CHANGELOG.md
dependencies: []
---

# Plan: push before the completion event, and name the build in it (#2518)

## Why

The claim holds on current `dev`. `run_terminal_completion`
(`completion_orchestration.py`) calls `emit_terminal_completion` before the
TFactory hand-over and the PR endgame, which do the only server-side pushes of a
co-mounted build. The event's `correlation` has no branch, commit or PR. A
cluster Job pushes before it exits (`maybe_push_workspace_branch`), but its
event names nothing either.

## Decisions

Decided by the manager on the owner's pre-approval of 2026-12-23.

- Push before the event only when the task pushes anyway: a TFactory hand-over,
  or auto PR for a non-adopted PR on GitHub whose head passes `qa_gate.check`.
  Not GitLab: its endgame runs no git, so it pushes nothing today. Never while
  `held_reason` is set; it is read again before the LFS upload and before the
  push. An empty build is already not `is_completed` (#1070).
- No rewrite on the auto PR path: `resolve_task_head` already refuses a local
  and origin branch that diverged, so nothing is pushed then. A test keeps it.
- Push only what was checked: on the auto PR path the located branch and commit
  must be the ones the QA gate saw.
- Refuse what the hand-over refuses before it pushes: the adopted-contract
  checks move from `build_ingest_payload` into one helper used by both.
- Never push after the step ran: `.terminal_side_effects_done` stops the
  hand-over push and `.pr_endgame_done` the auto PR push.
- The wait is not bounded. A timeout would leave the push thread running beside
  the hand-over's own push. The cost is under Risks in the spec.
- Reuse `_git_info_and_push` (lease, LFS). A Job's push is read from its
  recorded SHA, and named only while origin still holds it
  (`_recorded_hand_over`).
- Fields, in `correlation`: `branch`, `source_sha`, `pr_number` (adopted PR
  only, sent even when nothing was pushed; the hub's `CorrelationBlock` allows
  extra keys and declares `branch` and `pr_number`). `source_sha` is also set
  at top level: CFactory declares and keeps that field and drops `correlation`;
  the hub's `CompletionEvent` allows extra fields.
- Known limit: a retry of an undelivered event after the hand-over or endgame
  ran pushes nothing, so a local build's event then has no `branch` or
  `source_sha`. The values are not saved in the spec folder for the retry.
- Best effort: an error leaves the fields out. The hand-over or endgame pushes
  again and reports a failure as today.
- Rejected: sending the event after the endgame; a second event when a PR opens;
  pushing every completed build; pushing past a held QA gate.

## Order

Land after #2499 and #2502. #2502 does not touch these hunks. #2499 does: it
changes the marker test, so the "not yet sent" test below must be `_event_due`.

## Steps

1. `tfactory_client.py`:
   - Move the adopted-contract checks of `build_ingest_payload` into
     `_adopted_provenance(spec_dir, req, contract, verified)`, unchanged.
   - `_git_info_and_push`: after a push that landed, append `sha` to `handed`.
     New `only=(branch, sha)`: anything else located is not pushed. New `held`:
     asked before the LFS upload and before the push; true pushes nothing.
   - Add `publish_build(spec_dir, spec_id, contract, *, push, only=None,
     held=None)`. It
     runs `_adopted_provenance` first. With `push` it calls `_git_info_and_push`
     and takes `handed[0]`; without, it takes branch and SHA from
     `_recorded_hand_over`. It returns `{branch, source_sha}` or `{}`, and
     `{}` when the result is not `only`.
   - Check: `tests/test_handoff_push_lease.py` and the adopted hand-over tests.
2. `completion_orchestration.py`, `completion.py`, the schema, the new test:
   - Add `_publish_build(spec_dir, project_path, spec_id, backend_path,
     trusted, logger) -> dict` above `run_terminal_completion`. It applies the
     conditions above, passes `handoff_contract(spec_dir, trusted)` and, for
     auto PR, the checked `(branch, head)` and `held` (a fresh `held_reason`
     read), catches every error with a warning, and adds `pr_number` from
     `adopted_handoff` also after an error. The auto PR push runs inside
     `github_app.org_github_token` after `warm_org_token`.
   - Move `_trusted_cache` and `_get_trusted` above the `if is_terminal:`
     block, then call `_publish_build` when `is_terminal and is_completed and
     _event_due(spec_dir)`. It must stay before the marker is read.
   - On top of #2499:

     ```python
     def _event_due(spec_dir: Path) -> bool:
         """True while this build's "completed" event has not gone out."""
         try:
             sent = (spec_dir / ".terminal_completion_emitted").read_text().split()[:1]
         except OSError:
             return True
         return "".join(sent).endswith(":qa")
     ```

   - Pass `published=` to `emit_terminal_completion` only when non-empty; it
     does `event["correlation"].update(published or {})` and copies
     `source_sha` to the top level.
   - Schema: add `branch`, `source_sha` (min 40), `pr_number` (min 1) to
     `correlation.properties`, and `source_sha` to the top-level properties.
3. Documentation: `CHANGELOG.md` (Unreleased, Fixed) and one bullet in
   `docs/docs/task-lifecycle.md` section 11. The guide also gives the retry
   limit. Both say that the branch is named
   only after a push that landed, that the event can arrive later, and that a
   restart during the push can lose it. No API route changes, so no
   OpenAPI change.

## Tests

`tests/test_completion_names_pushed_branch.py` (real git, local bare remote):

- hand-over pushes before the event, and the event passes the schema;
- unchanged or no push: a task that does not push, a paused task, a build that
  is not completed, an empty build, an event already sent;
- a rejected push still sends the event and is reported;
- auto PR pushes only past the QA gate, under the org token; no push for another
  provider (GitLab included), an adopted PR, or a head the gate did not check;
- no push when a hold lands after the first check, or over a rewritten branch;
- a Job record that origin does not hold is not named; an adopted PR number is
  still sent when the push fails;
- no push after the hand-over or the endgame ran;
- an adopted task whose local copies differ from the contract is not pushed;
- a Job's push and an adopted PR are named without a push.

Run it with `tests/test_handoff_push_lease.py`, the hand-over tests,
`apps/web-server/tests/test_org_installation_wiring.py` and every test file that
mentions `run_terminal_completion`, `emit_terminal_completion`,
`_git_info_and_push`, `build_ingest_payload` or `maybe_auto_handoff`.

## Done when

The new tests pass, those for the event naming a pushed build having failed
before the change, and the related files pass on the branch that holds #2499 and
#2502.

## Rollback

Revert the commit. No data or setting changes.

## Deviations

## Evidence

## Review triage
