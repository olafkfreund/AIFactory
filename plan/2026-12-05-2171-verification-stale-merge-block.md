---
status: draft
issue: 2171
spec: spec/2026-12-05-2171-verification-stale-merge-block.md
coders:
  1: claude # wave rule: Fable-only; independent, passes its own check alone
  2: claude # wave rule: Fable-only; heavy gate change
  3: claude # wave rule: Fable-only
  4: claude # wave rule: Fable-only; independent of step 3
tiers:
  1: "standard — small fail-closed reader with a unit test"
  2: "heavy — loosens the merge gate by one case (identical-tree pass reuse); a security control"
  3: "standard — reason plumbing and one fixed evidence line, with regression tests"
  4: "standard — manual merge only tightens; 409 test"
reviewers:
  - codex (plan) # default plan reviewer; a step is heavy
  - codex (diff) # another provider than the implementer
files:
  - apps/backend/pfactory/tfactory_client.py
  - apps/backend/pfactory/test_tfactory_verdict.py
  - apps/web-server/server/services/pr_endgame.py
  - apps/web-server/server/services/approval.py
  - apps/web-server/server/routes/worktree_merge.py
  - apps/web-server/tests/test_pr_endgame_merge_gate.py
  - apps/web-server/tests/test_pr_verify_evidence.py
  - apps/web-server/tests/test_merge_trailers.py
  - apps/web-server/tests/test_merge_worktree_logger.py
  - plan/2026-12-05-2171-verification-stale-merge-block.md
dependencies: []
---

# Plan: Block a merge on stale TFactory verification, with a reason and a re-verify link

Issue olafkfreund/AIFactory#2171. Base `dev`, branch `fix/2171-verification-stale-merge-block`. Line numbers are from `origin/dev` at `34e19b4b`; other teams edit `pr_endgame.py` in this wave, so locate each hunk by the quoted anchor if the lines have moved.

## Approved decisions (copied from the spec)

- **D1** `tfactory_verified_sha(spec_dir, spec_id, *, getter=None) -> str | None` in `tfactory_client.py`: the task's `source_sha` only when the project is confirmed, the status is `triaged` and the value is 40 hex characters; otherwise `None`. `tfactory_verdict` is not changed. Callers derive "stale" as: a verified SHA exists and is not the commit being merged.
- **D2** `_same_tree(owner, repo, a, b, runner, cwd=None) -> bool` in `pr_endgame.py`, through `gh api /repos/{owner}/{repo}/git/commits/{sha} --jq .tree.sha`. True only when both answers are 40 hex characters and equal. The GitHub API, not local git, because under kubejob the control plane may not hold the commits.
- **D3** In the merge gate's `fetch()`: when the verdict is `None` and a verified SHA exists that is not the commit asked about, a `"pass"` at the verified SHA is reused if the trees are equal; otherwise the gate records `verified_sha`, `head_sha` (and `reverify`) in a caller-supplied `stale` dict and holds as today. A `"fail"` is never reused. Handback handling is not changed. Host CI, required checks and `--match-head-commit` still apply to the head.
- **D4** `watch_and_finish(gate_stale=...)` returns `reason: "verification_stale"` with `verified_sha`, `head_sha`, `reverify` instead of `merge_gate_timeout` when the gate was held and the dict is non-empty. `reverify` is `/api/tasks/{project_id}:{spec_id}/handoff-tfactory` (existing route `handoff_to_tfactory`, `apps/web-server/server/routes/execution.py:994`). No automatic re-handoff.
- **D5** One fixed line in `verify_evidence_block`, rendered only with two SHAs that match `_HEAD_SHA`: ``- Verification: stale (verified `<12 hex>`, head `<12 hex>`); hand the task to TFactory again to re-verify``. No task id, no TFactory text.
- **D6** Manual merge: `approval.verified_head(project_path, branch, spec_dir)` returns `(head, stale)`; `merge_pull_request(match_head=...)` adds `--match-head-commit`; `merge_worktree` refuses a stale head with a `success: False` body (HTTP 409 through the existing `@honest_status`) carrying `reason`, both SHAs and `reverify`. Tasks without a triaged TFactory task are unchanged and make no extra call. The manual path checks staleness only; it does not start requiring a pass.

