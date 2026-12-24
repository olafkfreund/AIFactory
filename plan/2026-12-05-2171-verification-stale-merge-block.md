---
status: approved
issue: 2171
spec: spec/2026-12-05-2171-verification-stale-merge-block.md
coders:
  1: claude # wave rule: Fable-only; independent, passes its own check alone
  2: claude # wave rule: Fable-only; heavy gate change
  3: claude # wave rule: Fable-only
  4: claude # wave rule: Fable-only; needs step 2 only
tiers:
  1: "standard — small fail-closed reader with a unit test"
  2: "heavy — loosens the merge gate by one case (identical-tree pass reuse); a security control"
  3: "standard — reason plumbing and one fixed evidence line, with regression tests"
  4: "standard — manual merge only tightens (refusal and head binding); 409 test"
  5: "heavy — decides when a route that force-pushes is offered"
  6: "heavy — concurrency: a time budget around a worker thread"
  7: "heavy — merge gate: a missing head must not pass as covered"
  8: "light — one changelog line"
reviewers:
  - codex (plan) # default plan reviewer; a step is heavy
  - codex (diff) # another provider than the implementer
  - agy (plan) # the revision of 2026-12-24; Codex is paused
  - agy (diff) # the finished branch; Codex is paused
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
  - apps/web-server/tests/test_qa_gate.py # only if an existing assertion needs the new keyword; no behaviour change expected
  - apps/web-server/tests/test_merge_paused_guard.py # merge with dev: the lookup now also returns the head
  - apps/web-server/tests/test_approve_fetches_branch.py # merge with dev: the merge call is bound to the head
  - apps/web-server/tests/test_unreadable_control.py # merge with dev: one more git read before the merge
  - CHANGELOG.md
  - intent/2026-12-05-2171-verification-stale-merge-block.md
  - spec/2026-12-05-2171-verification-stale-merge-block.md
  - plan/2026-12-05-2171-verification-stale-merge-block.md
dependencies: []
---

# Plan: Block a merge on stale TFactory verification, with a reason and a re-verify link

Issue olafkfreund/AIFactory#2171. Base `dev`, branch `fix/2171-verification-stale-merge-block`. Line numbers are from `origin/dev` at `34e19b4b`; other teams edit `pr_endgame.py` in this wave, so locate each hunk by the quoted anchor if the lines have moved.

Steps 1 to 4 are done and in the branch, which now includes current `dev`. Steps 5 to 8 answer the two held review findings (2026-12-24). Where they differ from steps 1 to 4, steps 5 to 8 win.

## Approved decisions (copied from the spec)

"Stale" means: TFactory has a triaged result for commit V, the pull request head is H, and H is not V, not TFactory's own test-only write-back on V, and does not have the same git tree as V.

Facts the design rests on:

- `_gated_head` (`pr_endgame.py:1646`) asks the QA gate (`qa_gate.check`) first and the merge gate second; both are bound to the head. A moved head already does not merge; the watcher ends with `merge_gate_timeout`.
- The manual merge (`routes/worktree_merge.py:1942` → `approval.merge_pull_request`) reads neither TFactory nor the head.
- `POST /api/tasks/{task_id}/handoff-tfactory` (`routes/execution.py:994`) pushes AIFactory's local build commit with `--force` (`tfactory_client.py`, `_git_info_and_push`). It is a safe re-verify only when AIFactory holds the pull request head as its build commit.

Decisions:

