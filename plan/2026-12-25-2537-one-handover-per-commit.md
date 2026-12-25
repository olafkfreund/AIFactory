---
status: draft
issue: 2537
tiers:
  1: "standard — the change only withholds a repeat send, never adds spend; tested with real local git"
  2: "light — guide and changelog"
reviewers:
  - agy   # plan review: it decides when a paid verification hand-over is skipped
  - agy   # diff review
files:
  - plan/2026-12-25-2537-one-handover-per-commit.md
  - apps/backend/pfactory/tfactory_client.py
  - apps/web-server/server/services/completion_orchestration.py
  - tests/test_tfactory_repeat_handoff.py
  - guides/PFACTORY_TAG_TAXONOMY.md
  - CHANGELOG.md
dependencies: []
---

# Plan: hand one build commit to TFactory once (#2537)

Decided by the manager on the owner's pre-approval of 2026-12-23.

## Why

One build commit is sent twice. A completed build with
`auto_handover_tfactory` is sent by `run_terminal_completion`
(`services/completion_orchestration.py`, fired once per task by
`.terminal_side_effects_done`). After an automatic merge, `_after_merge`
(`services/pr_endgame.py`) calls `re_test`, which calls
`maybe_auto_handoff_tfactory` again with no check.

The issue's cost claim does not hold. TFactory's `/api/specs/ingest` raises
"spec already exists" (409) before any planner is scheduled, so no second paid
verification normally starts (read in TFactory `dev` at `e7325071`,
`create_spec_ingest_workspace`). The exception is a stopped attempt: TFactory
replaces it, so today the re-test restarts it. The repeat also does harm, shown by failing tests on the current code:

- `tfactory_handoff.json` is overwritten: `sent: true` becomes `sent: false`.
- The push before the send recreates a branch that was deleted on merge.

## Proposed outcome

- **O1.** The automatic path sends a commit TFactory already took no second
  time, also after a restart. The record and the remote are left alone.
- **O2.** A new commit, or a failed send, is still sent.

## Design

In `apps/backend/pfactory/tfactory_client.py`, unless said otherwise.

- `send_handoff`: on success, add `source_sha` (the payload's commit) to the
  result. Both the automatic path and "Send to TFactory" record it.
- `write_handoff_record`: a result that was not sent keeps the previous
  `source_sha`, so a refused send by hand does not lose it.
- `maybe_auto_handoff_tfactory`: before building the payload (which pushes),
  return `{"sent": False, "reason": "already_sent"}` when the commit a
  hand-over would name now equals the recorded `source_sha`. Write no record.
- New `_named_commit`: the rule of `_recorded_hand_over`. It is the Job's
  recorded commit (`_recorded_build_sha`), unless `handover_commit` has newer
  commits on top of it; with no record it is `handover_commit`. So a lagging
  local branch is not a new commit. Limit: a local branch that diverged from
  the Job's commit also counts as the Job's commit, as the hand-over does today
  while origin holds that commit. If that branch was deleted on origin, the
  local work is not sent automatically; "Send to TFactory" sends it.
- `services/completion_orchestration.py`: do not warn on `already_sent`.

Accepted change: after a stopped or deleted TFactory attempt, the re-test no
longer restarts the same commit. "Send to TFactory" does.

Not changed: "Send to TFactory" always sends. The re-test stays: with auto merge
on, it retries a failed first send.

Order: #2518 changes the same two source files. Whichever lands second rebases,
keeps the skip before `build_ingest_payload`, and runs both test sets again.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 | test_one_commit_is_sent_once, test_a_repeat_does_not_recreate_a_deleted_branch, test_a_refused_send_by_hand_keeps_the_sent_commit, test_a_repeat_with_only_the_build_job_commit_is_skipped, test_a_lagging_local_branch_is_not_sent_again, test_a_local_commit_on_the_job_commit_is_sent_once | pre-merge |
| O2 | test_a_new_commit_is_sent_again, test_a_failed_send_is_retried, test_a_newer_build_job_commit_is_not_skipped | pre-merge |

## Steps

A tried patch exists (`aif2537.patch` and `aif2537-tests/`); the steps are
complete without it.

1. Add `tests/test_tfactory_repeat_handoff.py`: real git with a local bare
   origin, `_httpx_poster` and `_handoff_preflight_block` patched,
   `TFACTORY_BASE_URL` set to an `.invalid` host. Then in `tfactory_client.py`:
   in `send_handoff` (after `spec_taken`) set `source_sha` when `ok`; add
   `_sent_commit(spec_dir)` (reads `source_sha`, None on any bad file) and
   `_named_commit(spec_dir, spec_id)` above `write_handoff_record`; carry the
   commit there when not sent; add the skip at the top of the `try` in
   `maybe_auto_handoff_tfactory`, running `_named_commit` through
   `asyncio.to_thread`. Add `already_sent` to
   the reasons `completion_orchestration.py` does not warn on. Check: the nine
   new tests pass. Never call a
   real TFactory.
2. Add one paragraph to `guides/PFACTORY_TAG_TAXONOMY.md` under "Outbound
   TFactory transport", and one entry to `CHANGELOG.md` `[Unreleased]`,
   `### Fixed`.

## Post-merge

None. No setting, data or deploy step. A record written before this change has
no `source_sha`, so such a task may be sent once more, as today.

## Tests

With a temporary HOME, one run per folder:

- root: the new file, `tests/*.py` whose names contain handoff, handover,
  tfactory, pr_endgame, terminal, question or completion, plus
  `test_pfactory_routing.py`, `test_gate_marker_copyback.py`,
  `test_build_evidence_gate.py`, `audit/test_task_action_audit.py`. All pass.
- `tests/test_completion_evidence_gate.py` alone, from `apps/web-server`
  (`-c /dev/null --rootdir=../..`): it does not import beside the others.
- `apps/backend`: `pfactory/test_*.py` whose names contain handoff, handover or
  tfactory. All pass (they do not import from the repo root).
- `apps/web-server`: `tests/*.py` with the same name parts, plus
  `test_qa_gate.py` and `test_pause_publish_guard.py`. This set has failures on
  unpatched code; the list of failing names must be the same with the change.

## Rollback

Revert the commit. The extra `source_sha` key in the record is ignored by the
old code.

## Deviations

## Evidence

## Review triage