Not changed: `services/handback_receipt_store.py`, any migration, `_finish_adopted_pr`'s reason, `POST /prs/{n}/merge`, the frontend, TFactory, CFactory, charts.

## Steps

1. `apps/backend/pfactory/tfactory_client.py`: add `tfactory_verified_sha` directly after `tfactory_verdict` (ends at line 1398, before `wants_auto_handoff`).

   ```python
   def tfactory_verified_sha(
       spec_dir: Path, spec_id: str, *, getter: Getter | None = None
   ) -> str | None:
       """The commit TFactory's triaged result is for, or None (#2171). Never raises."""
       try:
           task = tfactory_task(spec_dir, spec_id, getter=getter)
           status = task.get("status_json") if task else None
           sha = task.get("source_sha") if task else None
           if (
               isinstance(status, dict)
               and status.get("status") == "triaged"
               and isinstance(sha, str)
               and re.fullmatch(r"[0-9a-fA-F]{40}", sha)
           ):
               return sha
       except Exception:  # noqa: BLE001 - no trusted result is not a verified commit
           return None
       return None
   ```

   Use the module's existing `re` import if present; add `import re` only if it is not. In `apps/backend/pfactory/test_tfactory_verdict.py` add one parametrized test using the file's `_task(...)` helper and a `getter` returning `{TASK: ...}`: triaged with a 40-hex SHA returns it; `sha="abc"`, `sha=None`, `status="running"`, `project="other"` and a raising getter each return `None`.
   → verify by `PYTHONPATH=apps/backend apps/backend/.venv/bin/pytest apps/backend/pfactory/test_tfactory_verdict.py -q -o asyncio_mode=auto` (55 passed before; all pass after).
   Deps: none
   Traps: do not touch `tfactory_verdict` or its `# noqa: PLR0911`. The file's `_task` default SHA is `"abc"`, which is deliberately not valid here. Run from the repository root with `PYTHONPATH=apps/backend`; without it collection fails on `No module named 'providers'`.

