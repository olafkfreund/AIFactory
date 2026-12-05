---
status: approved
issue: 2171
intent: intent/2026-12-05-2171-verification-stale-merge-block.md
---

# Spec: Block a merge on stale TFactory verification, with a reason and a re-verify link

## Design

All changes are in AIFactory, base `dev`. No new module, no database change, no new dependency.

### D1. One fail-closed reader for the verified commit

`apps/backend/pfactory/tfactory_client.py`, beside `tfactory_verdict`: add `tfactory_verified_sha(spec_dir, spec_id, *, getter=None) -> str | None`. It returns the task's `source_sha` only when `tfactory_task` confirms the project, `status_json.status == "triaged"` and the value is a 40-character hex SHA. Anything else, including any exception, is `None`. `tfactory_verdict` is not changed.

"Stale" is derived by the callers: a verified SHA exists and it is not the commit being merged.

### D2. Tree comparison through the GitHub API

`apps/web-server/server/services/pr_endgame.py`: add `_same_tree(owner, repo, a, b, runner, cwd=None) -> bool`. It reads `gh api /repos/{owner}/{repo}/git/commits/{sha} --jq .tree.sha` for both commits through the injectable `runner` and returns true only when both answers are 40-character hex strings and equal. An invalid SHA, a failed call or an exception is `False`.

The API is used instead of a local `git rev-parse <sha>^{tree}` because under the kubejob backend the build branch lives in the build's own clone, so the control plane may not hold either commit. `tf_writeback.py` reads commits the same way.

### D3. The merge gate reuses a pass on an identical tree and records staleness

In `_build_merge_gate`'s `fetch()` closure, after the existing verdict read at the write-back base or the head:

1. If the verdict is `None`, read `tfactory_verified_sha`.
2. If it exists and differs from the commit that was asked about:
   - when `_same_tree(verified, head)` holds and `tfactory_verdict(head=verified)` is `"pass"`, the fetched verdict becomes `"pass"` and the evidence is recorded at the verified SHA;
   - otherwise the gate records `verified_sha` and `head_sha` in a `stale` dict that the caller passed in. The verdict stays `None`, so the gate holds exactly as today.
3. A `"fail"` at the verified SHA is never reused: the verdict stays `None` and the head is reported stale. A handback already overrides any fetched verdict in `merge_gate_signals` and in `_with_receipt_veto`; neither is changed.

The reused pass is only the TFactory signal. Host CI and required checks are still read for the head itself, and `merge_pr` still merges with `--match-head-commit <head>`, so the merged commit is the one whose tree was compared.

`_build_merge_gate` gains two keyword arguments: `stale: dict[str, str] | None = None` (cleared at the start of every gate call, filled when stale) and `reverify: str | None = None` (the re-verify path, copied into `stale`).

### D4. The watcher reports `verification_stale`

`watch_and_finish` gains `gate_stale: Mapping[str, str] | None = None`. At the final timeout return, when the gate was held and `gate_stale` is non-empty, the result is `reason: "verification_stale"` plus `verified_sha`, `head_sha` and `reverify`, instead of `merge_gate_timeout`. Every other reason is unchanged.

`run_pr_endgame` creates the dict, passes it to `_build_merge_gate` and to `watch_and_finish`, and sets `reverify` to `/api/tasks/{project_id}:{spec_id}/handoff-tfactory` when it has a `project_id`. That route exists (`routes/execution.py`, `handoff_to_tfactory`) and pushes the build branch and hands the spec to TFactory again.

The watcher does not re-handoff by itself and keeps polling until its normal deadline, so a re-verification that lands in time still merges.

### D5. One fixed evidence line

`verify_evidence_block` gains `stale: Mapping[str, object] | None = None`. When both SHAs match the existing `_HEAD_SHA` pattern it appends one line:

`- Verification: stale (verified `<12 hex>`, head `<12 hex>`); hand the task to TFactory again to re-verify`

Only the fixed label and the two validated, truncated SHAs are rendered. The task id and TFactory text are not put in the pull request body. The block is rewritten on the next poll as today, so the line disappears once verification is current.

### D6. The manual merge refuses a stale head with HTTP 409

`apps/web-server/server/services/approval.py`: add `verified_head(project_path, branch, spec_dir) -> tuple[str | None, dict[str, str] | None]`.

