---
status: approved
issue: 2518
spec: spec/2026-12-25-2518-push-before-completion-event.md
author: olafkfreund
tiers:
  1: "heavy - changes the functions that push with credentials, and shares their refusals"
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
  - apps/web-server/server/services/pr_endgame.py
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
  `held_reason` is set, on either path; it is read again before the LFS upload
  and before the push, and an unreadable control file pushes nothing. An empty
  build is already not `is_completed` (#1070).
- Each path uses the push that would run anyway. Hand-over:
  `_git_info_and_push`. Auto PR: the push of `create_pr`, taken out into
  `push_branch`, so it is never forced. A failed fetch in `resolve_task_head`
  cannot turn it into a rewrite.
- Push only what was checked: auto PR pushes the commit the QA gate saw.
- Refuse what each path refuses before it pushes. Hand-over: the held-contract
  and adopted-contract checks move from `build_ingest_payload` into two helpers
  used by both. `{}` (held) and `None` stay distinct. Auto PR: safe branch
  names, a repository (`_split_repo`), GitHub, not an adopted PR.
- Never push after the step ran: `.terminal_side_effects_done` stops the
  hand-over push and `.pr_endgame_done` the auto PR push.
- Two concurrent completion calls may both push the same commit. That is
  harmless, and the marker still lets one event out. No lock.
- The wait is not bounded. A timeout would leave the push thread running beside
  the hand-over's own push. The cost is under Risks in the spec.
- A Job's push is read from its recorded SHA, and named only while origin still holds it
  (`_recorded_hand_over`).
- Fields, in `correlation`: `branch`, `source_sha`, `pr_number` (adopted PR
  only, sent even when nothing was pushed; the hub's `CorrelationBlock` allows
  extra keys and declares `branch` and `pr_number`). `source_sha` is also set
  at top level: CFactory declares and keeps that field and drops `correlation`;
  the hub's `CompletionEvent` allows extra fields.
- Known limit: a retry of an undelivered event after the hand-over or endgame
  ran pushes nothing, so a local build's event then has no `branch` or
  `source_sha`. The values are not saved in the spec folder for the retry.
- Best effort: the hand-over or endgame pushes again and reports a failure as
  today. An error in the auto PR push still names a Job's recorded push; any
  other error leaves the branch fields out.
- Rejected: sending the event after the endgame; a second event when a PR opens;
  pushing every completed build; pushing past a held QA gate.

## Order

Land after #2499 and #2502. #2502 does not touch these hunks. #2499 does, in
`completion_orchestration.py`: keep both sides (its `_qa_did_not_approve` and
QA downgrade first, then the code here), and make the "not yet sent" test
`_event_due`, with a test that an approval after a QA rejection names the build.
The CHANGELOG bullet goes under Unreleased, Fixed, beside theirs.

## Steps

1. `tfactory_client.py` and `pr_endgame.py`:
   - Move the held-contract check of `build_ingest_payload` into
     `_refuse_held_adoption(spec_dir, contract)` and its adopted-contract checks
     into `_adopted_provenance(spec_dir, req, contract, verified)`, unchanged.
   - `_git_info_and_push`: after a push that landed, append `sha` to `handed`.
     New `held`: asked before the LFS upload and before the push; true pushes
     nothing.
   - Add `publish_build(spec_dir, spec_id, contract, *, push, held=None)`. It
     runs both refusals first. With `push` it calls `_git_info_and_push` and
     takes `handed[0]`; without, it takes branch and SHA from
     `_recorded_hand_over`. It returns `{branch, source_sha}` or `{}`.
   - `pr_endgame.py`: move the `_safe_branch` refusal, the fetch, the push and
     the head check of `create_pr` into `push_branch(*, worktree, branch, base,
     expected_head=None, runner) -> bool`; `create_pr` calls it and behaves as
     before.
   - Check: `tests/test_handoff_push_lease.py`, `tests/test_create_pr_fetches_branch.py`,
     `tests/test_lfs_push_sites.py` and the adopted hand-over tests.
2. `completion_orchestration.py`, `completion.py`, the schema, the new test:
   - Add `_publish_build(spec_dir, project_path, spec_id, backend_path,
     trusted, logger) -> dict` above `run_terminal_completion`. It applies the
     conditions above. For auto PR it calls `push_branch` with the head that
     passed `qa_gate.check` and `runner=pause_checked(spec_dir)`, inside
     `github_app.org_github_token` after `warm_org_token`. When that named
     nothing, it calls `publish_build` with `handoff_contract(spec_dir,
     trusted)`, `push` true only for a hand-over, and `held` (a fresh
     `held_reason` read). `push=False` still reads a Job's recorded push, so a
     held QA gate does not lose it. The auto PR part has its own `try`, so an
     error there (a hold between git commands, a timeout) still reaches
     `publish_build`. When `push` is false, `publish_build` runs inside
     `github_app.project_github_token(project_path)`; the hand-over push keeps
     the token it uses today. Every error is caught with a warning, and
     `pr_number` from `adopted_handoff` is added also after an error.
   - Move `_trusted_cache` and `_get_trusted` above the `if is_terminal:`
     block, then call `_publish_build` when `is_terminal and is_completed and
     _event_due(spec_dir)`. It must stay before the marker is read.
   - Before #2499, "not yet sent" is `not .terminal_completion_emitted.exists()`.
     On top of it:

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
- auto PR pushes only past the QA gate, the checked commit, under the org token;
  no push for another provider (GitLab included), an adopted PR, no repository,
  or a branch equal to its base;
- auto PR never forces, also over a branch it could not fetch;
- no push when a hold lands after the first check, on both paths;
- a held contract of an adopted task, and an adopted task whose local copies
  differ from the contract, are not pushed;
- a Job record that origin does not hold is not named; a Job's push is named
  when the QA gate holds or the auto PR push raises, and is read under the
  project's token; an adopted PR number is still sent when the push fails;
- no push after the hand-over or the endgame ran;
- a Job's push and an adopted PR are named without a push;
- two concurrent completion calls send one event.

Run the web-server test files from the repository root with
`-o asyncio_mode=auto`. Run it with `tests/test_handoff_push_lease.py`, the hand-over tests,
`apps/web-server/tests/test_org_installation_wiring.py` and every test file that
mentions `create_pr`, `push_with_lfs`, `run_terminal_completion`, `emit_terminal_completion`,
`_git_info_and_push`, `build_ingest_payload` or `maybe_auto_handoff`.

## Done when

The new tests pass, those for the event naming a pushed build having failed
before the change, and the related files pass on the branch that holds #2499 and
#2502.

## Rollback

Revert the commit. No data or setting changes.

## Deviations

- Two lint notes in `tfactory_client.py` that no longer apply are gone.

## Evidence

- 1 red: `pytest tests/test_completion_names_pushed_branch.py` with dev's code → 12 failed, 20 passed
- 1: `pytest tests/test_completion_names_pushed_branch.py` → 32 passed
- 2 red: `pytest tests/test_completion_names_pushed_branch.py` with dev's code → 12 failed, 20 passed
- 2: `pytest` over the 70 test files that name completion, the pull request step or the hand-over → 1227 passed, 1 xpassed
- 2: `pytest apps/web-server/tests` → 2943 passed, 1 skipped
- 2: `gates (ruff and mypy ratchet, format, constructs, matrix)` → 0 regressed
- 3: docs/docs/task-lifecycle.md

## Review triage

- agy-plan r1: 5 findings
- agy-plan r1 F1 [blocker] plan step 2 limits the fresh hold re-check to the auto PR path => fixed (plan/2026-12-25-2518-push-before-completion-event.md; the tried code already re-checked on both paths and failed closed, so only the wording was wrong; tests/test_completion_names_pushed_branch.py also covers a late hold on the hand-over path)
- agy-plan r1 F2 auto PR pre-push can rewrite after a failed fetch, and skips the repo and safe-branch checks => fixed (apps/web-server/server/services/pr_endgame.py push_branch, taken out of create_pr and never forced; apps/web-server/server/services/completion_orchestration.py adds _split_repo and pause_checked; tests for no repo, branch equal to base and no forced push failed on the first tried fix)
- agy-plan r1 F3 shared adopted check loses the held-contract ({} against None) refusal => fixed (apps/backend/pfactory/tfactory_client.py _refuse_held_adoption, used by build_ingest_payload and publish_build; its test failed on the first tried fix, which pushed)
- agy-plan r1 F4 two concurrent completion calls run the pre-push twice and spec point 6 has no test => fixed (tests/test_completion_names_pushed_branch.py two-call test, one event; spec and plan say why there is no lock: both push the same commit, and the endgame already lets two callers run gather_pr_context)
- agy-plan r1 F5 a packed build with QA evidence still missing must still name the Job's recorded push => fixed (plan/2026-12-25-2518-push-before-completion-event.md and the spec state it; tests/test_completion_names_pushed_branch.py test_a_job_push_is_named_when_the_qa_gate_holds; the same now holds when the auto PR push raises, and the read runs under the project's org token)
- agy-diff r1: 0 findings