2. `apps/web-server/server/services/pr_endgame.py`, the merge gate (heavy).

   a. Add `_same_tree` directly after `_pr_head` (line 1199-1208):

   ```python
   _TREE_SHA = re.compile(r"[0-9a-f]{40}")


   def _same_tree(  # noqa: PLR0913 - one read per commit, runner and cwd injected
       owner: str, repo: str, a: str, b: str, runner: Runner, cwd: str | None = None
   ) -> bool:
       """True only when commits ``a`` and ``b`` have the same git tree (#2171).

       Never raises; an unreadable commit is not the same tree.
       """
       try:
           trees = []
           for sha in (a, b):
               if not (isinstance(sha, str) and _HEAD_SHA.fullmatch(sha)):
                   return False
               res = runner(
                   ["gh", "api", f"/repos/{owner}/{repo}/git/commits/{sha}",
                    "--jq", ".tree.sha"],
                   cwd,
               )
               tree = res.out.strip().lower() if res.ok else ""
               if not _TREE_SHA.fullmatch(tree):
                   return False
               trees.append(tree)
           return trees[0] == trees[1]
       except Exception:  # noqa: BLE001 - fail closed
           return False
   ```

   `_HEAD_SHA` is defined at line 553, above this point.

   b. `_build_merge_gate` (line 2160): add keyword-only parameters `stale: dict[str, str] | None = None` and `reverify: str | None = None` after `verdict_only`. In `gate(head)` (line 2182), first statement: `if stale is not None: stale.clear()`.

   c. In `fetch()` (line 2185-2211), extend the import to `from pfactory.tfactory_client import tfactory_verdict, tfactory_verified_sha` and, directly after `verdict = tfactory_verdict(spec_dir, spec_id, head=verified, vote=vote)` and still inside the `try`, add:

   ```python
   source = (
       tfactory_verified_sha(spec_dir, spec_id) if verdict is None else None
   )
   if source and source != verified:
       reused: dict[str, Any] = {}
       # A pass covers an identical tree; a fail is never reused (#2171).
       if (
           _same_tree(owner, name, source, head, runner)
           and tfactory_verdict(spec_dir, spec_id, head=source, vote=reused)
           == "pass"
       ):
           verdict, verified = "pass", source
           vote.update(reused)
       elif stale is not None:
           stale.update(verified_sha=source, head_sha=head)
           if reverify:
               stale["reverify"] = reverify
   ```

   Tests in `apps/web-server/tests/test_pr_endgame_merge_gate.py`, built like `test_writeback_verdict_uses_base_while_ci_uses_head` (line 44: call `pe._build_merge_gate` directly, monkeypatch `pfactory.tfactory_client.tfactory_verdict`, `pe.host_ci_green`, `pe.required_checks_green`, `pe.merge_disposition` with the `disposition` fake that calls `kwargs["fetch_signals"]()` and returns `AUTO_MERGE_DISPOSITION` only when the fetched verdict is `"pass"`, `pe.merge_gate_signals`, `pe.write_verify_evidence`; also `wb.writeback_base` to return `None`, `pfactory.tfactory_client.tfactory_verified_sha` to return `"a" * 40`, and `pe._same_tree`). The verdict fake returns its configured value only for `head == "a" * 40`, else `None`. Gate head `"b" * 40`:
   - same tree + pass → `gate(head)` is true, `stale == {}`, the evidence fake saw `head="a" * 40`;
   - same tree + fail → false, `stale` has both SHAs and `reverify`;
   - different tree + pass → false, `stale` has both SHAs;
   - verdict `"pass"` at the head itself → true and `tfactory_verified_sha` is not called.
   Plus one direct `_same_tree` test with a fake runner: equal 40-hex trees → true; different trees, `rc=1`, empty output, a non-hex output and an invalid input SHA → false.
   → verify by `apps/backend/.venv/bin/pytest apps/web-server/tests/test_pr_endgame_merge_gate.py -q -o asyncio_mode=auto`. Red first: write the "same tree + pass" test before the code and record its failure for the Evidence section.
   Deps: 1
   Traps: the imports in `fetch()` are lazy on purpose (`ImportError` → verdict `None`); keep the new name in the same `from` statement so the tests' module-level monkeypatch is seen. Use a separate `reused` dict so a non-pass at the verified SHA does not write its votes into the evidence. Compare the tree of `head` (the commit that merges), not of `verified`. `stale.clear()` belongs in `gate()`, not `fetch()`: `merge_disposition` can return without fetching. `_with_receipt_veto` wraps the gate and may return false without calling it; then `stale` keeps its last value, which is acceptable because a handback hold reports through its own path only when the dict is empty at the first call, so do not rely on `stale` being empty after a veto. Existing tests pass a runner `lambda *_a: CmdResult(0, "", "")`; `_same_tree` must return false for it. Do not log anything fetched from TFactory.

