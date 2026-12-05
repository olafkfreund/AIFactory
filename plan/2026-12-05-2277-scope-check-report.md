---
status: draft
issue: 2277
spec: spec/2026-12-05-2277-scope-check-report.md
coders:        # this wave is Fable-only: every step goes to a Claude worker of the 2277 team
  1: claude    # independent: no Deps, passes its own check alone
  2: claude    # independent once step 1 is done; own test file
  3: claude    # needs step 2 only; own tests
  4: claude    # needs step 3 only; own tests
  5: claude    # independent documentation row
tiers:
  1: "standard — a port plus two small new functions, with a regression test file"
  2: "standard — local new logic (git calls through an injected runner, one metadata write), with tests"
  3: "standard — wiring in the pre-PR path; default behaviour unchanged and tested; block path is opt-in"
  4: "light — two call sites, under 20 changed lines, covered by existing and new tests"
  5: "light — one documentation row"
reviewers:
  - codex          # plan review before approval (managed policy: plan has standard steps)
  - codex (diff)   # diff review after the last step; a provider other than the implementer
files:
  - apps/backend/artifact_scope.py                         # new: the port
  - tests/test_artifact_scope.py                           # new: ported and new tests
  - apps/web-server/server/services/scope_check.py         # new: git + record wrapper
  - apps/web-server/tests/test_scope_check.py              # new
  - apps/web-server/server/services/pr_endgame.py          # gather_pr_context, run_pr_endgame, _artifact_lines
  - apps/web-server/server/services/completion_orchestration.py  # one keyword argument
  - apps/web-server/server/services/merger.py              # block skip and body note
  - apps/web-server/tests/test_pr_endgame.py               # only if an existing assertion needs the new ctx key
  - apps/web-server/tests/test_pr_endgame_path_risk_floor.py  # same
  - apps/web-server/tests/test_merger.py                   # same, plus one sweep test
  - docs/docs/environment-reference.md                     # one row
  - intent/2026-12-05-2277-scope-check-report.md
  - spec/2026-12-05-2277-scope-check-report.md
  - plan/2026-12-05-2277-scope-check-report.md
dependencies: []
---

# Plan: report when a build changes files or dependencies its plan does not declare

AIFactory#2277, first slice. Port Factory's declared-scope check (Factory#3950) and run it in
report mode before a pull request is opened. Nothing halts by default.

Paths below are relative to the repo root. Factory's source is read from
`/mnt/code/Source-home/GitHub/Factory` at commit `f5cc6b6` (read only; never edit it).

## Approved decisions

1. **When:** once, before the PR is created, over the whole diff `origin/<base>...<work ref>`.
   Not per subtask.
2. **Declared scope:** the union of every subtask's `files_to_create` and `files_to_modify` in
   `implementation_plan.json`, plus `files:` and deviation `files:` of the task's `plan/<slug>.md`
   when one is readable. `dependencies:` come only from `plan/<slug>.md`. No file entry anywhere
   means not checked.
3. **Dependency rule:** applied only when a `plan/<slug>.md` was read. Otherwise recorded as
   `dependencies_checked: false`.
4. **Which plan copy:** `git show <provenance.approved_head_sha>:<plan path>` when the task has a
   40-hex `approved_head_sha` (`plan_ref: "approved"`), otherwise at the work ref
   (`plan_ref: "head"`), otherwise none (`plan_ref: "none"`).
5. **Policy:** env `AIFACTORY_SCOPE_POLICY`, `report` (default) or `block`. Unset, empty or
   unknown means `report`. No `off`.
6. **Report mode:** findings are recorded in `task_metadata.json` under `scopeCheck`, counted in
   one log line, and listed in the PR body. The build and the PR are otherwise untouched. A check
   that could not run is recorded as `measured: false`.
7. **Block mode:** withholds the PR (`out_of_scope`) when there are findings, or when a scope is
   declared and the diff could not be measured. It does not fail the task and does not hand back
   to the planner. Adopted PRs (already open) are only recorded.
8. **Not in this change:** frontend, PFactory signing or contract, per-subtask enforcement,
   flipping the default, handing back to the planner, allow-lists for build bookkeeping files.

## Steps

