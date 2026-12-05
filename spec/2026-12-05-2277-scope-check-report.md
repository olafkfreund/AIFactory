---
status: approved
issue: 2277
intent: intent/2026-12-05-2277-scope-check-report.md
---

# Spec: report when a build changes files or dependencies its plan does not declare

## Design

Three parts: a pure checker, a thin git-and-record wrapper, and a few lines at the two places that
open a pull request.

### 1. Pure checker: `apps/backend/artifact_scope.py` (new)

A port of Factory's `scripts/artifact_scope.py` (Factory#3950). Standard library only, no I/O
except the `.hub-sha` lookup Factory already does under `head`.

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
  - `scope_policy(env=None) -> str`, modelled on `drift_policy()` in
    `apps/backend/trusted_plan.py:645`: reads `AIFACTORY_SCOPE_POLICY`, strips and lower-cases it,
    returns it if it is `report` or `block`, otherwise `report`. There is no `off` value.

### 2. Wrapper: `apps/web-server/server/services/scope_check.py` (new)

One public function, called from `gather_pr_context` in `pr_endgame.py`, which both PR-opening
paths already call (the completion endgame and the merger sweep):

`check(project_path, spec_dir, spec_id, base, worktree, *, plan_path, approved_head, runner) -> dict`

It never raises. It returns, and writes to `task_metadata.json` under the key `scopeCheck`:

```json
{"policy": "report", "declared": true, "measured": true, "dependencies_checked": false,
 "plan_ref": "none", "blocked": false,
 "findings": [{"rule": "out-of-plan", "path": "src/other.py"}]}
```

Steps:

1. Read `spec_dir/implementation_plan.json` (missing or invalid: treated as `{}`).
2. Find the work ref the same way the path-risk floor does (`pr_endgame.py:300`):
   `cli.workspace_commands._discover_pushed_ref(project_path, spec_id)`; when it returns a ref, git
   runs in `project_path` against that ref, otherwise in `worktree` against `HEAD`. This covers the
   kubejob path, where the control-plane worktree stays on the base branch (#1089).
3. Read the plan text when `plan_path` is given: `git show <ref>:<plan_path>`, where `<ref>` is
   `approved_head` when it is a 40-hex string (`plan_ref: "approved"`), otherwise the work ref
   (`plan_ref: "head"`). A failed read means no plan text (`plan_ref: "none"`).
4. `scope = declared_scope(plan, plan_text)`. When `scope.files is None`: record
   `declared: false`, run no diff, stop.
5. Changed paths: `git diff --no-ext-diff --no-textconv --name-status -M -z origin/<base>...<ref>`
   through `changed_paths`. For each changed path under `.github/workflows/` or `.github/actions/`
   one more `git diff --no-ext-diff --no-textconv origin/<base>...<ref> -- <path>` supplies the
   `diffs` mapping `dependency_paths` requires. Any failed git call: record `measured: false`,
   stop.
6. `findings_for_scope(scope, changed, diffs, Path(git cwd), slug,
   check_dependencies=plan_text is not None)`. `slug` is the stem of `plan_path`, or `spec_id`
   when there is none.
7. `blocked` is true only when the policy is `block` and there is at least one finding, or the
   policy is `block`, a scope is declared and the diff could not be measured (fail closed, as the
   path-risk floor does).
8. Log one line with the spec id (through `sanitize_log`), the policy and the counts per rule. No
   path goes to the log.

`plan_path` and `approved_head` come from `requirements.json` → `provenance`, which
`gather_pr_context` already reads. `plan_path` is the `plan` entry of `source_artifacts`, validated
by the existing `_ARTIFACT_PATH` rule; `_artifact_lines` is split so the validated paths are
available as a mapping and the PR-body lines are built from it.

### 3. Call sites

- `gather_pr_context` (`pr_endgame.py:1986`): calls `scope_check.check` after
  `apply_path_risk_floor` and returns the result as `ctx["scope_check"]`.
- `scope_note(result) -> str` in `scope_check.py`: empty when there are no findings; otherwise a
  `**Scope check (<policy>)**` section listing at most 50 findings as `` - <rule>: `<path>` ``,
  with backticks and control characters removed from the path and a `… and N more` line.
- `run_pr_endgame` (`pr_endgame.py:2346`): new keyword `scope_check: Mapping[str, object] | None =
  None`. Just before `create_pr`: when `blocked`, log and return
  `{"ok": False, "reason": "out_of_scope", "findings": <count>}`; otherwise append `scope_note` to
  the body. The adopted-PR branch above it is not changed: the PR already exists, so the result is
  only recorded.
- `completion_orchestration.py:641`: passes `scope_check=ctx.get("scope_check")`.
- `merger.py` (sweep, near line 425): `raise _SkipTask("out_of_scope")` when `blocked`, and
  appends `scope_note` to its own body.
- `docs/docs/environment-reference.md`: one row for `AIFACTORY_SCOPE_POLICY`.

### Decisions carried from the intent

1. The check runs once, before the PR, over the whole diff against the base. Not per subtask.
2. `block` only withholds the PR and records `blocked: true`. It does not mark the task failed and
   does not hand back to the planner. Handing back is an owner decision and a follow-up.
3. Declared scope is the subtask union plus the plan's `files:` and deviation `files:`.
4. Without a readable `plan/<slug>.md` the dependency rule is not applied, and that is recorded.
5. The plan is read at the approved commit when the task has one, else at the build's head, and
   the choice is recorded in `plan_ref`.
6. The default stays `report`.

## Alternatives rejected

- Check after each subtask: a file left for a later subtask is a false finding, it needs changes
  in the wave engine that other teams are editing, and the issue asks for measurement first.
- Vendor Factory's two scripts unchanged (as `ruff.toml` does for hub files): the approval checker
  is 500+ lines AIFactory has no use for, and its approval rules would look enforced here.
- Reuse `cli.workspace_commands._get_changed_files_from_git` for the diff: it returns
  `--name-only`, so the old side of a rename is lost and there is no per-file diff for the
  workflow pin rule. Only its ref discovery is reused.
- Build a synthetic plan text from the subtask lists and call `scope_findings`: quoting a path
  into YAML-like text and parsing it back is more fragile than passing a `Scope`.
- Put the code in `pr_endgame.py`: the file is 2,600 lines and several teams are editing it this
  wave. A separate module keeps the shared diff to a few lines.
- Record in `requirements.json` provenance: that block is copied from a signed contract.
  `task_metadata.json` is where the path-risk floor already records its advisory result.
- An `off` policy value: the default already fails nothing, so there is nothing to switch off.
- Normalise subtask paths (`./`, trailing `/`): it would hide the planner's real output from the
  measurement.
- Fail the task in `block` mode: needs a new task state and a decision the owner has not made.

## Risks

- False positives from the planner's lists (directories, `./` prefixes, files the build generates,
  build bookkeeping committed to the branch). Expected, and the reason the default is `report`.
  The PR body section is the visible cost: a noisy list on every auto-PR until scope quality
  improves.