3. `apps/web-server/server/services/pr_endgame.py`, reason and evidence.

   a. `verify_evidence_block` (line 586): add keyword-only `stale: Mapping[str, object] | None = None`. After the `lines = [...]` list (line 626-633), inside the `try`:

   ```python
   v, h = (stale or {}).get("verified_sha"), (stale or {}).get("head_sha")
   if (
       isinstance(v, str) and _HEAD_SHA.fullmatch(v)
       and isinstance(h, str) and _HEAD_SHA.fullmatch(h)
   ):
       lines.append(
           f"- Verification: stale (verified `{v[:12]}`, head `{h[:12]}`); "
           "hand the task to TFactory again to re-verify"
       )
   ```

   In the gate's evidence call (line 2236) pass `stale=stale`.

   b. `watch_and_finish` (line 1670): add `gate_stale: Mapping[str, str] | None = None` after `spec_dir` (line 1691). Replace the final return (line 1900-1909) so that, when `gate_held and gate_stale`, it returns `{"pr": pr, "verdict": "pending", "merged": False, "reason": "verification_stale", **gate_stale}`; otherwise the existing dict unchanged.

   c. `run_pr_endgame`: before `merge_gate = (` (line 2557) add `stale: dict[str, str] = {}`; pass `stale=stale, reverify=(f"/api/tasks/{project_id}:{spec_id}/handoff-tfactory" if project_id else None)` to that `_build_merge_gate` call (not the adopted-PR call at line 2506); pass `gate_stale=stale` to `watch_and_finish` (line 2594).

   Tests: in `test_pr_endgame_merge_gate.py`, one test built like `test_ci_green_watcher_checks_head_before_merge` (line 594: `_contracted(...)` spec, real `watch_and_finish` wrapped with `poll_interval=0, max_minutes=1`, `run_pr_endgame(... project_id="p1", background=False)`), with `_pr_head` → `"b" * 40`, `tfactory_verdict` fake as in step 2, `tfactory_verified_sha` → `"a" * 40`, `wb.writeback_base` → `None`, host CI and checks green:
   - `pe._same_tree` → false: `merge_pr` is not called, `result["merged"] is False`, `result["reason"] == "verification_stale"`, `result["verified_sha"] == "a" * 40`, `result["head_sha"] == "b" * 40`, `result["reverify"] == "/api/tasks/p1:001-x/handoff-tfactory"`;
   - `pe._same_tree` → true, verdict pass: `merge_pr` called once with `match_head == "b" * 40`, `result["merged"] is True`;
   - `pe._same_tree` → true, verdict fail: not merged.
   In `apps/web-server/tests/test_pr_verify_evidence.py` add one test: the line is present with two valid SHAs (12 characters each shown) and absent when either value is missing or is not hex (for example `"<script>"`).
   → verify by `apps/backend/.venv/bin/pytest apps/web-server/tests/test_pr_endgame_merge_gate.py apps/web-server/tests/test_pr_verify_evidence.py -q -o asyncio_mode=auto`.
   Deps: 2
   Traps: the existing parametrized test asserts `reason == "merge_gate_timeout"` when the gate holds for CI; it must still pass, which it does because `stale` stays empty there. `test_writeback_verdict_uses_base_while_ci_uses_head` replaces `verify_evidence_block` with a fake taking `head` and `**_kwargs`, so the new keyword is safe. `watch_and_finish` carries `# noqa: PLR0911, PLR0915`; add no new `return` statement, change the existing one. In background mode nobody reads the watcher's result, so the pull request evidence line is the operator-visible signal: do not drop 3a. The `_isolated_host` autouse fixture already stubs `qa_gate.check`.

4. Manual merge.

   a. `apps/web-server/server/services/approval.py`: add after `_open_pr` (line 126-129):

   ```python
   def verified_head(
       project_path: Path, branch: str, spec_dir: Path
   ) -> tuple[str | None, dict[str, str] | None]:
       """``(head, stale)`` for a manual merge of a TFactory-verified task (#2171).

       ``(None, None)``: no triaged TFactory result or no PR head; merge as before.
       ``(head, None)``: the head is the verified commit, TFactory's own test
       write-back on it, or a commit with the same tree.
       ``(head, {...})``: the head is another tree; refuse and re-verify.
       """
       try:
           from pfactory.tfactory_client import tfactory_verified_sha  # noqa: PLC0415

           from server.services import pr_endgame, tf_writeback  # noqa: PLC0415
       except ImportError:
           return None, None
       verified = tfactory_verified_sha(spec_dir, Path(spec_dir).name)
       found = find_pr(project_path, branch) if verified else None
       head = found[3] if found and found[1] == "OPEN" else None
       if not verified or not head:
           return None, None
       if head == verified or tf_writeback.writeback_base(spec_dir, head) == verified:
           return head, None
       repo = tf_writeback._github_repo(project_path)
       if repo and pr_endgame._same_tree(
           *repo, verified, head, pr_endgame._default_runner, str(project_path)
       ):
           return head, None
       return head, {"verified_sha": verified, "head_sha": head}
   ```

   `merge_pull_request` (line 132): add keyword `match_head: str | None = None`; after the `--body` lines (155-157) add `if match_head: argv += ["--match-head-commit", match_head]`.

   b. `apps/web-server/server/routes/worktree_merge.py`: extend the import at line 43 with `verified_head`. Replace the call at line 1942-1944 with:

   ```python
   head, stale = await asyncio.to_thread(
       verified_head, project_path, worktree_branch, spec_dir
   )
   if stale:
       return {
           "success": False,
           "error": (
               "TFactory verified a different commit than the pull request "
               "head; re-verify before merging"
           ),
           "reason": "verification_stale",
           **stale,
           "reverify": f"/api/tasks/{task_id}/handoff-tfactory",
       }
   pr_merged, pr_detail = await asyncio.to_thread(
       merge_pull_request,
       project_path,
       worktree_branch,
       spec_dir=spec_dir,
       match_head=head,
   )
   ```

   Tests: in `apps/web-server/tests/test_merge_trailers.py` one test that `merge_pull_request(..., match_head="b" * 40)` ends its argv with `["--match-head-commit", "b" * 40]` and that the existing `test_argv_unchanged_when_off` still passes. In the same file (it already imports `approval`), `verified_head` cases with `tfactory_verified_sha`, `approval.find_pr`, `tf_writeback.writeback_base`, `tf_writeback._github_repo` and `pr_endgame._same_tree` monkeypatched: no verified SHA → `(None, None)` and `find_pr` not called; head equals verified → `(head, None)`; write-back base equals verified → `(head, None)`; same tree → `(head, None)`; different tree → stale dict; PR state `MERGED` → `(None, None)`. In `apps/web-server/tests/test_merge_worktree_logger.py` one test reusing that file's repository setup: monkeypatch `worktree_merge.verified_head` to return `("b" * 40, {"verified_sha": "a" * 40, "head_sha": "b" * 40})` and `worktree_merge.merge_pull_request` to fail the test if called; assert a `JSONResponse` with status `REFUSED_STATUS` (409) whose body has `reason == "verification_stale"`, both SHAs and `reverify == "/api/tasks/proj-1:041-feat/handoff-tfactory"`.
   → verify by `apps/backend/.venv/bin/pytest apps/web-server/tests/test_merge_trailers.py apps/web-server/tests/test_merge_worktree_logger.py -q -o asyncio_mode=auto`.
   Deps: 1, 2 (uses `_same_tree`)
   Traps: `test_merge_trailers.py` patches `approval._open_pr`, so `merge_pull_request` must keep calling `_open_pr`. Monkeypatch the names on `worktree_merge` (it imports them with `from ... import`). `task_id` was validated earlier in the handler (`safe_spec_component`), and `reverify` only repeats the caller's own path parameter. `verified_head` runs in a worker thread: it does blocking HTTP and `gh`. The existing logger test runs the real handler with no TFactory configured and must stay green with no extra `gh` call: `tfactory_verified_sha` returns `None` before `find_pr`. Do not import `pr_endgame` at module top in `approval.py`.