- **D1** `tfactory_verified_sha(spec_dir, spec_id, *, getter=None) -> str | None` in `tfactory_client.py`: the task's `source_sha` only when the project is confirmed, the status is `triaged` and the value is 40 hex characters; otherwise `None`. `tfactory_verdict` is not changed.
- **D2** `_same_tree(owner, repo, a, b, runner, cwd=None) -> bool | None` in `pr_endgame.py`, through `gh api /repos/{owner}/{repo}/git/commits/{sha} --jq .tree.sha`. Both inputs must be full 40-hex SHAs, checked before any request. `True`: both answers are 40 hex characters and equal. `False`: both valid and different (measured). `None`: unknown (invalid input, failed request, exception). Only `True` allows reuse; only `False` counts as stale. The GitHub API, not local git, because under kubejob the control plane may not hold the commits.
- **D3** `stale_verification(spec_dir, spec_id, head, owner, repo, runner, cwd=None) -> dict[str, str] | None`: `None` when the head is covered or no triaged result can be read; otherwise `{"verified_sha", "head_sha", "compared": "different" | "unknown"}`; never raises. `_reverify_path(spec_dir, spec_id, project_id, head) -> str | None`: the handoff route only when `handover_commit` (the commit the handover would use) equals `head`, the pull request head on the remote. Otherwise no link, and the refusal says the branch and the pull request differ and what to do first. Nothing pushes. The route is not changed (follow-up). Decided by the manager on the owner's pre-approval of 2026-12-23.
- **D4** In the merge gate's `fetch()`: verdict `None` and a verified commit other than the one asked about → equal trees and a `"pass"` there: reuse the pass, evidence at the verified SHA; equal trees and anything else: unchanged (holds); measured different trees: note both SHAs for the evidence line, verdict stays `None`; unknown comparison: nothing noted, holds. The QA gate, the handback veto, host CI, required checks and `--match-head-commit` are unchanged. An identical-tree head merges automatically only after QA approved that head.
- **D5** `watch_and_finish(stale_fn=...)`: at the final timeout, when the gate was held, call `stale_fn` once; an answer (measured difference only) gives `reason: "verification_stale"` with `verified_sha`, `head_sha`, `reverify` (path or `None`). Evaluated at the timeout for the then-current head, independent of the QA gate. `verify_evidence_block(stale=...)` appends ``- Verification: stale (verified `<12 hex>`, head `<12 hex>`)`` only with two full 40-hex SHAs. No automatic re-handoff. A paused task keeps `paused_timeout` and no lookup runs. The lookup gets at most the time left, between 1 and 20 seconds; with no time left the plain reason is given. Polling stops 20 seconds early when there is a lookup to run. Decided by the manager on the owner's pre-approval of 2026-12-23.
- **D6** Manual merge: `_open_pr` returns `(number, state, head_sha)` from the one `find_pr` lookup. `merge_pull_request` refuses a stale head (fixed sentence, SHAs into an optional `stale` out-parameter), refuses an unknown comparison with another fixed sentence and without filling `stale`, and otherwise merges with `--match-head-commit <head>` for every open pull request with a known head. `merge_worktree` turns a filled `stale` into a `success: False` body with `reason`, both SHAs and `reverify` (HTTP 409 through the existing `@honest_status`). No triaged result or an unreachable TFactory merges as today, and a pass is not required. A head GitHub did not return is unknown, so a verified task is refused. A task never verified, delegated or not, merges as before. Decided by the manager on the owner's pre-approval of 2026-12-23.

Not changed: `services/qa_gate.py`, `services/handback_receipt_store.py`, any migration, the handoff push, `_finish_adopted_pr`'s reason, `POST /prs/{n}/merge`, the frontend, TFactory, CFactory, charts.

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

   `re` is already imported (line 29). In `apps/backend/pfactory/test_tfactory_verdict.py` add one parametrized test using the file's `_task(...)` helper and a `getter` returning `{TASK: ...}`: triaged with a 40-hex SHA returns it; `sha="abc"`, `sha=None`, `status="running"`, `project="other"` and a raising getter each return `None`.
   → verify by `PYTHONPATH=apps/backend apps/backend/.venv/bin/pytest apps/backend/pfactory/test_tfactory_verdict.py -q -o asyncio_mode=auto` (55 passed before; all pass after).
   Deps: none
   Traps: do not touch `tfactory_verdict` or its `# noqa: PLR0911`. The file's `_task` default SHA is `"abc"`, which is deliberately not valid here. Run from the repository root with `PYTHONPATH=apps/backend`; without it collection fails on `No module named 'providers'`.