- A plan read from the build's own head (`plan_ref: "head"`) can be widened by the build. It is
  recorded, not prevented. It must be settled before `block` is the default.
- Deviation sections widen scope and are not covered by any digest in AIFactory.
- An adopted branch whose name does not end in the spec id is diffed from the control-plane
  worktree's `HEAD`, as the path-risk floor is. On the kubejob path that can be the base branch,
  which gives an empty diff: recorded as measured with no findings. Known limit, shared with #1089.
- `.hub-sha` lookups read the working tree at the git cwd, not the work ref. On the kubejob path a
  vendored directory added by the build itself is not seen as vendored.
- Extra git calls on every `gather_pr_context`, including each merger sweep: one `for-each-ref`,
  one `diff`, at most one `show`, and one `diff` per changed workflow file.
- `block` mode has unit tests only. Nobody should set it before the report data is read.
- The formatter here uses line length 88 and Factory uses 100, so the port is not byte-identical
  and later Factory fixes must be ported by hand.

## Verification

- `apps/backend/.venv/bin/pytest tests/test_artifact_scope.py -q`: Factory's cases pass (all but
  the one digest test, which tests the approval checker), plus the scope-union mapping and the
  policy resolver (unset, typo, `block`, mixed case).
- `apps/backend/.venv/bin/pytest apps/web-server/tests/test_scope_check.py -q`: report mode returns
  findings, records `scopeCheck` and does not block; `block` sets `blocked`; an undeclared scope
  runs no diff; a failed diff is `measured: false` and blocks only under `block`; the PR-body note
  escapes paths and caps the list; `run_pr_endgame` still calls `create_pr` in report mode with
  findings and returns `out_of_scope` without calling it when blocked.
- The existing PR-endgame and merger tests still pass:
  `apps/backend/.venv/bin/pytest apps/web-server/tests/test_pr_endgame.py
  apps/web-server/tests/test_pr_endgame_path_risk_floor.py apps/web-server/tests/test_merger.py -q`.
- `ruff check` and `ruff format --check` on the changed files.