1. `apps/backend/artifact_scope.py` (new) and `tests/test_artifact_scope.py` (new): the port.
   → verify by `apps/backend/.venv/bin/pytest tests/test_artifact_scope.py -q` (all pass) and
   `ruff check apps/backend/artifact_scope.py tests/test_artifact_scope.py && ruff format --check apps/backend/artifact_scope.py tests/test_artifact_scope.py`
   Deps: none
   Traps: see "Step 1 detail". Format at this repo's line length (88), not Factory's 100. Do not
   add the file to the vendored-file excludes in `ruff.toml`: it is a port, not a vendored copy.

2. `apps/web-server/server/services/scope_check.py` (new) and
   `apps/web-server/tests/test_scope_check.py` (new): `check()` and `scope_note()`.
   → verify by `apps/backend/.venv/bin/pytest apps/web-server/tests/test_scope_check.py -q`
   Deps: 1
   Traps: see "Step 2 detail". Must not import `pr_endgame` (circular). Must never raise.

3. `apps/web-server/server/services/pr_endgame.py`: split `_artifact_lines` (lines 1912-1931),
   call `scope_check.check` in `gather_pr_context` (after line 2110-2112, return dict at 2113-2124),
   add the `scope_check` keyword and the pre-`create_pr` handling in `run_pr_endgame` (signature at
   2346-2370, body at 2529-2539). Tests go in `apps/web-server/tests/test_scope_check.py`.
   → verify by `apps/backend/.venv/bin/pytest apps/web-server/tests/test_scope_check.py apps/web-server/tests/test_pr_endgame.py apps/web-server/tests/test_pr_endgame_path_risk_floor.py apps/web-server/tests/test_pr_endgame_review_tier.py apps/web-server/tests/test_pr_endgame_merge_gate.py -q`
   Deps: 2
   Traps: see "Step 3 detail". Line numbers are for `origin/dev` at `34e19b4b`; other teams edit
   this file in the same wave, so locate by the quoted code, not by number.

4. `apps/web-server/server/services/completion_orchestration.py:662` and
   `apps/web-server/server/services/merger.py:413-430`: pass the result on.
   → verify by `apps/backend/.venv/bin/pytest apps/web-server/tests/test_merger.py apps/web-server/tests/test_scope_check.py -q`
   Deps: 3
   Traps: see "Step 4 detail".

5. `docs/docs/environment-reference.md`: add one row directly under the `AIFACTORY_BASELINE_DRIFT`
   row (line 624).
   → verify by `grep -c AIFACTORY_SCOPE_POLICY docs/docs/environment-reference.md` printing `1`
   Deps: none
   Traps: keep the five-column table shape of the neighbouring rows.

### Step 1 detail

Copy `scripts/artifact_scope.py` from Factory (206 lines) and change only this:

- Replace the `from check_artifact_approvals import (...)` block with inlined copies from
  Factory's `scripts/check_artifact_approvals.py`. Exactly these, nothing else from that file:
  `STAGES` (line 61), `_DEVIATION_LEVEL` (65), `_FENCE`, `_ATX`, `_SETEXT`, `_NOT_TEXT` (68-76),
  `UnreadableError` (78-79), `Finding` (92-99), `split_frontmatter` (102-107), `strip_comment`
  (115-117), `_next_fence`, `_is_text`, `_heading`, `_next_comment` (138-171), `_scan` (174-208),
  `deviation_lines` (215-221). Do not port `Artifact`, `parse`, `digest`, `_without_deviations`,
  `_KEY`, `_NAME`, the approval rules or the CLI.
- Module docstring: keep Factory's text, add one paragraph saying this is a port of Factory#3950
  for AIFactory#2277, which helpers are inlined, and that AIFactory has no approval digest, so
  nothing here proves a plan was approved.
- Refactor: move the body of `scope_findings` after `parse_scope` into

  ```python
  def findings_for_scope(
      scope: Scope,
      changed: Iterable[str],
      diffs: Mapping[str, str],
      head: Path,
      slug: str,
      *,
      check_dependencies: bool = True,
  ) -> list[Finding]:
  ```

  It returns `[]` when `scope.files is None`. The `undeclared-dependency` list is built only when
  `check_dependencies` is true (so `dependency_paths` is not called, and a missing workflow diff
  cannot raise, when it is false). `scope_findings(plan_text, changed, diffs, head, slug)` keeps
  its signature and returns `findings_for_scope(parse_scope(plan_text), changed, diffs, head, slug)`.