2. `apps/web-server/server/services/pr_endgame.py`, helpers and the merge gate (heavy).

   a. Add `_FULL_SHA = re.compile(r"[0-9a-fA-F]{40}")` directly below `_HEAD_SHA` (line 553), and add directly after `_pr_head` (line 1199-1208):

   ```python
   def _same_tree(  # noqa: PLR0913 - one read per commit, runner and cwd injected
       owner: str, repo: str, a: str, b: str, runner: Runner, cwd: str | None = None
   ) -> bool | None:
       """Whether commits ``a`` and ``b`` have the same git tree (#2171).

       True equal, False measured different, None unknown. Never raises.
       """
       try:
           if not all(isinstance(x, str) and _FULL_SHA.fullmatch(x) for x in (a, b)):
               return None
           trees = []
           for sha in (a, b):
               res = runner(
                   [
                       "gh",
                       "api",
                       f"/repos/{owner}/{repo}/git/commits/{sha}",
                       "--jq",
                       ".tree.sha",
                   ],
                   cwd,
               )
               tree = res.out.strip().lower() if res.ok else ""
               if not _FULL_SHA.fullmatch(tree):
                   return None
               trees.append(tree)
           return trees[0] == trees[1]
       except Exception:  # noqa: BLE001 - unknown, never equal
           return None


   def stale_verification(  # noqa: PLR0913 - one question, its inputs injected
       spec_dir: Path,
       spec_id: str,
       head: str,
       owner: str,
       repo: str,
       runner: Runner = _default_runner,
       cwd: str | None = None,
   ) -> dict[str, str] | None:
       """None when ``head`` is covered by TFactory's triaged result (#2171).

       Covered: ``head`` is the verified commit, TFactory's test write-back on
       it, or a commit with the same tree. Also None when no triaged result can
       be read. Otherwise both SHAs and ``compared``: "different" (measured,
       stale) or "unknown" (the trees could not be compared). Never raises.
       """
       try:
           from pfactory.tfactory_client import (  # noqa: PLC0415
               tfactory_verified_sha,
           )

           from server.services.tf_writeback import writeback_base  # noqa: PLC0415

           verified = tfactory_verified_sha(spec_dir, spec_id)
           if (
               not verified
               or verified == head
               or writeback_base(spec_dir, head) == verified
           ):
               return None
           same = _same_tree(owner, repo, verified, head, runner, cwd)
           if same is True:
               return None
           return {
               "verified_sha": verified,
               "head_sha": head,
               "compared": "different" if same is False else "unknown",
           }
       except Exception:  # noqa: BLE001 - nothing readable is not a measured stale
           return None


   def _reverify_path(
       spec_dir: Path, spec_id: str, project_id: str | None, head: str
   ) -> str | None:
       """The re-handoff route, only when AIFactory holds ``head`` as its build.

       The handoff force-pushes the local build commit, so it must not be offered
       for a head AIFactory does not hold (#2171).
       """
       try:
           from pfactory.tfactory_client import _locate_build_commit  # noqa: PLC0415

           located = _locate_build_commit(Path(spec_dir), spec_id)
           if project_id and located and located[1] == head:
               return f"/api/tasks/{project_id}:{spec_id}/handoff-tfactory"
       except Exception:  # noqa: BLE001 - no link is the safe answer
           return None
       return None
   ```

   b. In `_build_merge_gate`'s `fetch()` (line 2185-2211), extend the import to `from pfactory.tfactory_client import tfactory_verdict, tfactory_verified_sha` and, directly after `verdict = tfactory_verdict(spec_dir, spec_id, head=verified, vote=vote)` and still inside the `try`, add:

   ```python
   source = (
       tfactory_verified_sha(spec_dir, spec_id) if verdict is None else None
   )
   if source and source != verified:
       same = _same_tree(owner, name, source, head, runner)
       if same is True:
           reused: dict[str, Any] = {}
           # A pass covers an identical tree; nothing else is reused (#2171).
           if (
               tfactory_verdict(spec_dir, spec_id, head=source, vote=reused)
               == "pass"
           ):
               verdict, verified = "pass", source
               vote.update(reused)
       elif same is False:
           state["stale"] = {"verified_sha": source, "head_sha": head}
   ```

   `_build_merge_gate`'s signature does not change.

   Tests in `apps/web-server/tests/test_pr_endgame_merge_gate.py`, built like `test_writeback_verdict_uses_base_while_ci_uses_head` (line 44: call `pe._build_merge_gate` directly; monkeypatch `pfactory.tfactory_client.tfactory_verdict`, `pe.host_ci_green`, `pe.required_checks_green`, `pe.merge_gate_signals`, `pe.write_verify_evidence`, `pe.verify_evidence_block`; `pe.merge_disposition` with a fake that calls `kwargs["fetch_signals"]()` and returns `AUTO_MERGE_DISPOSITION` only when the fetched `tfactory_verdict` is `"pass"`; also `wb.writeback_base` → `None`, `pfactory.tfactory_client.tfactory_verified_sha` → `"a" * 40`, and `pe._same_tree`). The verdict fake returns its configured value only for `head == "a" * 40`, else `None`. Gate head `"b" * 40`:
   - same tree + pass → `gate(head)` is true and the evidence fake saw `head="a" * 40`;
   - same tree + fail → false;
   - different tree (`_same_tree` → `False`) + pass → false (the evidence assertion for this case is in step 3);
   - unknown comparison (`_same_tree` → `None`) + pass → false, and the evidence fake received `stale=None`;
   - verdict `"pass"` at the head itself → true and `tfactory_verified_sha` is not called.
   Direct unit tests: `_same_tree` with a fake runner (equal 40-hex trees → `True`; two valid different trees → `False`; `rc=1`, empty output or non-hex output → `None`; a 12-character or non-hex SHA in either position → `None` with zero runner calls; a raising runner → `None`). `stale_verification` with `tfactory_verified_sha`, `wb.writeback_base` and `pe._same_tree` monkeypatched: no verified SHA → `None`; head equals verified → `None`; write-back base equals verified → `None`; `_same_tree` `True` → `None`; `False` → both SHAs with `compared == "different"`; `None` → both SHAs with `compared == "unknown"`; a head that is not a full SHA (real `_same_tree`, runner that fails the test if called) → `compared == "unknown"`; `tfactory_verified_sha` raising → `None`. `_reverify_path` with `pfactory.tfactory_client._locate_build_commit` monkeypatched: build commit equals head and a project id → the path; another commit, `None`, no project id, or a raise → `None`.
   → verify by `apps/backend/.venv/bin/pytest apps/web-server/tests/test_pr_endgame_merge_gate.py -q -o asyncio_mode=auto`. Red first: write the "same tree + pass" test before the code and record its failure for the Evidence section.
   Deps: 1
   Traps: the imports in `fetch()` are lazy on purpose (`ImportError` → verdict `None`); keep the new name in the same `from` statement so the tests' module-level monkeypatch is seen, and for the same reason `stale_verification` must import `tfactory_verified_sha` and `writeback_base` inside the function. Use a separate `reused` dict so a non-pass at the verified SHA does not write its votes into the evidence. Compare the tree of `head` (the commit that merges), not of `verified`. `state` is the dict created at the top of `gate()`; `fetch()` already writes to it. Existing tests pass a runner `lambda *_a: CmdResult(0, "", "")`; `_same_tree` must return `None` for it. Test `same is True` / `same is False` explicitly: `None` is falsy and must not be read as "different". Do not log anything fetched from TFactory. If ruff reports a complexity rule on `gate`/`fetch`, extend the existing `# noqa` on that `def` rather than restructuring.

