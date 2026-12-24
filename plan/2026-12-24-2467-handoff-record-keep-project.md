---
status: approved
issue: 2467
tiers:
  1: "standard - local logic in one backend file and its two writers, with a regression test"
  2: "light - remove one function that can never run, and two comments that name it"
  3: "light - one changelog entry and one row of the environment reference"
reviewers:
  - agy (plan) # another provider reads the plan against the code
  - agy (diff) # another provider checks the diff against the plan
files:
  - apps/backend/pfactory/tfactory_client.py
  - apps/backend/pfactory/test_tfactory_verdict.py
  - apps/web-server/server/routes/execution.py
  - apps/web-server/tests/test_tfactory_handoff_record.py
  - apps/web-server/server/paths.py
  - apps/web-server/server/specpath.py
  - apps/web-server/server/services/revert_pr.py
  - docs/docs/environment-reference.md
  - CHANGELOG.md
  - plan/2026-12-24-2467-handoff-record-keep-project.md
dependencies: []
---

# Plan: a failed hand-over keeps the project of the one that worked

## Why

Two places write `tfactory_handoff.json` in the spec folder, and both write the
newest result over the old one, also when it failed (`sent: false`):

- `send_to_tfactory` / `handoff_to_tfactory` in `routes/execution.py`
  (`write_text`, which also writes through a symlink planted in the spec
  folder);
- `maybe_auto_handoff_tfactory` in `pfactory/tfactory_client.py` (atomic).

One reader exists, `_recorded_tfactory_project`. It takes
`tfactory_project_id` only when `sent` is true. It serves the pull request
attach and the task calls. No frontend, MCP or status page reads the file.

So one good hand-over and one failed repeat lose the recorded project, and the
attach falls back to `TFACTORY_PROJECT_ID` or the project name. Reproduced for
both writers.

`migrate_legacy_data()` in `server/paths.py` copies `~/.aifactory` to
`~/.aifactory` only when the first exists and the second does not. Both are the
same path, so it can never run.

## Proposed outcome

- **O1.** After a repeat whose send fails, the record says `sent: false` with the
  new reason, and the attach still uses the project of the last successful
  hand-over. A repeat refused at the push, or one that fails while the payload
  is built, writes nothing: the earlier record stays as it is, on purpose.
- **O2.** A successful hand-over replaces the whole record.
- **O3.** Old records read as before. A missing, broken or unusable record
  carries nothing over.
- **O4.** `migrate_legacy_data` is gone.
- **O5.** A task deleted while its hand-over is in flight stays deleted.

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23.

One function, `write_handoff_record(spec_dir, result)`, in
`tfactory_client.py`, used by both writers:

- if the spec folder is gone it raises `FileNotFoundError` and writes
  nothing. `write_json_atomic` would otherwise create the folder again, and it
  would show up as a task. Both writers already handle `OSError`;
- if `result` is not `sent` and `_recorded_tfactory_project(spec_dir)` returns
  an id, it adds `last_sent_project_id` to what it writes;
- it writes with `core.file_utils.write_json_atomic` (`ensure_ascii=True`, so
  the bytes are ASCII as before).

`_recorded_tfactory_project` reads `tfactory_project_id` when `sent` is true,
and `last_sent_project_id` only when `sent` is false. A record where `sent` is
missing or something else gives no project. Both pass the same `_PROJECT_ID` check as in
#2450. The writer gets the old id only through this reader, so nothing
unchecked is copied. A second failure reads the kept id, so it survives any
number of failures.

The route's response and the returned result do not change.

No spec id is kept: the result carries none, and TFactory's spec id is the
AIFactory spec id.

Rejected: keeping `tfactory_project_id` on a failed record. It would change the
#2450 rule that a `sent: false` id is not trusted, and a reader could take it
for the newest attempt's.

Risks:

- The record is in a folder an agent may write. A forged
  `last_sent_project_id` can do what a forged `tfactory_project_id` already can
  (see the #2450 plan): TFactory still checks the token, spec id and
  repository.
- A record written by the route is now mode 0600, as the automatic one already
  is. The same user reads it.
- No lock. Each writer reads and writes with no await between them.

Removing the migration: it has no effect on import, and no test or module calls
it. `shutil` was imported only for it. The comments in `specpath.py` and
`revert_pr.py` that mention it are corrected.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1, O2, O3, O5 | `apps/web-server/tests/test_tfactory_handoff_record.py` | pre-merge |
| O4 | `grep -rn migrate_legacy_data apps tests` finds nothing | pre-merge |

## Steps

1. Record writer.
   - `apps/backend/pfactory/tfactory_client.py`: import `write_json_atomic`
     from `core.file_utils`; change the reader (line 1590); add
     `write_handoff_record` before `_task_request` (line 1601); in
     `maybe_auto_handoff_tfactory` (lines 1782-1794) replace the temp-file
     block with `write_handoff_record` inside the same
     `contextlib.suppress(OSError)`; drop `import tempfile`.
   - `apps/web-server/server/routes/execution.py`: import it with
     `send_handoff` and use it at line 1063. Keep the `except OSError`.
   - `apps/backend/pfactory/test_tfactory_verdict.py` lines 286 and 299: patch
     `tempfile.mkstemp` directly, not `tc.tempfile`.
   - Add `apps/web-server/tests/test_tfactory_handoff_record.py`.
   → verify by the new test.
   Deps: none
   Traps: tests need a temporary HOME.
   Skills: none
2. Delete `migrate_legacy_data`, its call and `import shutil` from
   `apps/web-server/server/paths.py`. Fix the docstring of `specpath.py` and
   the comment at `services/revert_pr.py` line 40.
   → verify by the grep in Done when and the related tests.
   Deps: none
   Traps: none
   Skills: none
3. Add one line to `CHANGELOG.md` under Unreleased, Fixed. Extend the
   `TFACTORY_PROJECT_ID` row of `docs/docs/environment-reference.md` (line 603)
   with the `last_sent_project_id` sentence.
   → verify by reading the diff.
   Deps: 1
   Traps: none
   Skills: none

## Post-merge

1. Nothing to deploy by hand; it ships with the next release.

## Tests

With a temporary HOME:

- `pytest apps/web-server/tests/test_tfactory_handoff_record.py
  apps/web-server/tests/test_handoff_tfactory_route.py` → all pass;
- `pytest apps/backend/pfactory/test_tfactory_verdict.py
  apps/backend/pfactory/test_tfactory_pr_attach.py
  tests/test_tfactory_auto_handoff.py tests/test_handoff_push_lease.py` → all
  pass;
- for step 2, the files that use `revert_pr`, `specpath` or `server.paths`:
  `pytest $(grep -rlE 'revert_pr|specpath|server\.paths' tests
  apps/web-server/tests --include='*.py')` → all pass;
- `ruff check` and `ruff format --check` on the changed Python files.

## Rollback

Revert the commit. Old code ignores `last_sent_project_id`.

## Deviations

## Evidence

- 1 red: `pytest tests/test_tfactory_handoff_record.py` in apps/web-server with the code of dev → 3 failed, 23 passed
- 1: 44e96de9
- 1: `pytest pfactory/test_tfactory_*.py` in apps/backend → 101 passed
- 2: 44e96de9
- 2: `pytest` over the files that use revert_pr, specpath, server.paths or TFactory → 910 passed, 1 skipped in apps/web-server/tests; 199 passed in tests/
- 3: CHANGELOG.md
- O1: `pytest tests/test_tfactory_handoff_record.py tests/test_handoff_tfactory_route.py` in apps/web-server → 29 passed
- O2: `pytest tests/test_tfactory_handoff_record.py` → passed
- O3: `pytest tests/test_tfactory_handoff_record.py` → passed
- O4: `grep -rn migrate_legacy_data apps tests` → 0 matches
- O5: `pytest tests/test_tfactory_handoff_record.py` → passed

## Review triage

Two checks of the draft and trial fix, 2026-12-24:

- The writer recreated a spec folder deleted during a hand-over: confirmed,
  fixed (Design, O5).
- O1 claimed too much for a push refusal: confirmed, O1 and the changelog line
  reworded.
- No test command for step 2: confirmed, added to Tests.
- Nothing caught a record write that stopped being suppressed: confirmed, the
  O5 test covers it.
- agy-plan r1: 3 findings
- agy-plan r1 F1 low plan/2026-12-24-2467-handoff-record-keep-project.md:74-77: `_recorded_tfactory_project` is specified as "reads `tfactory_project_id` when `sent` is true, else `last_s => fixed (f75a7d10)
- agy-plan r1 F2 low plan/2026-12-24-2467-handoff-record-keep-project.md:69-70,80: `write_handoff_record(spec_dir, result)` must build a copy (e.g. `dict(result)`) rather than mutating `r => rejected: the tried fix already builds a new dict, and the tests check the returned result
- agy-plan r1 F3 info plan/2026-12-24-2467-handoff-record-keep-project.md:117: `apps/backend/pfactory/test_tfactory_verdict.py:1-12` does not `import tempfile`, so patching `tempfile.mkst => rejected: the tried fix already adds that import
- agy-diff r1: 2 findings
- agy-diff r1 F1 low apps/web-server/tests/test_tfactory_handoff_record.py:55-70: Plan outcome O1 states that a repeat refused at the push or failing during payload build writes nothing a => fixed (5cda3e04)
- agy-diff r1 F2 info apps/backend/pfactory/test_tfactory_verdict.py:310: `assert not list(tmp_path.glob(".tmp"))` no longer matches the temp-file naming used by `core.file_utils.atomic_w => fixed (5cda3e04)