- Add, in a section headed `# AIFactory additions (#2277)`:

  ```python
  def declared_scope(implementation_plan: object, plan_text: str | None) -> Scope:
  ```

  Subtask entries: for every dict in `implementation_plan.get("phases") or []`, for every dict in
  its `"subtasks"`, every `str` in `files_to_create` then `files_to_modify` (skip anything that is
  not a dict, list or str; a non-dict `implementation_plan` gives no entries). Plan part:
  `parse_scope(plan_text)` when `plan_text` is not `None`, else `Scope(None, (), ())`. Result:
  `files` is `None` when there are no subtask entries and the plan part's `files` is `None`;
  otherwise the valid subtask entries followed by the plan part's files (or nothing), duplicates
  removed in first-seen order. `dependencies` is the plan part's. `errors` is the invalid subtask
  entries followed by the plan part's errors. Do not normalise entries. Let `UnreadableError`
  from `parse_scope` propagate: the caller decides.

  ```python
  _SCOPE_POLICY_ENV = "AIFACTORY_SCOPE_POLICY"
  _SCOPE_POLICIES = frozenset({"report", "block"})
  _DEFAULT_SCOPE_POLICY = "report"

  def scope_policy(env: Mapping[str, str] | None = None) -> str:
      source = os.environ if env is None else env
      raw = (source.get(_SCOPE_POLICY_ENV) or "").strip().lower()
      return raw if raw in _SCOPE_POLICIES else _DEFAULT_SCOPE_POLICY
  ```

  This is the shape of `drift_policy()` at `apps/backend/trusted_plan.py:645`.

Tests, `tests/test_artifact_scope.py`: copy Factory's `tests/test_artifact_scope.py` (172 lines).
`tests/conftest.py:92` already puts `apps/backend` on `sys.path`, so `import artifact_scope as
scope` works. Changes:

- Drop `import check_artifact_approvals as approvals`. Use `scope.STAGES` in
  `test_own_artifacts_and_changelog_pass`.
- Drop `test_fenced_heading_does_not_hide_text_from_the_digest`: it tests `digest`, which is not
  ported. Every other case stays, unchanged.
- Add:
  - scope union: a plan dict with two phases whose subtasks list `a.py`, `b.py`, `a.py` again, a
    non-string entry and a non-dict subtask, with `plan_text=None` → `Scope(("a.py", "b.py"), (), ())`.
  - union plus plan text: subtask `a.py`, plan text declaring `files: [c.py]` block-style and
    `dependencies: uv.lock` → files `("a.py", "c.py")`, dependencies `("uv.lock",)`.
  - nothing declared: `declared_scope({}, None).files is None`, and
    `declared_scope({"phases": [{"subtasks": [{"files_to_modify": []}]}]}, None).files is None`.
  - invalid subtask entry: `./a.py` and `src/` land in `errors`, not in `files`, and give
    `bad-scope-entry` findings through `findings_for_scope`.
  - `check_dependencies=False`: scope with files `("uv.lock",)`, changed `uv.lock` and a workflow
    path with no diff supplied → `[]` and no `KeyError`.
  - policy, parametrized: `{}`, `{"AIFACTORY_SCOPE_POLICY": ""}`, `"blok"`, `"off"`, `" Report "`
    → `report`; `"block"`, `" BLOCK "` → `block`. Pass `env=` explicitly; do not touch
    `os.environ`.

### Step 2 detail

`apps/web-server/server/services/scope_check.py`. Imports: `json`, `logging`, `re`,
`collections.abc.Callable/Mapping`, `pathlib.Path`, `factory_common.logsafe.sanitize_log`, then
`import server.utils.subprocess_env  # noqa: F401` (it puts `apps/backend` on `sys.path`, as
`pr_endgame.py:38-48` relies on), an `# isort: split` line, then `import artifact_scope`. Import
`cli.workspace_commands._discover_pushed_ref` lazily inside `check`, inside the `try`, as
`apply_path_risk_floor` does at `pr_endgame.py:270-273`. The runner is typed
`Callable[[list[str], "str | None"], Any]` here (do not import `Runner` from `pr_endgame`); it
returns an object with `.ok`, `.out`, `.err`, and `_default_runner` has already stripped `.out`.