3. `apps/web-server/server/services/pr_endgame.py`, reason and evidence.

   a. `verify_evidence_block` (line 586): add keyword-only `stale: Mapping[str, object] | None = None`. After the `lines = [...]` list (line 626-633), inside the `try`:

   ```python
   v, h = (stale or {}).get("verified_sha"), (stale or {}).get("head_sha")
   if (
       isinstance(v, str)
       and _FULL_SHA.fullmatch(v)
       and isinstance(h, str)
       and _FULL_SHA.fullmatch(h)
   ):
       lines.append(f"- Verification: stale (verified `{v[:12]}`, head `{h[:12]}`)")
   ```

   `_FULL_SHA` comes from step 2a. In the gate's evidence call (line 2236) pass `stale=state.get("stale")`.

   b. `watch_and_finish` (line 1670): add `stale_fn: Callable[[], Mapping[str, object] | None] | None = None` after `spec_dir` (line 1691). Rewrite the final return (line 1900-1909) without adding a `return` statement:

   ```python
   stale = (
       await asyncio.to_thread(stale_fn) if gate_held and stale_fn is not None else None
   )
   if stale:
       logger.info(
           "[pr-endgame] pr=%d TFactory verified %s but the head is %s; "
           "handing to a human",
           pr,
           sanitize_log(stale.get("verified_sha")),
           sanitize_log(stale.get("head_sha")),
       )
   return {
       "pr": pr,
       "verdict": "pending",
       "merged": False,
       "reason": "verification_stale"
       if stale
       else "merge_gate_timeout"
       if gate_held
       else "review_timeout (no Copilot approval)"
       if require_copilot
       else "review_timeout",
       **(stale or {}),
   }
   ```

   c. `run_pr_endgame`: after `merge_gate = _with_receipt_veto(...)` (line 2573) add

   ```python
   def _stale() -> dict[str, object] | None:
       try:
           head = _pr_head(owner, name, pr, runner)
           found = (
               stale_verification(spec_dir, spec_id, head, owner, name, runner)
               if head
               else None
           )
           if not found or found.pop("compared") != "different":
               return None  # unknown is not reported as stale
           return {
               **found,
               "reverify": _reverify_path(spec_dir, spec_id, project_id, head),
           }
       except Exception:  # noqa: BLE001 - the reason is best-effort
           return None
   ```

   and pass `stale_fn=_stale if merge_gate is not None else None` to `watch_and_finish` (line 2594). The adopted-PR branch (line 2506) is not changed.

   Tests in `test_pr_endgame_merge_gate.py`, built like `test_ci_green_watcher_checks_head_before_merge` (line 594: `_contracted(...)` spec, real `watch_and_finish` wrapped with `poll_interval=0, max_minutes=1`, `run_pr_endgame(..., project_id="p1", background=False)`), with `_pr_head` → `"b" * 40`, the step 2 verdict fake, `tfactory_verified_sha` → `"a" * 40`, `wb.writeback_base` → `None`, host CI and checks green, `merge_pr` recording calls:
   - **stale while QA holds** (the real order): monkeypatch `server.services.qa_gate.check` to return `"qa_stale"` (overriding the autouse stub), `pe._same_tree` → false, `pfactory.tfactory_client._locate_build_commit` → `(tmp_path, "b" * 40)`: `merge_pr` not called, `result["merged"] is False`, `result["reason"] == "verification_stale"`, `result["verified_sha"] == "a" * 40`, `result["head_sha"] == "b" * 40`, `result["reverify"] == "/api/tasks/p1:001-x/handoff-tfactory"`;
   - same, with `_locate_build_commit` → `(tmp_path, "c" * 40)`: `result["reverify"] is None`, reason unchanged;
   - **stale with QA green** (autouse stub): same result, and the block passed to `write_verify_evidence` contains `Verification: stale (verified `aaaaaaaaaaaa`, head `bbbbbbbbbbbb`)`;
   - **same tree, pass, QA green**: `merge_pr` called once with `match_head == "b" * 40`, `result["merged"] is True`;
   - **same tree, pass, QA holding** (`"qa_stale"`): not merged, `result["reason"] == "merge_gate_timeout"`;
   - **same tree, fail, QA green**: not merged, `result["reason"] == "merge_gate_timeout"`;
   - **unknown comparison**: QA green, `pe._same_tree` → `None`: not merged, `result["reason"] == "merge_gate_timeout"`, no `verified_sha` key, and no evidence block contains `Verification: stale`;
   - **the reason follows the current head**: QA green, `pe._same_tree` → `False`, `_pr_head` returns `"b" * 40` on its first call and `"d" * 40` on every later call: not merged, `result["reason"] == "verification_stale"` and `result["head_sha"] == "d" * 40`;
   - **handback appears after a stale poll**: QA green, `pe._same_tree` → `False`, `hrs.on_record` patched with an async fake that returns `False` on its first call and `True` afterwards (the first call is `run_pr_endgame`'s own read before it builds the gate, about line 2447; a fake that is true from the start turns auto-merge off and the watcher exits with `auto_merge_disabled` without reaching the gate): `merge_pr` not called; assert `result["merged"] is False` and that the reason is `verification_stale` with `head_sha == "b" * 40` (both conditions hold; the fresh evaluation is reported). Count the fake's calls and assert it was called more than once, so the test proves the veto was reached.
   In `apps/web-server/tests/test_pr_verify_evidence.py` add one test: the line is present with two full SHAs (12 characters of each shown) and absent when either value is missing, shorter than 40 characters or not hex (for example `"<script>"`), and absent with `stale=None`.
   → verify by `apps/backend/.venv/bin/pytest apps/web-server/tests/test_pr_endgame_merge_gate.py apps/web-server/tests/test_pr_verify_evidence.py apps/web-server/tests/test_qa_gate.py -q -o asyncio_mode=auto`.
   Deps: 2
   Traps: the existing parametrized test asserts `reason == "merge_gate_timeout"` when the gate holds for CI, and `test_qa_gate.py::test_auto_merge_rechecks_qa_after_pr_head_moves` asserts it with no `stale_fn`; both must pass unchanged. `test_writeback_verdict_uses_base_while_ci_uses_head` replaces `verify_evidence_block` with a fake taking `head` and `**_kwargs`, so the new keyword is safe. `watch_and_finish` carries `# noqa: PLR0911, PLR0915`: do not add a `return`. `_stale` reads `pr`, which is assigned before this point in `run_pr_endgame`. The `_isolated_host` autouse fixture stubs `qa_gate.check` to green; the QA-holding tests must override it inside the test. `_gated_head` imports `qa_gate` lazily, so patch `server.services.qa_gate.check`. In background mode nobody reads the watcher's result: keep the log line.

4. Manual merge.

   a. `apps/web-server/server/services/approval.py`:
   - `_open_pr` (line 126-129): return `(found[0], found[1], found[3])` and change the annotation and docstring to `(number, state, head_sha)`.
   - Add below it:

     ```python
     def _stale_head(
         project_path: Path, spec_dir: Path, head: str
     ) -> dict[str, str] | None:
         """``stale_verification`` for this PR head; None when it is covered (#2171)."""
         try:
             from server.services import pr_endgame, tf_writeback  # noqa: PLC0415

             # No readable GitHub remote: the comparison is unknown, which refuses.
             owner, name = tf_writeback._github_repo(project_path) or ("", "")
             return pr_endgame.stale_verification(
                 spec_dir, spec_dir.name, head, owner, name, cwd=str(project_path)
             )
         except Exception:  # noqa: BLE001 - nothing readable: merge as before
             return None
     ```

   - `merge_pull_request` (line 132): add keyword-only `stale: dict[str, str] | None = None`; unpack `number, state, head = found`; after the `CLOSED` return (line 153) and before `argv = [...]` add

     ```python
     found_stale = (
         _stale_head(project_path, Path(spec_dir), head) if head and spec_dir else None
     )
     if found_stale and found_stale.pop("compared") != "different":
         return False, (
             f"could not confirm that pull request #{number} head carries the "
             "tree TFactory verified; try again"
         )
     if found_stale:
         if stale is not None:
             stale.update(found_stale)
         return False, (
             f"pull request #{number} head is not the commit TFactory verified; "
             "re-verify before merging"
         )
     ```

     and build the argv as `["pr", "merge", str(number), "--squash"]`, then `if head: argv += ["--match-head-commit", head]`, then the existing `--body` lines (the body stays last). Extend the docstring: the stale refusal, and that the merge is bound to the looked-up head.

   b. `apps/web-server/server/routes/worktree_merge.py`, the call at line 1942-1951:

   ```python
   stale: dict[str, str] = {}
   pr_merged, pr_detail = await asyncio.to_thread(
       merge_pull_request,
       project_path,
       worktree_branch,
       spec_dir=spec_dir,
       stale=stale,
   )
   if pr_merged:
       return approved(project_path, spec_id, pr_detail)
   if stale:
       from server.services.pr_endgame import _reverify_path  # noqa: PLC0415

       return {
           "success": False,
           "error": pr_detail,
           "reason": "verification_stale",
           **stale,
           "reverify": await asyncio.to_thread(
               _reverify_path, spec_dir, spec_id, project_id, stale["head_sha"]
           ),
       }
   ```

   The existing `if pr_detail:` block stays after it, unchanged.

   Tests. `apps/web-server/tests/test_merge_trailers.py`: change the fixture's `_open_pr` fake to return `(7, "OPEN", None)` (existing assertions then hold unchanged: no head, no binding); add tests with `_open_pr` → `(7, "OPEN", "b" * 40)`: (i) `approval._stale_head` → `None`: argv is `["pr", "merge", "7", "--squash", "--match-head-commit", "b" * 40]` plus the body when trailers are on, body last; (ii) `approval._stale_head` → both SHAs with `compared: "different"`: returns `(False, <sentence naming #7>)`, `run_gh_command` is not called, and a passed `stale` dict holds exactly the two SHAs; (ii-b) `compared: "unknown"`: returns `(False, <the "could not confirm" sentence>)`, `run_gh_command` is not called and the passed `stale` dict stays empty; (iii) `_stale_head` itself with `pr_endgame.stale_verification` and `tf_writeback._github_repo` monkeypatched: passes owner, name and `cwd`; with `_github_repo` → `None` it still calls with `("", "")`; a raise → `None`. `apps/web-server/tests/test_merge_worktree_logger.py`: one test reusing that file's repository setup, with `worktree_merge.merge_pull_request` replaced by a fake that fills `stale` with `{"verified_sha": "a" * 40, "head_sha": "b" * 40}` and returns `(False, "stale")`, and `server.services.pr_endgame._reverify_path` → `"/api/tasks/proj-1:041-feat/handoff-tfactory"`: assert a `JSONResponse` with status `REFUSED_STATUS` (409) whose body has `reason == "verification_stale"`, both SHAs and that `reverify`.
   → verify by `apps/backend/.venv/bin/pytest apps/web-server/tests/test_merge_trailers.py apps/web-server/tests/test_merge_worktree_logger.py -q -o asyncio_mode=auto`.
   Deps: 2 (uses `stale_verification` and `_reverify_path`)
   Traps: `_open_pr` has one caller (`merge_pull_request`) and one test fake (`test_merge_trailers.py` fixture); both change together. `find_pr`'s return shape is used by `routes/pr.py:265`: do not change `find_pr`. Do not import `pr_endgame` at module top in `approval.py`. `merge_pull_request` already runs in a worker thread from the route; `_stale_head` does blocking HTTP and `gh`. The existing logger test runs the real handler with no pull request: `_open_pr` returns `None` before any TFactory call and the test must stay green. `project_id` and `spec_id` in the route were validated earlier in the handler (`safe_spec_component`). The `error` text is a fixed sentence plus the pull request number: no TFactory text. `--match-head-commit` must come before `--body` because `test_squash_body_carries_trailers_when_on` asserts `argv[0][-2:] == ["--body", BLOCK]`.

After step 4, the manager runs the full check in `## Tests`, commits, and gets the Codex diff review.

5. Re-verify link (finding P1). Decided by the manager on the owner's pre-approval of 2026-12-23.
   - `apps/backend/pfactory/tfactory_client.py`: add `handover_commit(spec_dir, spec_id) -> str | None` before `_git_info_and_push`. Read `task_metadata.json` (unreadable is `{}`). If it has `approved_head_sha` or `pr_number`, the task is adopted: no `source_branch` gives `None`; a `_recorded_build_sha` is the answer. Else take `_locate_build_commit`. For an adopted task, the source branch (`_build_branch_commit` in `_project_dir`, then `_build_worktree`) must be at that same commit, or `None`.
   - `pr_endgame.py`: add `REVERIFY_BLOCKED`, the sentence "the task branch AIFactory would hand to TFactory and the pull request head are not the same commit; update the task branch from the pull request, or push it, then re-verify". `_reverify_path` returns the route only when `project_id`, `head` and `handover_commit(...) == head`. In `run_pr_endgame`'s `_stale`, when there is a `project_id` and no link, set `detail` to the sentence and log it.
   - `routes/worktree_merge.py`: with no link, `error` is `f"{pr_detail}: {REVERIFY_BLOCKED}"`.
   - Tests: `test_2171_reverify_follows_the_commit_the_handover_uses` (five rows), a `detail` assert in `test_2171_a_stale_head_ends_as_verification_stale`, and both link cases in the 409 route test.
   - red: `apps/backend/.venv/bin/pytest apps/web-server/tests/test_pr_endgame_merge_gate.py apps/web-server/tests/test_merge_worktree_logger.py -k "2171_reverify_follows or 2171_a_stale_head" -q -o asyncio_mode=auto`

6. Time budget for the stale lookup (finding P2). Decided by the manager on the owner's pre-approval of 2026-12-23.
   - `pr_endgame.py`: add `_STALE_MIN_SECONDS = 1.0` and `_STALE_MAX_SECONDS = 20.0`.
   - In `watch_and_finish`, `stop = deadline - _STALE_MAX_SECONDS` when `stale_fn` is given, else `stop = deadline`. Break when `time.monotonic() >= stop`. With a `stale_fn`, sleep `min(poll_interval, stop - time.monotonic())`.
   - At the end: only when the gate was held, not paused and `stale_fn` is given, and `left = deadline - time.monotonic()` is above 0, run `asyncio.wait_for(asyncio.to_thread(stale_fn), min(max(left, MIN), MAX))`. On `TimeoutError`, log and keep the plain reason.
   - Tests: polling leaves time; no time left; a hanging lookup is cut off; the lower bound; a paused task runs no lookup.
   - red: `apps/backend/.venv/bin/pytest apps/web-server/tests/test_pr_endgame_merge_gate.py -k "2171_no_time_left or 2171_a_hanging" -q -o asyncio_mode=auto`

7. Manual merge without a head, and the cases that must still merge. Decided by the manager on the owner's pre-approval of 2026-12-23.
   - `approval.py`, `merge_pull_request`: call `_stale_head(project_path, spec_dir, head or "")` always. An empty head is unknown for a verified task, so it is refused. For a task never verified it is `None`, as before. `--match-head-commit` stays bound to the looked-up head.
   - Tests in `test_merge_trailers.py` with the real `_stale_head`: a task without TFactory and a delegated task never verified both merge, bound to the head; a verified task without a head is refused.
   - red: `apps/backend/.venv/bin/pytest apps/web-server/tests/test_merge_trailers.py -k 2171_a_verified_task_without_a_pr_head -q -o asyncio_mode=auto`

8. `CHANGELOG.md`, under `## [Unreleased]`, `### Fixed`: one line for #2171.

## Post-merge

1. Nothing to deploy by hand: the change ships with the next AIFactory release through the normal pipeline. No chart, secret or gitops change.
2. Follow-up issues to open (not part of this change):
   - a safe re-verify: a handoff that is bound to an expected head (lease) and can fetch and verify the remote pull request head instead of force-pushing the local build commit. Today `reverify` is `null` when the branch and the pull request differ, and the route can still overwrite a head that moves after the link was issued (existing behaviour of the route);
   - owner decision: whether the QA gate may also accept an identical tree, so an identical-tree head merges without a new QA approval;
   - a TFactory verification receipt with test-bundle, approved-plan, lockfile and environment digests checked at merge;
   - the CFactory card status "verification stale", read from the endgame reason;
   - automatic re-handoff on stale;
   - a staleness check for the admin `POST /prs/{n}/merge` route.

## Tests

From the repository root, with `apps/backend/.venv` present (in a worktree: `ln -sfn /mnt/code/Source-home/GitHub/AIFactory/apps/backend/.venv apps/backend/.venv`):

```bash
PYTHONPATH=apps/backend apps/backend/.venv/bin/pytest apps/backend/pfactory/test_tfactory_verdict.py -q -o asyncio_mode=auto
apps/backend/.venv/bin/pytest apps/web-server/tests/test_pr_endgame_merge_gate.py apps/web-server/tests/test_pr_verify_evidence.py apps/web-server/tests/test_merge_trailers.py apps/web-server/tests/test_merge_worktree_logger.py apps/web-server/tests/test_pr_endgame.py apps/web-server/tests/test_qa_gate.py -q -o asyncio_mode=auto
apps/backend/.venv/bin/ruff check apps/backend/pfactory apps/web-server/server apps/web-server/tests
apps/backend/.venv/bin/ruff format --check apps/backend/pfactory apps/web-server/server apps/web-server/tests
```

Expected: all pass, ruff clean. After steps 5 to 7 (measured 2026-12-24 on a trial copy): 61 passed for the first command, 286 passed for the second.

Step 2 is heavy too. red (on the code before step 2): `apps/backend/.venv/bin/pytest apps/web-server/tests/test_pr_endgame_merge_gate.py -k 2171_a_pass_is_reused -q -o asyncio_mode=auto`

Baseline measured at `34e19b4b` by the planner: 55 passed for the first command; 83 passed for the first four files of the second. The pre-commit hook (ruff, ruff-format, root `tests/` pytest, gitleaks) runs on commit and must not be skipped. CI runs the whole `apps/web-server/tests` and `apps/backend` suites.

## Rollback

Revert the implementation commit. There is no data, schema, chart or configuration change, so the revert restores the previous behaviour (a stale head holds as `merge_gate_timeout`; the manual merge neither checks TFactory nor binds the head).

## Draft review

Round 1, Codex (`codex exec --sandbox read-only`), verdict NOT READY, four findings, all confirmed against the code and fixed in the spec and this plan:

- F1 [blocker] CONFIRMED: the manual merge could proceed unbound when the route's own pull request lookup failed and `merge_pull_request`'s second lookup succeeded. Fixed: one lookup inside `merge_pull_request`, which checks and binds (D6, step 4).
- F2 [blocker] CONFIRMED: the re-handoff route force-pushes the local build commit, so offering it for a head that moved on GitHub would overwrite that head. Fixed: `_reverify_path` offers the route only when AIFactory holds the head as its build commit (D3); the remaining gap is a listed follow-up and a spec risk.
- F3 [blocker] CONFIRMED: `_gated_head` asks the QA gate before the merge gate, so stale would not be recorded and an identical-tree head would still be held; the planned test ran with QA stubbed green. Fixed: staleness is evaluated at the timeout independent of the QA gate (D5); the QA gate is explicitly unchanged (D4); tests run with QA holding and with QA green (step 3).
- F4 [high] CONFIRMED: a remembered stale value could outlive a later handback veto. Fixed by the same change: no remembered value, one fresh evaluation at the timeout; a test covers handback plus stale.
- Claim REFUTED by the reviewer: `_same_tree` accepted 7-39 character SHAs. Fixed: full 40-hex inputs only, with a short-SHA test (step 2).
- UNVERIFIED by the reviewer: the 55 and 83 baselines (its read-only sandbox had no writable temporary directory). The planner measured them; see `## Tests`.

Round 2, Codex, verdict NOT READY, four findings. The round limit (two) is reached; no third review was run.

- R2-F1 [blocker] CONFIRMED, not fixed here, deferred: `_reverify_path` checks the head when the link is issued, but the handoff route still force-pushes the local build commit, so a head that moves on GitHub after the link was issued can be overwritten by using it. This is the route's existing behaviour for every caller today, and this plan does not change the route or the push. The alternatives were to omit the link (fails the issue's "re-verify link") or to bind the handoff push to an expected head (a change to the handoff push path, outside this issue). Recorded as a spec risk and as the first follow-up. **Owner attention: decide whether the follow-up must land before this ships.**
- R2-F2 [high] CONFIRMED, fixed: a failed tree lookup was reported as measured staleness. `_same_tree` is now three-valued and `stale_verification` carries `compared`; unknown is never reported as stale and never reused; the manual merge refuses it with its own sentence (D2, D3, D6, steps 2-4).
- R2-F3 [high] CONFIRMED, fixed: the handback test never reached the gate because a receipt present from the start turns auto-merge off. The test now makes the receipt appear after the first read, and a second test moves the head before the timeout (step 3).
- R2-F4 [medium] CONFIRMED, fixed: full 40-hex validation of both inputs before any request, for the stale result and for the evidence line (steps 2 and 3).
- Round 1 fixes rechecked by the reviewer: F1, F3 and the short-SHA fix confirmed; F4 confirmed in the design (its test is R2-F3); F2 judged partial (it is R2-F1).
- Still UNVERIFIED by the reviewer: the 55 and 83 baselines (planner-measured).

