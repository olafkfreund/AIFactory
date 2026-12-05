---
status: draft
issue: 2277
spec: spec/2026-12-05-2277-scope-check-report.md
coders:        # this wave is Fable-only: every step goes to a Claude worker of the 2277 team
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
reviewers:
  - codex          # plan review before approval (managed policy: plan has standard steps)
  - codex (diff)   # diff review after the last step; a provider other than the implementer
files:
  - apps/backend/artifact_scope.py                         # new: the port
  - tests/test_artifact_scope.py                           # new: ported and new tests
  - apps/web-server/server/services/scope_check.py         # new: git + record wrapper
  - apps/web-server/tests/test_scope_check.py              # new
  - apps/web-server/server/services/pr_endgame.py          # run_scope_check, run_pr_endgame, _artifact_lines
  - apps/web-server/server/services/merger.py              # measure, block skip and body note
  - apps/web-server/tests/test_pr_endgame.py               # only if an existing assertion needs the new metadata key
  - apps/web-server/tests/test_merger.py                   # sweep tests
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

1. **When and what:** once per PR, just before it is created, over the whole diff
   `origin/<base>...<head>`, where `<head>` is the commit `create_pr` is about to push (the
   resolved `expected_head` SHA, or `refs/heads/<branch>` when there is none). Not per subtask,
   not in `gather_pr_context`, not on a dry run, not when the PR is already open.
2. **Declared scope:** the union of every subtask's `files_to_create` and `files_to_modify` in
   `implementation_plan.json`, plus `files:` and deviation `files:` of the task's `plan/<slug>.md`
   when one is readable. `dependencies:` come only from `plan/<slug>.md`. No file entry anywhere
   means not checked.
3. **Dependency rule:** applied only when a `plan/<slug>.md` was read. Otherwise recorded as
   `dependencies_checked: false`.
4. **Which plan copy:** `git show <provenance.approved_head_sha>:<plan path>` when the task has a
   40-hex `approved_head_sha` (`plan_ref: "approved"`), otherwise at the measured head
   (`plan_ref: "head"`), otherwise none (`plan_ref: "none"`).
5. **Policy:** env `AIFACTORY_SCOPE_POLICY`, `report` (default) or `block`. Unset, empty or
   unknown means `report`. No `off`.
6. **Report mode:** findings are recorded, with the measured head, in `task_metadata.json` under
   `scopeCheck` (atomic write), counted in one log line, and listed in the PR body. The build and the PR are otherwise untouched. A check
   that could not run is recorded as `measured: false`.
7. **Block mode:** withholds the PR (`{"ok": False, "reason": "out_of_scope", "findings": <n>}`
   from the endgame, a skipped `out_of_scope` from the merger) when there are findings, or when a
   scope is declared and the diff could not be measured for any reason, a raised error included. It does not fail the task and does not hand back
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
   `blocked` is computed after the exception handler, never inside the guarded block.

3. `apps/web-server/server/services/pr_endgame.py`: split `_artifact_lines` (lines 1912-1931),
   add `run_scope_check`, and call it in `run_pr_endgame` (signature at 2346-2370, adopted branch
   at 2498, body at 2529-2539). `gather_pr_context` is not changed. Tests go in
   `apps/web-server/tests/test_scope_check.py`.
   → verify by `apps/backend/.venv/bin/pytest apps/web-server/tests/test_scope_check.py apps/web-server/tests/test_pr_endgame.py apps/web-server/tests/test_pr_endgame_path_risk_floor.py apps/web-server/tests/test_pr_endgame_review_tier.py apps/web-server/tests/test_pr_endgame_merge_gate.py -q`
   Deps: 2
   Traps: see "Step 3 detail". Line numbers are for `origin/dev` at `34e19b4b`; other teams edit
   this file in the same wave, so locate by the quoted code, not by number.

4. `apps/web-server/server/services/merger.py:412-430`: measure, skip when blocked, add the note.
   Tests in `apps/web-server/tests/test_merger.py`.
   → verify by `apps/backend/.venv/bin/pytest apps/web-server/tests/test_merger.py apps/web-server/tests/test_scope_check.py -q`
   Deps: 3
   Traps: see "Step 4 detail". The call goes after the `dry_run` return, so a dry run writes
   nothing.

