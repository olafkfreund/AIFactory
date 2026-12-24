---
status: approved
issue: 2277
spec: spec/2026-12-05-2277-scope-check-report.md
coders:        # steps 1-5, run on 2026-12-05; steps 6-7 are the manager's own session
  1: claude    # independent: no Deps, passes its own check alone
  2: claude    # independent once step 1 is done; own test file
  3: claude    # needs step 2 only; own tests
  4: claude    # needs step 3 only; own tests in test_merger.py
  5: claude    # independent documentation row
tiers:
  1: "standard — a port plus two small new functions, with a regression test file"
  2: "standard — local new logic (git calls through an injected runner, one metadata write), with tests"
  3: "standard — wiring in the pre-PR path; default behaviour unchanged and tested; block path is opt-in"
  4: "light — one call site, under 20 changed lines, covered by existing and new tests"
  5: "light — one documentation row"
  6: "standard — local fixes in the port and the wrapper, removes the block path, with tests"
  7: "light — changelog and documents"
reviewers:
  - codex          # plan review before approval (managed policy: plan has standard steps)
  - codex (diff)   # diff review after the last step; a provider other than the implementer
  - agy (plan)     # the revision of 2026-12-24; Codex is paused
  - agy (diff)     # the finished branch; Codex is paused
files:
  - apps/backend/artifact_scope.py                         # new: the port
  - tests/test_artifact_scope.py                           # new: ported and new tests
  - apps/web-server/server/services/scope_check.py         # new: git + record wrapper
  - apps/web-server/tests/test_scope_check.py              # new
  - apps/web-server/server/services/pr_endgame.py          # run_scope_check, run_pr_endgame, _artifact_lines
  - apps/web-server/server/services/merger.py              # measure and body note
  - apps/web-server/tests/test_pr_endgame.py               # run, not changed
  - apps/web-server/tests/test_merger.py                   # sweep tests
  - docs/docs/environment-reference.md                     # the old setting row is not added
  - CHANGELOG.md
  - intent/2026-12-05-2277-scope-check-report.md
  - spec/2026-12-05-2277-scope-check-report.md
  - plan/2026-12-05-2277-scope-check-report.md
dependencies: []
---


# Plan: report when a build changes files or dependencies its plan does not declare

AIFactory#2277, first slice. Port Factory's declared-scope check (Factory#3950) and run it before a
pull request is opened. It only reports.

Paths are relative to the repo root. Factory's source is `scripts/artifact_scope.py` in
`/mnt/code/Source-home/GitHub/Factory` (read only). The last change to it is commit `f5cc6b6`.

## Approved decisions

Decisions 1 to 4 were approved on 2026-12-05. Decisions 5 to 10: Decided by the manager on the owner's pre-approval of 2026-12-23.
So are decisions 11 to 14, made after the third outside review.

1. Once per PR, just before it is created, over `origin/<base>...<head>`. `<head>` is the commit
   `create_pr` pushes (`expected_head`). Without a 40-hex SHA nothing is diffed. Not per subtask,
   not in `gather_pr_context`, not on a dry run, not in the merger when the PR is already open.
2. Declared scope: every subtask's `files_to_create` and `files_to_modify` in
   `implementation_plan.json`, plus `files:` and deviation `files:` of `plan/<slug>.md`.
   `dependencies:` come only from `plan/<slug>.md`. No file entry anywhere means not checked.
3. The dependency rule applies only when a `plan/<slug>.md` was read.
4. The plan is read with `git show` at `provenance.approved_head_sha` when it is 40-hex, else at
   the measured head.
5. Report only. There is no policy setting and no `block`. The check never fails a build, never
   withholds a PR and never raises into the endgame. Blocking is a later decision after measured numbers.
6. Vendored folders (`.hub-sha`) are read from the measured commit with `git ls-tree`, never from
   the working tree.
7. Deviation lists: the port does what Factory does today. Factory drops them when the plan has no
   top-level `files:`. Such a plan is reported as `scope not declared`, even when subtasks list
   files. This is a limit.
8. Every reading or parsing error (provenance, `implementation_plan.json`, the plan text, git) is
   recorded as `could not be measured: <cause>`, and the PR body says so. The cause is a fixed
   phrase or a type name.
9. A paused task is not measured and nothing is written. A control file that cannot be read
   counts as paused, as for `create_pr`.
10. Not in this change: frontend, PFactory contract, per-subtask checks, blocking, handing back to
    the planner, allow-lists for build bookkeeping files.
11. One check has 30 s in all: a monotonic deadline for every git call. A default-runner call
    gets 10 s or what is left, the smaller one. A used-up budget is
    `could not be measured: TimeoutExpired`. The workflow diffs stay one call per file: one call
    for all would need parsing of quoted paths and rename headers.