After step 4, the manager runs the full check in `## Tests`, commits, and gets the Codex diff review.

## Post-merge

1. Nothing to deploy by hand: the change ships with the next AIFactory release through the normal pipeline. No chart, secret or gitops change.
2. Follow-up issues to open (not part of this change): a TFactory verification receipt with test-bundle, approved-plan and environment digests checked at merge; the CFactory "verification stale" card state reading the endgame reason; automatic re-handoff on stale; a staleness check for the admin `POST /prs/{n}/merge` route.

## Tests

From the repository root, with `apps/backend/.venv` present (in a worktree: `ln -sfn /mnt/code/Source-home/GitHub/AIFactory/apps/backend/.venv apps/backend/.venv`):

```bash
PYTHONPATH=apps/backend apps/backend/.venv/bin/pytest apps/backend/pfactory/test_tfactory_verdict.py -q -o asyncio_mode=auto
apps/backend/.venv/bin/pytest apps/web-server/tests/test_pr_endgame_merge_gate.py apps/web-server/tests/test_pr_verify_evidence.py apps/web-server/tests/test_merge_trailers.py apps/web-server/tests/test_merge_worktree_logger.py apps/web-server/tests/test_pr_endgame.py apps/web-server/tests/test_qa_gate.py -q -o asyncio_mode=auto
apps/backend/.venv/bin/ruff check apps/backend/pfactory apps/web-server/server apps/web-server/tests
apps/backend/.venv/bin/ruff format --check apps/backend/pfactory apps/web-server/server apps/web-server/tests
```

Expected: all pass (baseline at `34e19b4b`: 55 passed in the first command; 83 passed for the first four files of the second), ruff clean. The pre-commit hook (ruff, ruff-format, root `tests/` pytest, gitleaks) runs on commit and must not be skipped. CI runs the whole `apps/web-server/tests` and `apps/backend` suites.

## Rollback

Revert the implementation commit. There is no data, schema, chart or configuration change, so the revert restores the previous behaviour (a stale head holds as `merge_gate_timeout`; the manual merge does not check TFactory).

## Draft review

Pending.

## Deviations

None yet.

## Evidence

None yet.

## Review triage

None yet.