5. `docs/docs/environment-reference.md`: add one row directly under the `AIFACTORY_BASELINE_DRIFT`
   row (line 624), in that table's four columns (`Variable | Default | Required | Purpose`):
   default `` `report` ``, required `no`, purpose naming both values, the fallback for an unknown
   value, what `block` does, and `apps/backend/artifact_scope.py`.
   → verify by `grep -cE '^\| `AIFACTORY_SCOPE_POLICY` \| `report` \| no \| .*`block`.* \|$' docs/docs/environment-reference.md` printing `1`
   Deps: none
   Traps: four columns, not five. Do not describe `block` as the recommended setting.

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
  - `check_dependencies=False`: scope with files `("uv.lock", ".github/workflows/ci.yml")`, both
    paths changed, `diffs={}` → `[]` and no `KeyError`. With the default
    `check_dependencies=True` the same call raises `KeyError`.
  - policy, parametrized: `{}`, `{"AIFACTORY_SCOPE_POLICY": ""}`, `"blok"`, `"off"`, `" Report "`
    → `report`; `"block"`, `" BLOCK "` → `block`. Pass `env=` explicitly; do not touch
    `os.environ`.

### Step 2 detail

`apps/web-server/server/services/scope_check.py`. Imports: `json`, `logging`, `re`,
`collections.abc.Callable/Mapping`, `pathlib.Path`, `typing.Any`,
`factory_common.logsafe.sanitize_log`, then `import server.utils.subprocess_env  # noqa: F401`
(it puts `apps/backend` on `sys.path`, as `pr_endgame.py:38-48` relies on), an `# isort: split`
line, then `import artifact_scope` and `from core.file_utils import write_json_atomic` (already
used this way in `apps/web-server/server/services/question_guards.py:8`). The runner is typed
`Callable[..., Any]` here (do not import `Runner` from `pr_endgame`); it returns an object with
`.ok`, `.out`, `.err`, and `_default_runner` has already stripped `.out`. The production runner
can raise (`subprocess.TimeoutExpired`, `UnicodeDecodeError`).

```python
def check(
    spec_dir: Path,
    spec_id: str,
    base: str,
    worktree: Path,
    head: str,
    *,
    plan_path: str | None,
    approved_head: object,
    runner: Callable[..., Any],
) -> dict[str, Any]:
```

`head` is the commit or ref the caller is about to publish. The function does no ref discovery.
All git commands run with `cwd=str(worktree)`.

Structure (this order matters):

```python
result = {"policy": artifact_scope.scope_policy(), "head": head, "declared": False,
          "measured": False, "dependencies_checked": False, "plan_ref": "none",
          "blocked": False, "findings": []}
try:
    _measure(result, ...)          # steps 1-5 below; mutates result as it goes
except Exception:  # noqa: BLE001 - a report-only measurement must never break the endgame
    result["measured"] = False
    result["findings"] = []
    logger.debug("[scope-check] measurement failed", exc_info=True)
result["blocked"] = (
    result["policy"] == "block"
    and result["declared"]
    and (bool(result["findings"]) or not result["measured"])
)
_record(spec_dir, result)          # step 6
# step 7: the log line
return result
```

1. `plan = json.loads((spec_dir / "implementation_plan.json").read_text())`; on `OSError` or
   `ValueError` use `{}`.
2. Plan text: only when `plan_path` is a non-empty string. `ref = approved_head` when
   `isinstance(approved_head, str) and re.fullmatch(r"[0-9a-fA-F]{40}", approved_head)`, else
   `head`. Run `["git", "show", f"{ref}:{plan_path}"]`. When it succeeds, try
   `declared_scope(plan, text)`; on `artifact_scope.UnreadableError` treat the text as absent.
   Set `plan_ref` to `"approved"` or `"head"` only when the text was used. `plan_path` is already
   validated by the caller (`_ARTIFACT_PATH`).
3. `scope = declared_scope(plan, text_or_None)`. If `scope.files is None`: return from `_measure`
   (`declared` stays false). Otherwise set `declared = True` at once (before any diff, so an error
   after this point fails closed under `block`) and `dependencies_checked = text is not None`.
4. `rng = f"origin/{base}...{head}"`. Run
   `["git", "diff", "--no-ext-diff", "--no-textconv", "--name-status", "-M", "-z", rng]`. Not ok:
   return (`measured` stays false). `changed = artifact_scope.changed_paths(out)`.
5. Only when `dependencies_checked`: for each changed path starting with `.github/workflows/` or
   `.github/actions/`, run `["git", "diff", "--no-ext-diff", "--no-textconv", rng, "--", path]`;
   not ok: return. Then
   `found = artifact_scope.findings_for_scope(scope, changed, diffs, worktree, slug,
   check_dependencies=dependencies_checked)` with `slug = Path(plan_path).stem if plan_path else
   spec_id`; then `findings = [{"rule": f.rule, "path": f.path} for f in found]` and, last,
   `measured = True`.