```python
def check(
    project_path: Path,
    spec_dir: Path,
    spec_id: str,
    base: str,
    worktree: Path,
    *,
    plan_path: str | None,
    approved_head: object,
    runner: Callable[..., Any],
) -> dict[str, Any]:
```

Behaviour, in order. The whole body is inside `try/except Exception` (`# noqa: BLE001`, with the
reason "report-only measurement must never break the endgame"); the handler logs at debug with
`exc_info=True` and falls through to recording the result built so far.

1. `result = {"policy": artifact_scope.scope_policy(), "declared": False, "measured": False,
   "dependencies_checked": False, "plan_ref": "none", "blocked": False, "findings": []}`.
2. `plan = json.loads((spec_dir / "implementation_plan.json").read_text())`; on `OSError` or
   `ValueError` use `{}`.
3. `work_ref = _discover_pushed_ref(project_path, spec_id)`; `cwd = project_path if work_ref else
   worktree`; `head = work_ref or "HEAD"`.
4. Plan text: only when `plan_path` is a non-empty string. `ref = approved_head` when
   `isinstance(approved_head, str) and re.fullmatch(r"[0-9a-fA-F]{40}", approved_head)`, else
   `head`. Run `["git", "show", f"{ref}:{plan_path}"]` in `cwd`. When it succeeds, try
   `declared_scope(plan, text)`; on `artifact_scope.UnreadableError` treat the text as absent.
   Set `plan_ref` to `"approved"` or `"head"` only when the text was used. `plan_path` is already
   validated by the caller (`_ARTIFACT_PATH`), and `ref` is a 40-hex string or a ref name git
   itself printed, so neither can start with `-`.
5. `scope = declared_scope(plan, text_or_None)`. If `scope.files is None`: go to step 9.
   Otherwise `declared = True`, `dependencies_checked = text is not None`.
6. `rng = f"origin/{base}...{head}"`. Run
   `["git", "diff", "--no-ext-diff", "--no-textconv", "--name-status", "-M", "-z", rng]`. Not ok:
   go to step 8 with `measured` still false. `changed = artifact_scope.changed_paths(out)`.
7. Only when `dependencies_checked`: for each changed path starting with `.github/workflows/` or
   `.github/actions/`, run `["git", "diff", "--no-ext-diff", "--no-textconv", rng, "--", path]`;
   not ok: go to step 8 with `measured` false. Then
   `found = artifact_scope.findings_for_scope(scope, changed, diffs, Path(cwd), slug,
   check_dependencies=dependencies_checked)` with `slug = Path(plan_path).stem if plan_path else
   spec_id`; `measured = True`; `findings = [{"rule": f.rule, "path": f.path} for f in found]`.
8. `blocked = policy == "block" and declared and (bool(findings) or not measured)`.
9. Record and log (also reached from the `except`): read `spec_dir / "task_metadata.json"`; when
   it parses to a dict, set `meta["scopeCheck"] = result` and write it back with
   `json.dumps(meta, indent=2)`; ignore `OSError`/`ValueError` (same shape as
   `_record_path_risk_floor`, `pr_endgame.py:368-380`). Do not create the file when it is missing.
   Then one `logger.info("[scope-check] %s: policy=%s declared=%s measured=%s out-of-plan=%d
   undeclared-dependency=%d bad-scope-entry=%d", sanitize_log(spec_id), ...)`. Policy is one of two
   literals. No path and no finding text goes to the log.
10. Return `result`.

```python
def scope_note(result: Mapping[str, object] | None) -> str:
```

Returns `""` when `result` is not a mapping or has no findings. Otherwise:

```
**Scope check (report)**
The build changed paths its plan does not declare (AIFactory#2277). Not blocking.
- out-of-plan: `src/other.py`
… and 3 more
```

The second line ends with `Blocking.` when `result["blocked"]` is true. At most 50 finding lines.
Each path is cleaned with `re.sub(r"[`\x00-\x1f\x7f]", "", path)[:300]`; the rule is printed only
when it is one of the three known rule names, else `finding`. The policy word is printed only when
it is `report` or `block`.