12. An unexpected error anywhere, recording and logging included, is
    `could not be measured: <TypeName>`. `None` is only for a paused task.
13. The PR body has the unmeasured line only for `could not be measured: ...`. It has nothing
    for `None` and for `scope not declared`.
14. A named plan with no known commit SHA is `could not be measured`, never `scope not declared`.

## Where the port differs from Factory

| Difference | Why |
| --- | --- |
| Helpers from `check_artifact_approvals.py` are inlined | AIFactory has no approval checker |
| Line length 88, not 100 | this repo's formatter |
| `findings_for_scope`, `declared_scope` added | the scope also comes from subtask lists |
| `check_dependencies` flag | decision 3 |
| Optional `pinned` folders in `dependency_paths` | decision 6; with `None` it behaves as Factory |
| `declared_scope` gives no scope for a Deviations list without `files:` | decision 7 |

`parse_scope` and `_deviation_files` are unchanged.

Hub follow-up: Factory's `parse_scope` should report, not silently drop, a deviation `files:` list
in a plan without a top-level `files:`.

## Result record

`task_metadata.json` key `scopeCheck`: `head`, `declared`, `measured`, `dependencies_checked`,
`plan_ref` (`approved`, `head`, `none`), `reason` (empty, `scope not declared`, or
`could not be measured: <cause>`), `findings` (`rule`, `path`).

## Steps

Steps 1 to 5 were done on 2026-12-05 and are on the branch. Steps 6 and 7 are this revision.

1. `apps/backend/artifact_scope.py` and `tests/test_artifact_scope.py`: the port. Deps: none.
2. `apps/web-server/server/services/scope_check.py` and its tests: `check`, `scope_note`. Deps: 1.
3. `pr_endgame.py`: `_artifact_paths`, `run_scope_check`, the call in `run_pr_endgame`. Deps: 2.
4. `merger.py`: measure after the dry-run return, add the note. Deps: 3.
5. `docs/docs/environment-reference.md`: a setting row. Removed again by step 7. Deps: none.
6. Review fixes and removal of the block path, in one commit. Deps: 5. One commit, because
   `run_scope_check` returns `None` for a paused task and the old `scope["blocked"]` lines would
   raise on it.
   - `artifact_scope.py`: the `pinned` argument; no scope for a Deviations list without `files:`.
   - `scope_check.py`: `_pinned_dirs`; `reason`; `read_provenance` is called inside the boundary;
     only a missing `implementation_plan.json` is ignored; an unreadable plan text raises, also
     when there is no commit to read it at; recording and logging are inside an error boundary;
     `unmeasured(head, exc)` builds the result for an unexpected error.
   - `pr_endgame.py`: `run_scope_check` reads provenance in the callback, returns `None` only for
     a paused task, returns `unmeasured` for any other error, and wraps the runner in
     `_within_scope_budget` (30 s in all, 10 s per default-runner call).
   - Remove the block path: `scope_policy` and its environment variable, `blocked` and `policy`
     in the record, the `out_of_scope` return in the endgame, the skip in the merger, the docs
     row.
   - red: `pytest tests/test_artifact_scope.py apps/web-server/tests/test_scope_check.py
     apps/web-server/tests/test_merger.py` with the new tests on the old code.
7. `CHANGELOG.md` under `## [Unreleased]`, `### Added`; intent, spec and plan. Deps: 6.

Traps: `scope_check.py` must not import `pr_endgame` (circular). Never log exception text: a
timeout message carries the command line. Keep the `pr_endgame.py` diff small: #2171 edits the same
file (other hunks).

Merge with dev (63 commits), checked against steps 3 and 4:

- The head is unchanged: `create_pr` still pushes `expected_head` and returns `None` when origin
  does not match it. The merger still passes the `head_sha` it measured.
- #2385 added pause checks. `create_pr` runs through `pause_checked`, the scope check did not. It
  now returns early for a paused task.
- The delegated-build changes do not touch either call site.

## Tests

```
pytest --asyncio-mode=auto tests/test_artifact_scope.py \
  apps/web-server/tests/test_scope_check.py apps/web-server/tests/test_merger.py
ruff check <changed files>
ruff format --check <changed files>
```

`pytest` is `apps/backend/.venv/bin/pytest`. Run it with a temporary `HOME`.

Steps 6 and 7 are not on the branch yet. The results below are from a trial copy of the branch
with those steps applied, on 2026-12-24.

181 passed: `tests/test_artifact_scope.py` 58, `test_scope_check.py` 42, `test_merger.py` 81. The
same tests on the branch without steps 6 and 7: 40 fail, 141 pass. Many fail only because `check()`
changed its arguments.

The 39 test files that name the endgame or the merger: 989 passed, 1 skipped.