6. `_record`: read `spec_dir / "task_metadata.json"`; when it parses to a dict, set
   `meta["scopeCheck"] = result` and write with `write_json_atomic(path, meta)`. Catch
   `OSError`/`ValueError`/`TypeError` and log at debug. Do not create the file when it is missing.
7. One `logger.info("[scope-check] %s: policy=%s declared=%s measured=%s blocked=%s out-of-plan=%d
   undeclared-dependency=%d bad-scope-entry=%d", sanitize_log(spec_id), ...)`. Policy is one of two
   literals. No path, no ref and no finding text goes to the log.

Trap for `head` and `base`: both callers pass a 40-hex SHA or `refs/heads/<branch>` with a branch
that passed `_safe_branch`, and a base that `create_pr` also checks with `_safe_branch`. `check`
still refuses to run git when `head` or `base` starts with `-` or contains whitespace or `..`:
that case is `declared`-as-computed, `measured: false`.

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
Each path is cleaned with ``re.sub(r"[`\x00-\x1f\x7f]", "", path)[:300]``; the rule is printed
only when it is one of the three known rule names, else `finding`. The policy word is printed only
when it is `report` or `block`.

Tests, `apps/web-server/tests/test_scope_check.py`. Use the `sys.path` preamble of
`apps/web-server/tests/test_pr_endgame_path_risk_floor.py:23-27`. Use a fake runner that returns
`pe.CmdResult` by matching on `argv` (`"show"`, `"--name-status"`, `"--"`) and records every
`argv`. Write `implementation_plan.json` and `task_metadata.json` (`{"keep": 1}`) into `tmp_path`.
Head in every case: `"b" * 40`. Cases:

- report, finding: subtasks declare `src/app.py`; diff output `"M\0src/app.py\0A\0src/other.py\0"`
  → `findings == [{"rule": "out-of-plan", "path": "src/other.py"}]`, `blocked is False`,
  `measured is True`, `dependencies_checked is False`, `head == "b" * 40`;
  `task_metadata.json` has the same dict under `scopeCheck` and still has `"keep": 1`.
- measures the given head (the stale-remote regression): the recorded `--name-status` argv ends
  with `"origin/dev...bbbb…"` and the runner was called with `cwd == str(worktree)`. No
  `for-each-ref` call and no `HEAD` in any argv.
- no scope declared: no `implementation_plan.json` → `declared is False`, and no recorded argv
  contains `diff`.
- diff fails (rc 1): `measured is False`, `findings == []`, `blocked is False` under `report`;
  with `monkeypatch.setenv("AIFACTORY_SCOPE_POLICY", "block")` → `blocked is True`.
- runner raises on the diff (`subprocess.TimeoutExpired`), both policies: no exception;
  `declared is True`, `measured is False`; `blocked is False` under `report` and `True` under
  `block`.
- block with finding → `blocked is True`.
- plan text: `plan_path="plan/2026-01-01-1-demo.md"`, `approved_head="a" * 40`; the runner
  asserts the `show` argument is `"aaaa…:plan/2026-01-01-1-demo.md"` and returns a plan declaring
  `files:` `- extra.py` and an empty `dependencies:`; changed `extra.py` and `uv.lock` → exactly
  `out-of-plan` for `uv.lock` and `undeclared-dependency` for `uv.lock`;
  `plan_ref == "approved"`, `dependencies_checked is True`.
- plan text without frontmatter → `plan_ref == "none"`, subtask scope still checked.
- no `task_metadata.json` → nothing is created.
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
- Add, next to `_artifact_paths`:

  ```python
  def run_scope_check(  # noqa: PLR0913 - one record per PR head
      spec_dir: Path,
      spec_id: str,
      base: str,
      worktree: Path,
      head: str,
      runner: Runner = _default_runner,
  ) -> dict[str, Any]:
      """Measure the declared-scope check (#2277) for the commit about to be published."""
      prov: object = None
      try:
          req = json.loads((spec_dir / "requirements.json").read_text())
          prov = req.get("provenance") if isinstance(req, dict) else None
      except (OSError, ValueError):
          pass
      return scope_check.check(
          spec_dir,
          spec_id,
          base,
          worktree,
          head,
          plan_path=_artifact_paths(prov).get("plan"),
          approved_head=prov.get("approved_head_sha") if isinstance(prov, dict) else None,
          runner=runner,
      )
  ```

  (Drop the `noqa` if ruff does not ask for it.)