## Deviations

- 2026-12-24, steps 5 to 7: D3, D5 and D6 changed as written above, to answer the two held findings. Decided by the manager on the owner's pre-approval of 2026-12-23. `dev` was merged into the branch first, with three conflicts resolved in `approval.py`, `pr_endgame.py` and `test_merge_worktree_logger.py`; a paused task keeps `paused_timeout`.
- 2026-12-24, merge with dev: `_open_pr` also returns the head, so tests of dev that
  replace it or count git reads were updated (the three files marked in `files:`).

## Evidence

- Step 1: `PYTHONPATH=apps/backend apps/backend/.venv/bin/pytest apps/backend/pfactory/test_tfactory_verdict.py -q -o asyncio_mode=auto` → 61 passed, exit 0 (55 before).
- Step 2, red first: `pytest apps/web-server/tests/test_pr_endgame_merge_gate.py -k 2171_a_pass_is_reused` before the code → 1 failed (`AttributeError: module 'server.services.pr_endgame' has no attribute '_same_tree'`). After the code: the whole file → 92 passed, exit 0.
- Step 3: `pytest test_pr_endgame_merge_gate.py test_pr_verify_evidence.py test_qa_gate.py` -> 150 passed, exit 0.
- Step 4: `pytest test_merge_trailers.py test_merge_worktree_logger.py` -> 8 passed; `test_approve_existing_pr.py` 7 passed.
- Full `## Tests` run: 61 passed (verdict), 267 passed (web-server six files), ruff check clean, ruff format clean, exit 0.

