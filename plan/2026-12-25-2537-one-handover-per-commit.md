---
status: approved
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
- `build_ingest_payload`: when `_git_info_and_push` returns no branch, origin is
  not known to hold the commit (LFS refused, push not read back, git error, no
  origin). It marks the payload with the private key `_unpushed`.
  `send_handoff` removes the key before anything reads the payload, and records
  no `source_sha` for such a send.
- `write_handoff_record`: a result that was not sent keeps the previous
  `source_sha`, so a refused send by hand does not lose it.
- New `_already_sent(spec_dir, spec_id)`. The known commits are the Job's
  recorded commit (`_recorded_build_sha`) and `handover_commit`, those that
  exist. It is true only when the recorded `source_sha` is one of them and each
  other one is its ancestor. Ancestry is asked in the repository that
  `_locate_build_commit` returns (it may be the build worktree). No recorded
  `source_sha`, no known commit, no repository, an unknown object or any
  exception is false: the build is sent. So a lagging local branch is not a new
  commit, and a diverged one is not skipped (which commit then goes out: see the
  limits).
- `maybe_auto_handoff_tfactory`: when `_already_sent` is true, return
  `{"sent": False, "reason": "already_sent"}` and write no record. This is the
  first thing after `wants_auto_handoff`, before `build_commit_count` (which can
  fetch `origin`, and counts a merged build with a deleted branch as empty) and
  before the payload (which pushes).
- `services/completion_orchestration.py`: do not warn on `already_sent`.

Limits, accepted: each of these sends the same commit twice, which TFactory
normally answers with 409. No lock and no new state.

- A packed build with no Job record and no local branch is sent without
  `source_sha`, so it is sent again.
- A send whose push was not confirmed (also a project with no `origin`) is sent
  again.
- There is no in-flight reservation: two calls that overlap, such as "Send to
  TFactory" during the automatic send, both send.

One more limit, unchanged from today: when the local branch has diverged from
the Job's commit and the Job's branch is still on origin, the repeat is not
skipped but sends the Job's commit again (`_recorded_hand_over`). TFactory
normally answers 409, the record changes to `sent: false` (its `source_sha`
stays), and the diverged local commits are not sent.

Accepted change: after a stopped or deleted TFactory attempt, the re-test no
longer restarts the same commit. "Send to TFactory" does.

Not changed: "Send to TFactory" always sends. The re-test stays: with auto merge
on, it retries a failed first send.

Order: #2518 changes the same two source files. Whichever lands second rebases,
keeps the skip before `build_ingest_payload`, and runs both test sets again.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 | test_a_sent_build_is_not_reported_empty, test_completion_does_not_warn_on_a_repeat, test_one_commit_is_sent_once, test_a_repeat_does_not_recreate_a_deleted_branch, test_a_refused_send_by_hand_keeps_the_sent_commit, test_a_repeat_with_only_the_build_job_commit_is_skipped, test_a_lagging_local_branch_is_not_sent_again, test_a_local_commit_on_the_job_commit_is_sent_once | pre-merge |
| O2 | test_a_new_commit_is_sent_again, test_a_failed_send_is_retried, test_a_newer_build_job_commit_is_not_skipped, test_a_diverged_local_branch_is_not_skipped, test_a_commit_that_never_reached_origin_is_sent_again | pre-merge |

On the old code the O1 tests fail (8 runs). The O2 tests and the `http_error`
case of the warning test pass there: they guard against a skip that is too wide.

## Steps

A tried patch exists (`aif2537.patch` and `aif2537-tests/`); the steps are
complete without it.

1. Add `tests/test_tfactory_repeat_handoff.py`: real git with a local bare
   origin, `_httpx_poster` and `_handoff_preflight_block` patched,
   `TFACTORY_BASE_URL` set to an `.invalid` host. Then in `tfactory_client.py`:
   add `_UNPUSHED`; mark the payload in `build_ingest_payload`; in
   `send_handoff` remove the mark and set `source_sha` when `ok` and not marked;
   add `_sent_commit(spec_dir)` (reads `source_sha`, None on any bad file) and
   `_already_sent` above `write_handoff_record`; carry the commit there when not
   sent; add the skip in `maybe_auto_handoff_tfactory` above the
   `build_commit_count` check, through `asyncio.to_thread`. Add `already_sent`
   to the reasons `completion_orchestration.py` does not warn on; the new file
   tests it through `run_terminal_completion`. Check: the 14 new test runs pass.
   Never call a real TFactory.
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

- 1 red: `pytest tests/test_tfactory_repeat_handoff.py` with dev's code → 8 failed, 6 passed
- 1: `pytest tests/test_tfactory_repeat_handoff.py` → 14 passed
- 1: `pytest` over the hand-over tests in tests → 916 passed; in apps/web-server → 1187 passed, 1 skipped
- 1: `pytest apps/backend/pfactory/test_tfactory_*.py` → 113 passed; `pytest tests/test_completion_evidence_gate.py` after the new test file → 18 passed together
- 1: `aifg (ruff and mypy ratchets)` → 0 regressed
- 2: guides/PFACTORY_TAG_TAXONOMY.md
- 2: CHANGELOG.md
- O1: `pytest tests/test_tfactory_repeat_handoff.py` → passed
- O2: `pytest tests/test_tfactory_repeat_handoff.py` → passed

## Review triage

- agy-plan r1: 4 findings
- [blocker] agy-plan r1 F1 ancestry repo and None==None skip not guarded in plan => fixed (plan/2026-12-25-2537-one-handover-per-commit.md Design: repo from _locate_build_commit, no recorded or known commit means send; apps/backend/pfactory/tfactory_client.py _already_sent)
- agy-plan r1 F2 skip after build_commit_count can fetch or report empty_build => fixed (apps/backend/pfactory/tfactory_client.py maybe_auto_handoff_tfactory; tests/test_tfactory_repeat_handoff.py test_a_sent_build_is_not_reported_empty)
- agy-plan r1 F3 same commit can still be sent twice (no source_sha, no lock) => fixed (plan/2026-12-25-2537-one-handover-per-commit.md Design, 'Limits, accepted'; documented only, no lock, because a second send is the smaller fault)
- agy-plan r1 F4 no test for the completion warning; O2 tests pass on old code => fixed (tests/test_tfactory_repeat_handoff.py test_completion_does_not_warn_on_a_repeat; plan 'Done when' says the O2 tests are guards)
- agy-diff r1: 1 finding
- agy-diff r1 F1 two planned test groups and the changelog are missing from the evidence => fixed (plan/2026-12-25-2537-one-handover-per-commit.md)