- `run_pr_endgame`: no new parameter. After `owner, name = parts` (2496) and before
  `if adopted_pr:` (2498) add:

  ```python
  scope = await asyncio.to_thread(
      run_scope_check,
      spec_dir,
      spec_id,
      base,
      worktree,
      expected_head or f"refs/heads/{branch}",
      runner,
  )
  ```

  `expected_head or f"refs/heads/{branch}"` is exactly the source `create_pr` pushes
  (`pr_endgame.py:876`). The adopted branch below it is not changed: an adopted PR is recorded
  and never blocked. After the `if review_tier_floor:` block (2531-2538) and before `try:` (2539)
  add:

  ```python
  if scope["blocked"]:
      logger.info(
          "[pr-endgame] %s: PR withheld, scope policy is block", sanitize_log(spec_id)
      )
      return {
          "ok": False,
          "reason": "out_of_scope",
          "findings": len(scope["findings"]),
      }
  note = scope_check.scope_note(scope)
  if note:
      body = f"{body}\n\n{note}"
  ```

Tests, appended to `apps/web-server/tests/test_scope_check.py`. For the `run_pr_endgame` fixture
follow an existing test in `test_pr_endgame.py` (search for `pe.run_pr_endgame(`), with
`background=False`, and stop the flow the way that test does. Monkeypatch
`pe.scope_check.check` or supply runner answers, whichever the copied fixture makes simpler:

- report mode with one finding and `expected_head="b" * 40`: the runner saw `gh pr create`, its
  `--body` argument contains `**Scope check (report)**`, the result reason is not `out_of_scope`,
  and the check received `head == "b" * 40`.
- `expected_head=None`, branch `aifactory/001-x`: the check received
  `head == "refs/heads/aifactory/001-x"`.
- blocked: result is `{"ok": False, "reason": "out_of_scope", "findings": 1}` and the runner
  never saw `gh pr create`.
- adopted PR with a blocked result (fixture of `test_adopted_pr_ready_after_exact_head_verdict`,
  `test_pr_endgame.py:644`): the result is what that test gets today (not `out_of_scope`), and
  the runner never saw `gh pr create`.

Trap: existing `run_pr_endgame` tests use fake runners that do not know the new git commands and
spec dirs without `implementation_plan.json`; for those the check stops at "not declared" without
calling the runner for a diff, and writes `scopeCheck` only into an existing `task_metadata.json`.
If an existing test compares the whole metadata file or counts runner calls, extend the expected
value; do not weaken the check to make it pass, and list the test under `## Deviations`.

### Step 4 detail

In `apps/web-server/server/services/merger.py`, function containing lines 412-430. The head is
resolved at 412 (`head_sha = resolve_task_head(ctx["worktree"], branch, runner)`), the QA gate is
at 413-415, the `dry_run` return at 417-424, the body at 426-428.

- After the `if dry_run:` block and before `title, body = honest_pr_title_and_body(` add:

  ```python
  scope = pe.run_scope_check(
      spec_dir,
      spec_id,
      base,
      ctx["worktree"],
      head_sha or f"refs/heads/{branch}",
      runner,
  )
  if scope["blocked"]:
      raise _SkipTask("out_of_scope")
  ```

- After `title, body = honest_pr_title_and_body(...)` add:

  ```python
  note = scope_check.scope_note(scope)
  if note:
      body = f"{body}\n\n{note}"
  ```

  with `from server.services import scope_check` placed, sorted, among the imports at 42-51.

The merger returns `already_open` at 385-398, before this code, when the endgame has opened the
PR. So after a successful completion the merger pass does not measure again.

Tests in `apps/web-server/tests/test_merger.py`, modelled on the nearest existing test that
reaches `pe.create_pr` through `mg._process_spec(..., dry_run=False, runner=r)` (lines 382-437);
monkeypatch `pe.run_scope_check`:

- blocked result → outcome is skipped with reason `out_of_scope`; `create_pr` not called.
- report result with one finding → the body passed to `create_pr` contains
  `**Scope check (report)**`.
- `dry_run=True` → `pe.run_scope_check` is not called (the stub raises if called).
- existing open PR (`already_open`) → `pe.run_scope_check` is not called.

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
  tests/test_artifact_scope.py apps/web-server/tests/test_scope_check.py \
  apps/web-server/tests/test_merger.py
ruff format --check <the same files>
```

Expected: all pass, no new warnings (not run at plan time: the files do not exist yet). In the worktree, `apps/backend/.venv` is a symlink to the main clone's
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