Each guard was removed alone on a copy, and at least one test failed each time: no call after the
deadline, call limit cut to what is left, 10 s per call, budget applied, endgame boundary, endgame
error is not `None`, pause, record and log boundary, check boundary, named plan without a commit,
unmeasured note (both ways), empty note for `None`, unreadable plan, pins from the commit, given
pins used, tree-listing failure, Deviations rule, corrupt `implementation_plan.json`, provenance
inside the boundary, non-SHA head, diff failure.

## Rollback

Revert the merge commit. No migration. The only stored state is the `scopeCheck` key, which nothing
reads. Report only, so there is nothing to switch off.

## Post-merge

1. Nothing to deploy by hand and no setting. After the next release, read `scopeCheck` from the
   finished tasks and count declared, measured and findings per rule. That count is the input for
   the owner's decision on blocking.
2. Follow-ups: the hub line above; whether a plan read at the build's head may count; an
   allow-list if build bookkeeping files show up as `out-of-plan`.

## Draft review

Codex reviewed the 2026-12-05 draft twice; both ended NOT READY and all confirmed findings were
fixed (see Review triage). A third review, of this revision, ended NOT READY. Its findings are answered in decisions 9 and
11 to 14, in step 6 and in the spec. The text after those changes has had no outside review.
Review output approves nothing.

## Deviations

- The diff review of 2026-12-05 left three findings open (vendored folders, Deviations lists,
  provenance errors). Step 6 answers them.

- Step 7: `docs/docs/environment-reference.md` lost its row in the same commit as step 6.

- Step 6: the generated autonomy matrix names a line number in `pr_endgame.py`, which moved.
  Regenerated with `scripts/gen_autonomy_matrix.py`; nothing else in it changed. More files:
  - docs/docs/compliance/autonomy-matrix.md
  - docs/static/compliance/autonomy-matrix.json

## Evidence

- 6 red: the three changed test files on the branch before step 6 → 40 failed, 141 passed
- 6: `pytest tests/test_artifact_scope.py` → 58 passed
- 6: `pytest apps/web-server/tests/test_scope_check.py apps/web-server/tests/test_merger.py` → 123 passed
- 6: the web-server test files that name the endgame or the merger → 794 passed, 1 skipped, and 1 failure caused by a lint edit of a test helper, corrected in 29e297e3
- 6: `scripts/cq_ratchet.py` with ruff and with mypy → 0 regressed
- 7: CHANGELOG.md

## Review triage

- codex r1: 7 findings
- codex r1 F1 [blocker] check could measure a commit other than the published head => fixed (plan decision 1, step 2 detail)
- codex r1 F2 [blocker] raised measurement error bypassed block => fixed (step 2 detail, structure block)
- codex r1 F3 double measurement, dry-run write, non-atomic write => fixed (steps 3 and 4 detail)
- codex r1 F4 blocked response lost the finding count => fixed (step 3 detail)
- codex r1 F5 wrong expected result in the check_dependencies=False test => fixed (step 1 detail)
- codex r1 F6 call-site paths lacked direct tests => fixed (steps 3 and 4 detail)
- codex r1 F7 docs table has four columns => fixed (step 5)
- codex r2: 4 findings
- codex r2 F1 plan-read error failed open under block => fixed (step 2 detail, `errored`)
- codex r2 F2 fallback branch ref can move before the push => fixed (decision 1, step 2 detail item 4)
- codex r2 F3 concurrent endgame and sweep can both measure => rejected: no lock in a report-mode slice; each record names its head and equal heads give equal results
- codex r2 F4 debug traceback could carry paths => fixed (step 2 detail, type name only)
- agy-plan r1: 8 findings
- agy-plan r1 F1 The result of an unexpected error is not specified, and recording and logging are outside the boundary => fixed (9622c98afa)
- agy-plan r1 F2 It is not specified when the PR body has the unmeasured line => fixed (9622c98afa)
- agy-plan r1 F3 No time limit for a whole check => fixed (9622c98afa)
- agy-plan r1 F4 A named plan without a commit SHA is recorded as scope not declared => fixed (9622c98afa)
- agy-plan r1 F5 A commit between steps 6 and 7 could raise on a paused task => fixed (9622c98afa)
- agy-plan r1 F6 The spec says the host's PR head is never used for an adopted PR => fixed (9622c98afa)
- agy-plan r1 F7 The intent says halts nothing by default, and the Tests section reports a trial => fixed (9622c98afa)
- agy-plan r1 F8 An unreadable control file counts as paused => rejected: the pull request step treats it the same way; now written in decision 9
- agy-diff r1: 1 finding
- agy-diff r1 F1 The Tests section still says that steps 6 and 7 are not on the branch => rejected: that text is part of the approved plan; the Evidence section names what ran on the branch