- Steps 5 to 7, trial copy: the new cases fail on the branch before the change (9 failed, 114 passed in the three changed test files) and pass after it. The lower bound, poll-reserve and paused cases also pass on the old code; each fails when its own guard is removed.
- Guard check: 17 guards removed one at a time on copies; at least one `2171` test failed for each.
- Steps 5 to 8, in the branch: `scripts/cq_ratchet.py` with ruff and with mypy, default `ruff check` and `ruff format --check` run by the manager; the whole web-server suite is run before the pull request.

## Review triage

Codex diff review, round 1 (NOT READY):
- F1 [blocker] CONFIRMED, deferred, owner decision: the re-verify link can overwrite a head that moves after issue; same as R2-F1 (route's existing force-push, follow-up).
- F2 [high] CONFIRMED, fixed: a timed-out `_github_repo` made `_stale_head` return None (merge as before); it now falls back to `("", "")` so the comparison is unknown and the merge refuses.
- F3 [medium] CONFIRMED, not fixed: the stale diagnosis at the watcher timeout has no shared deadline; each read has the runner's own timeout and the work runs once.
- F4 [medium] CONFIRMED, fixed: the handback test now lets one gate poll through before the receipt appears and asserts the stale evidence line was written.

- agy-plan r1: 1 finding
- agy-plan r1 F1 Steps 5 to 8 have no coders entry => rejected: a step that is not listed stays with the manager, which is intended
- A push made after the link is shown can still be overwritten by the unchanged hand-over route: follow-up #2421.
- agy-diff r1: 0 findings (one note: the known limit in #2421)