Tests, `apps/web-server/tests/test_scope_check.py`. Use the `sys.path` preamble of
`apps/web-server/tests/test_pr_endgame_path_risk_floor.py:23-27`. Use a fake runner that returns
`pe.CmdResult` by matching on `argv` (`"show"`, `"--name-status"`, `"--"`), and
`monkeypatch.setattr(workspace_commands, "_discover_pushed_ref", lambda *_: None)`. Write
`implementation_plan.json` and `task_metadata.json` (`{}`) into `tmp_path`. Cases:

- report, finding: subtasks declare `src/app.py`; diff output `"M\0src/app.py\0A\0src/other.py\0"`
  → `findings == [{"rule": "out-of-plan", "path": "src/other.py"}]`, `blocked is False`,
  `measured is True`, `dependencies_checked is False`, and `task_metadata.json` now has the same
  dict under `scopeCheck`.
- no scope declared: no `implementation_plan.json` → `declared is False`, and the fake runner
  asserts it was never called with `diff`.
- diff fails: runner returns rc 1 → `measured is False`, `findings == []`, `blocked is False`
  under `report`; with `monkeypatch.setenv("AIFACTORY_SCOPE_POLICY", "block")` → `blocked is True`.
- block with finding → `blocked is True`.
- plan text: `plan_path="plan/2026-01-01-1-demo.md"`, `approved_head="a" * 40`; the runner
  asserts the `show` argument is `"aaaa…:plan/2026-01-01-1-demo.md"` and returns a plan declaring
  `files: - extra.py` and `dependencies:` empty; changed `extra.py`, `uv.lock` →
  one `undeclared-dependency` for `uv.lock` and one `out-of-plan` for `uv.lock`,
  `plan_ref == "approved"`, `dependencies_checked is True`.
- plan text without frontmatter → `plan_ref == "none"`, subtask scope still checked.
- runner raises `RuntimeError` → no exception, `measured is False`.
- `scope_note`: empty for `None` and for no findings; a path ``a`b\nc.py`` is printed as
  `` `abc.py` ``; 60 findings give 50 lines and `… and 10 more`.

### Step 3 detail

In `apps/web-server/server/services/pr_endgame.py`:

- Import: add `scope_check` to `from server.services import github_app, project_settings_store`
  (line 35), keeping the list sorted.
- `_artifact_lines` (1912-1931): extract the validation into
  `_artifact_paths(prov: object) -> dict[str, str]` returning `{stage: path}` for the first valid
  item of each stage, in `("intent", "spec", "plan")` order, with the same three conditions as
  today. `_artifact_lines` becomes
  ``[f"- {stage}: `{path}`" for stage, path in _artifact_paths(prov).items()]``. The existing
  tests at `apps/web-server/tests/test_pr_endgame.py:884-960` must pass unchanged.
- `gather_pr_context`: `prov` is assigned only inside the `try` at 2071-2082. Add
  `prov: object = None` just before `repo = ""` (line 2070). After the `apply_path_risk_floor`
  call (2110-2112) add:

  ```python
  scope = scope_check.check(
      project_path,
      spec_dir,
      spec_id,
      base,
      worktree,
      plan_path=_artifact_paths(prov).get("plan"),
      approved_head=prov.get("approved_head_sha") if isinstance(prov, dict) else None,
      runner=runner,
  )
  ```

  and add `"scope_check": scope,` to the returned dict.
- `run_pr_endgame`: add `scope_check_result: Mapping[str, object] | None = None,` after
  `review_tier_floor` (2359). The name differs from the module so the module is not shadowed.
  After the `if review_tier_floor:` block (2531-2538) and before `try:` (2539) add:

  ```python
  if scope_check_result and scope_check_result.get("blocked") is True:
      logger.info(
          "[pr-endgame] %s: PR withheld, scope policy is block", sanitize_log(spec_id)
      )
      return {"ok": False, "reason": "out_of_scope"}
  note = scope_check.scope_note(scope_check_result)
  if note:
      body = f"{body}\n\n{note}"
  ```

  Do not touch the adopted-PR branch above it.

Tests, appended to `apps/web-server/tests/test_scope_check.py`:

- `gather_pr_context` returns a `scope_check` key: build the spec dir the way `_spec` does in
  `test_pr_endgame_path_risk_floor.py:47-67`, stub `_get_changed_files_from_git` and
  `_discover_pushed_ref`, and assert `ctx["scope_check"]["declared"] is False` for a task with no
  `implementation_plan.json`.
- `run_pr_endgame` in report mode with one finding: `background=False`, a fake runner that
  records `gh pr create` and returns `https://github.com/o/r/pull/7`; assert the `--body`
  argument contains `**Scope check (report)**` and that the result is not `out_of_scope`. Follow
  an existing `run_pr_endgame` test in `test_pr_endgame.py` for the fixture (search for
  `await pe.run_pr_endgame(` or `asyncio.run(pe.run_pr_endgame(`) and stop the flow as that test
  does.