- No verified SHA from D1 (no TFactory task, not configured, unreachable, not triaged): `(None, None)`. The manual merge behaves exactly as today and makes no extra GitHub call.
- Otherwise it reads the pull request head with the existing `find_pr`. No open pull request or no head: `(None, None)`.
- Head equals the verified SHA, or `writeback_base(spec_dir, head)` equals it (TFactory's own test-only commit), or `_same_tree` holds: `(head, None)`.
- Otherwise: `(head, {"verified_sha": ..., "head_sha": ...})`.

`merge_pull_request` gains `match_head: str | None = None`, appended as `--match-head-commit <sha>` so the checked head is the merged head.

`merge_worktree` (`routes/worktree_merge.py`) calls `verified_head` before `merge_pull_request`. When stale it returns `{"success": False, "error": <fixed sentence>, "reason": "verification_stale", "verified_sha", "head_sha", "reverify": "/api/tasks/{task_id}/handoff-tfactory"}`; the existing `@honest_status` decorator turns that into HTTP 409. Otherwise it passes the head as `match_head`.

The manual path checks staleness only. It does not start requiring a pass: an admin merge of a build TFactory never verified, or verified as failing at this exact head, is a human decision today and stays one.

## Alternatives rejected

- **A TFactory receipt with test-bundle, plan and environment digests** (the full idea in the issue): needs a TFactory change and a contract between two repositories. `source_sha` plus the tree comparison already meets "Done when". Follow-up.
- **Store receipts in `services/handback_receipt_store.py` or a new table**: nothing needs to be remembered; the verified SHA is read live from TFactory at merge time, which is also what cannot go stale.
- **Local `git rev-parse <sha>^{tree}`**: the control plane may not have the commits under kubejob (see D2).
- **Compare trees inside `tfactory_verdict`**: it would change the fail-closed contract its callers and tests rely on, and the backend client has no GitHub runner.
- **Return the stale reason from the gate itself** (change `Callable[[str], bool]`): touches `_gated_head`, `_with_receipt_veto`, `_finish_adopted_pr` and their tests. An out-parameter dict is four small hunks.
- **Automatic re-handoff on stale**: it pushes and spends a TFactory run without anyone asking. The result carries the link instead. Follow-up.
- **Guard the admin `POST /prs/{n}/merge` route**: it is not bound to a task or spec, so there is no verified SHA to compare. Left alone.
- **Report stale on the adopted-PR path** (`_finish_adopted_pr`): that path marks a pull request ready and never merges. Its gate gets the identical-tree reuse through D3; its reason string is left as it is.

## Risks

- **Reuse loosens the gate by one case.** A pass is now accepted for a head TFactory did not run, when the tree is identical. Identical tree means identical files, and TFactory tests files. The base branch can still differ from the verified run, but that is already true for an exact-SHA pass. Mitigation: the comparison fails closed, applies to `"pass"` only, and CI and required checks are still read for the head.
- **Manual merges that worked now return 409** when the head moved after verification. That is the requested behaviour; the body names the reason and the re-verify path. An admin can still merge on GitHub.
- **`--match-head-commit` on the manual path** makes GitHub refuse if the head moves between the check and the merge. The existing "GitHub refused it" message covers that.
- **One more TFactory request and up to two GitHub requests per poll**, only while the verdict is missing and a triaged task exists.
- **Concurrent edits to `pr_endgame.py`** by other teams in this wave: hunks are small and local; rebase conflicts are possible.
- The frontend does not read the endgame `reason` (no consumer of `merge_gate_timeout` was found outside `pr_endgame.py` and its tests), so the new reason is visible in the endgame result, the pull request body and the 409 body only.

## Verification

Commands run from the repository root, as CI does (`.github/workflows/ci.yml`, the two "Pytest co-located" steps):

- `PYTHONPATH=apps/backend apps/backend/.venv/bin/pytest apps/backend/pfactory/test_tfactory_verdict.py -q -o asyncio_mode=auto`: the new reader returns the SHA only for a triaged task with a valid SHA.
- `apps/backend/.venv/bin/pytest apps/web-server/tests/test_pr_endgame_merge_gate.py apps/web-server/tests/test_pr_verify_evidence.py apps/web-server/tests/test_merge_trailers.py apps/web-server/tests/test_merge_worktree_logger.py -q -o asyncio_mode=auto` with new tests:
  - head moved after a pass: no merge, `reason == "verification_stale"`, the result carries both SHAs and the re-verify path;
  - different commit, same tree, pass: merges that head;
  - same tree, fail: no merge;
  - `_same_tree` is false on a failed or malformed answer;
  - the evidence line appears only with two valid SHAs;
  - manual merge: 409 with reason and link when stale, and `merge_pull_request` is not called.
- `ruff check` and `ruff format --check` on the changed files; the pre-commit hook runs on commit.
