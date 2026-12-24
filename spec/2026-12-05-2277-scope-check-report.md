---
status: approved
issue: 2277
intent: intent/2026-12-05-2277-scope-check-report.md
---

# Spec: report when a build changes files or dependencies its plan does not declare

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23: the check reports only (no `block`
policy), vendored folders are read from the measured commit, and every reading error is recorded as
"could not be measured". The review findings behind this are in the issue comment of 2026-12-05.

Decided by the manager on the owner's pre-approval of 2026-12-23, after the third outside review:

- One whole check has a time budget of 30 s. A used-up budget is
  `could not be measured: TimeoutExpired`.
- An unexpected error anywhere, recording and logging included, gives an unmeasured result
  `could not be measured: <TypeName>`. `None` is only for a paused task.
- The PR body says "could not be measured" only for that reason.
- A plan that is named but cannot be read, because no commit SHA is known, is not measured.

Three parts: a pure checker, a thin git-and-record wrapper, and a few lines at the two places that
open a pull request.

### 1. Pure checker: `apps/backend/artifact_scope.py` (new)

A port of Factory's `scripts/artifact_scope.py` (Factory#3950). Standard library only, no I/O
except the `.hub-sha` lookup Factory does under `head`.
`dependency_paths` and `findings_for_scope` take an optional `pinned` set of folders. When it is
given, the checkout is not read. This is the one change to Factory's rules code.

- Factory's module imports five names from its approval checker, which AIFactory does not have.
  They are inlined, with the private helpers they need: `STAGES`, `Finding`, `split_frontmatter`
  (with `UnreadableError`), `strip_comment`, `deviation_lines` (with `_scan`, `_next_fence`,
  `_next_comment`, `_heading`, `_is_text` and their regexes). Nothing else of the approval checker
  is ported: no digests, no approval rules, no CLI.
- Ported unchanged in behaviour: `Scope`, `parse_scope`, `matches`, `changed_paths`,
  `dependency_paths`, `scope_findings`.
- One refactor, so a scope that does not come from one plan text can be checked: the body of
  `scope_findings` moves to
  `findings_for_scope(scope, changed, diffs, head, slug, *, check_dependencies=True)`;
  `scope_findings(plan_text, ...)` becomes `findings_for_scope(parse_scope(plan_text), ...)`.
- Two AIFactory additions in the same module:
  - `declared_scope(implementation_plan, plan_text) -> Scope`. Subtask entries are every string in
    `files_to_create` and `files_to_modify` of every subtask of every phase (the walk
    `review_tier._all_files` does; non-dict phases and subtasks and non-string entries are
    skipped). They go through the same `_valid` rule as plan entries: valid ones join `files`,
    invalid ones join `errors`. `plan_text`, when given, adds `parse_scope(plan_text)`'s files,
    dependencies and errors. `files` is `None` (not checked) only when there are no subtask
    entries and the plan text declares no `files:`. Entries are not normalised (`./a.py` is a
    `bad-scope-entry`): report mode is there to count exactly this.
  - A plan with no top-level `files:` but with a `## Deviations` file list declares no scope
    ("scope not declared"), whatever the subtasks list. Factory drops such a list (`parse_scope`
    returns `files = None`), so checking the subtask files alone would report the very paths the
    deviation names. This is a limit. Hub follow-up: `scripts/artifact_scope.py` should report a
    deviation list under a plan without `files:`.

### 2. Wrapper: `apps/web-server/server/services/scope_check.py` (new)

One measuring function, called at the two places that are about to open a pull request, each of
which already knows the commit it will publish:

`check(spec_dir, spec_id, base, worktree, head, *, read_provenance, runner) -> dict`