- `run_pr_endgame` with `{"blocked": True, ...}`: result is
  `{"ok": False, "reason": "out_of_scope"}` and the runner never saw `gh pr create`.

Trap: existing tests call `gather_pr_context` with fake runners that answer rc 1 for unknown
commands and spec dirs without `implementation_plan.json`; for those the check stops at
"not declared" and only adds `scopeCheck` to an existing `task_metadata.json`. If an existing test
compares the whole `ctx` dict or the whole metadata file, extend the expected value; do not
weaken the check to make it pass, and list the test under `## Deviations`.

### Step 4 detail

- `completion_orchestration.py`: after `review_tier_floor=ctx.get("review_tier_floor"),` (line
  662) add `scope_check_result=ctx.get("scope_check"),`.
- `merger.py`: after the gate check at 413-415 (`if gate_reason is not None: raise
  _SkipTask(gate_reason)`) and before `if dry_run:` (417) add

  ```python
  scope = ctx.get("scope_check")
  if isinstance(scope, dict) and scope.get("blocked") is True:
      raise _SkipTask("out_of_scope")
  ```

  and after `title, body = honest_pr_title_and_body(...)` (426-428) add

  ```python
  note = scope_check.scope_note(scope)
  if note:
      body = f"{body}\n\n{note}"
  ```

  with `from server.services import scope_check` next to the module's other `server.services`
  imports.
- One test in `apps/web-server/tests/test_merger.py`, modelled on the nearest existing test that
  reaches `pe.create_pr` with a patched `gather_pr_context`: a ctx with
  `scope_check={"blocked": True, "findings": [...]}` gives a skipped outcome with reason
  `out_of_scope` and `create_pr` is not called.

## Post-merge

1. Nothing to deploy by hand and no setting to add: the default is `report`. After the next
   AIFactory release, read `scopeCheck` from the `task_metadata.json` of finished tasks and count
   declared, measured and findings per rule. That count is the input to the follow-up decision on
   `block` (owner).
2. Open follow-up issues (owner or manager): what a halt does (hand back to the planner with a
   deviation), whether a plan read at the build's head may count, and an allow-list if build
   bookkeeping files show up as `out-of-plan`.

## Tests

```
apps/backend/.venv/bin/pytest tests/test_artifact_scope.py -q
apps/backend/.venv/bin/pytest apps/web-server/tests/test_scope_check.py \
  apps/web-server/tests/test_pr_endgame.py apps/web-server/tests/test_pr_endgame_path_risk_floor.py \
  apps/web-server/tests/test_pr_endgame_review_tier.py apps/web-server/tests/test_pr_endgame_merge_gate.py \
  apps/web-server/tests/test_merger.py -q
ruff check apps/backend/artifact_scope.py apps/web-server/server/services/scope_check.py \
  apps/web-server/server/services/pr_endgame.py apps/web-server/server/services/merger.py \
  tests/test_artifact_scope.py apps/web-server/tests/test_scope_check.py
ruff format --check <the same files>
```

All pass, no new warnings. In the worktree, `apps/backend/.venv` is a symlink to the main clone's
(`ln -sfn /mnt/code/Source-home/GitHub/AIFactory/apps/backend/.venv apps/backend/.venv`); never
commit it and never skip hooks.

## Rollback

Revert the merge commit. There is no migration and no stored state other than the extra
`scopeCheck` key in `task_metadata.json`, which nothing else reads. To stop a mistaken `block`
without a release, unset `AIFACTORY_SCOPE_POLICY`.

## Draft review

Pending.

## Deviations

None yet.

## Evidence

None yet.

## Review triage

None yet.