`head` is the commit `create_pr` will push: the `expected_head` SHA both callers resolve with
`resolve_task_head` (which already picks between a stale `origin/<branch>` and a local branch that
is ahead, #2586). The check measures that commit, in the task worktree, and nothing else. It does
not discover a ref of its own. When the caller has no 40-hex SHA, nothing is diffed and the result
is `measured: false`: a branch name can move between the check and the push, so a result for it
would not describe the published commit.

It never raises. It returns, and writes to `task_metadata.json` under the key `scopeCheck`:

```json
{"head": "<sha or null>", "declared": true, "measured": true, "dependencies_checked": false,
 "plan_ref": "none", "reason": "", "findings": [{"rule": "out-of-plan", "path": "src/other.py"}]}
```

`reason` is empty when measured, `scope not declared`, or `could not be measured: <cause>`. The
cause is a fixed phrase or an exception type name, never a path or a message.

Steps, all inside one error boundary:

1. `read_provenance()` returns the plan path and the approved head from `requirements.json`.
2. Read `implementation_plan.json`. Missing means `{}`. Unreadable or invalid is an error.
3. When there is a plan path: `git show <ref>:<plan_path>`, where `<ref>` is the 40-hex approved
   head, else `head`. No 40-hex commit, a failed read or missing frontmatter is an error. There
   is no fallback to the subtask lists.
4. `scope = declared_scope(plan, plan_text)`. No scope: stop, no diff.
5. Changed paths: `git diff --name-status -M -z origin/<base>...<head>`. When the dependency rule
   applies, `git ls-tree -r -z --name-only --full-tree <head>` gives the folders that hold
   `.hub-sha`, and each changed workflow or action file gets one more diff.
6. `findings_for_scope(..., pinned=<those folders>)`.
7. Write the record with `write_json_atomic`, only when `task_metadata.json` holds an object.
8. One log line: spec id, declared, measured, reason, counts per rule. No path, no traceback.

An error in step 7 or 8 also gives an unmeasured result with the type name. The record on
disk may then be missing or older than the returned result.

`plan_path` and `approved_head` come from `requirements.json` → `provenance`. `plan_path` is the
`plan` entry of `source_artifacts`, validated by the existing `_ARTIFACT_PATH` rule;
`_artifact_lines` in `pr_endgame.py` is split so the validated paths are available as a mapping.
A small `run_scope_check(spec_dir, spec_id, base, worktree, head, runner)` in `pr_endgame.py`
calls `scope_check.check`, so both callers pass the same inputs. It never raises. It returns
`None`, and does nothing, only for a paused task (#2385). A control file that cannot be read
counts as paused, as it does for `create_pr`. Any other error gives the unmeasured result.

Time budget: one monotonic deadline, 30 s, for all git calls of one check. No call starts after
it. With the default runner a call gets 10 s, or what is left when that is less (instead of
120 s). A given runner cannot be cut off in the middle of a call.

### 3. Call sites

Measurement happens only where a PR is about to be created or observed, never in
`gather_pr_context`: that function also runs for dry-run sweeps and for tasks whose PR is already
open, and a second measurement would overwrite the record behind a published PR.

- `run_pr_endgame`: calls `run_scope_check` with `expected_head` once, before the adopted-PR
  branch. Just before `create_pr` it appends `scope_note` to the body.
- `merger.py` (sweep): after the head is resolved and after the `dry_run` return, calls
  `pe.run_scope_check` with `head_sha` and appends `scope_note` to its own body. The merger returns
  `already_open` before this point when the endgame has opened the PR.
- `scope_note(result) -> str`:
  - `reason` starts with `could not be measured: `: the heading and the line "Could not be
    measured: <cause>. Not blocking."
  - `None` (paused task): empty.
  - `scope not declared`: empty.
  - Else empty without findings; else a `**Scope check (report)**` section with at most 50
    findings, backticks and control characters removed from each path.
- `gather_pr_context` and `completion_orchestration.py` are not changed.
- `CHANGELOG.md`: one entry under `## [Unreleased]`. No new setting.

### Decisions carried from the intent

1. The check runs once, before the PR, over the whole diff against the base. Not per subtask.
2. Report only. No PR is withheld and no task fails. Blocking is a later decision.
3. Declared scope is the subtask union plus the plan's `files:` and deviation `files:`.
4. Without a readable `plan/<slug>.md` the dependency rule is not applied, and that is recorded.
5. The plan is read at the approved commit when the task has one, else at the build's head, and
   the choice is recorded in `plan_ref`.
6. There is no policy setting.

## Alternatives rejected

- Check after each subtask: a file left for a later subtask is a false finding, it needs changes
  in the wave engine that other teams are editing, and the issue asks for measurement first.
- Vendor Factory's two scripts unchanged (as `ruff.toml` does for hub files): the approval checker
  is about 440 lines AIFactory has no use for, and its approval rules would look enforced here.
- Reuse `cli.workspace_commands._get_changed_files_from_git` and its pushed-ref discovery, as the
  path-risk floor does: it returns `--name-only`, so the old side of a rename is lost and there is
  no per-file diff for the workflow pin rule; and its discovery prefers a cached `origin` ref,
  which on the co-mount path can sit at the base while the local branch holds the work (#2586).
  The check would then pass a commit that is not the one published.
- Measure in `gather_pr_context`: it runs again in the merger after a successful endgame and in
  dry-run sweeps, so the record would be rewritten and a dry run would write.
- Build a synthetic plan text from the subtask lists and call `scope_findings`: quoting a path
  into YAML-like text and parsing it back is more fragile than passing a `Scope`.
- Put the code in `pr_endgame.py`: the file is 2,600 lines and several teams are editing it this
  wave. A separate module keeps the shared diff to a few lines.
- Record in `requirements.json` provenance: that block is copied from a signed contract.
  `task_metadata.json` is where the path-risk floor already records its advisory result.
- Keeping an opt-in `block` value: nobody may use it before the numbers are read.
- Normalise subtask paths (`./`, trailing `/`): it would hide the planner's real output from the
  measurement.
- Fail the task on a finding: needs a new task state and a decision the owner has not made.

## Risks

- False positives from the planner's lists (directories, `./` prefixes, files the build generates,
  build bookkeeping committed to the branch). Expected, and the reason the check only reports.
  The PR body section is the visible cost: a noisy list on every auto-PR until scope quality
  improves.
- A plan read from the build's own head (`plan_ref: "head"`) can be widened by the build. It is
  recorded, not prevented. It must be settled before any blocking.
- Deviation sections widen scope and are not covered by any digest in AIFactory.
- When no head SHA was resolved the check is not measured.
- The endgame and a merger sweep can run for the same task at the same moment and both measure.
  There is no lock. Each record names the head it measured, and two measurements of one head are
  equal, so the last write is still a true record.
- For an adopted PR the measured commit is the PR head that `completion_orchestration.py` reads
  from the host. If the task worktree does not have that commit, the result is
  "could not be measured". The check itself fetches nothing.
- A task paused after the check has started is still recorded.
- Extra git calls once per PR opened: one `diff`, at most one `show` and one `ls-tree`, and one
  `diff` per changed workflow file. The 30 s budget bounds them together, so a PR with very many
  workflow files can end as not measured. One `diff` for all of them was not used: its output
  would have to be split by parsing quoted paths and rename headers.
- The formatter here uses line length 88 and Factory uses 100, so the port is not byte-identical
  and later Factory fixes must be ported by hand.

## Verification

- `tests/test_artifact_scope.py`: Factory's cases (all but the digest test), the scope union, the
  given `pinned` folders, and the Deviations-without-`files:` rule.
- `apps/web-server/tests/test_scope_check.py`: findings are recorded; each reading error is "could
  not be measured" and escapes nothing; vendored folders come from the commit (a real git
  repository in a temporary folder); a paused task is not measured; the git limit and the 30 s
  budget with a slow runner and 50 workflow files; an error while recording or logging; a named
  plan without a commit; the three `scope_note` cases.
- `apps/web-server/tests/test_merger.py`: the note in the body, nothing on a dry run.
- The existing PR-endgame and merger tests still pass:
  `apps/backend/.venv/bin/pytest apps/web-server/tests/test_pr_endgame.py
  apps/web-server/tests/test_pr_endgame_path_risk_floor.py apps/web-server/tests/test_merger.py -q`.
- `ruff check` and `ruff format --check` on the changed files.
