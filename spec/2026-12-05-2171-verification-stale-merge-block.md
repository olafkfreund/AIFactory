---
status: approved
issue: 2171
intent: intent/2026-12-05-2171-verification-stale-merge-block.md
---

# Spec: Block a merge on stale TFactory verification, with a reason and a re-verify link

## Design

All changes are in AIFactory, base `dev`. No new module, no database change, no new dependency.

"Stale" has one definition everywhere: TFactory has a triaged result for commit V, the pull request head is H, and H is not V, not TFactory's own test-only write-back on V, and does not have the same git tree as V.

### What exists today (checked in the code)

- Automatic path: `_gated_head` asks the independent QA gate (`qa_gate.check`) first and the merge gate second. Both are bound to the head. So a moved head already does not merge; the watcher ends with `merge_gate_timeout` and no explanation.
- Manual path: `merge_worktree` → `approval.merge_pull_request` merges the open pull request without reading TFactory and without `--match-head-commit`.
- The re-handoff route `POST /api/tasks/{task_id}/handoff-tfactory` pushes AIFactory's local build commit to `aifactory/<spec>` with `--force` and sends that commit to TFactory. It verifies the pull request head only when AIFactory holds that head as its build commit.

### D1. One fail-closed reader for the verified commit

`apps/backend/pfactory/tfactory_client.py`, beside `tfactory_verdict`: add `tfactory_verified_sha(spec_dir, spec_id, *, getter=None) -> str | None`. It returns the task's `source_sha` only when `tfactory_task` confirms the project, `status_json.status == "triaged"` and the value is a 40-character hex SHA. Anything else, including any exception, is `None`. `tfactory_verdict` is not changed.

### D2. Tree comparison through the GitHub API

`apps/web-server/server/services/pr_endgame.py`: add `_same_tree(owner, repo, a, b, runner, cwd=None) -> bool | None`. Both inputs must be full 40-character hex SHAs and are checked before any request. It reads `gh api /repos/{owner}/{repo}/git/commits/{sha} --jq .tree.sha` for each through the injectable `runner`. `True`: both answers are 40-character hex strings and equal. `False`: both are valid and differ (a measured difference). `None`: anything else, including an invalid input, a failed request or an exception (unknown). Only `True` allows reuse and only `False` counts as stale.

The API is used instead of a local `git rev-parse <sha>^{tree}` because under the kubejob backend the control plane may not hold either commit. `tf_writeback.py` reads commits the same way.

### D3. One staleness function

`pr_endgame.stale_verification(spec_dir, spec_id, head, owner, repo, runner, cwd=None) -> dict[str, str] | None` returns `None` when the head is covered (it is V, the write-back on V, or has V's tree) or when no triaged result can be read. Otherwise it returns `{"verified_sha": V, "head_sha": H, "compared": "different" | "unknown"}`: `"different"` is measured staleness; `"unknown"` means V is another commit and the trees could not be compared (a failed request, or a head that is not a full SHA). It never raises. An unreadable TFactory gives `None`; that is safe on the automatic path, where the gate's own verdict read still fails closed. For the manual path see D6.

`pr_endgame._reverify_path(spec_dir, spec_id, project_id, head) -> str | None` returns `/api/tasks/{project_id}:{spec_id}/handoff-tfactory` only when following it would verify `head`, the pull request head on the remote. The commit the handover would use must equal `head`. Decided by the manager on the owner's pre-approval of 2026-12-23.

That commit comes from a new `tfactory_client.handover_commit(spec_dir, spec_id) -> str | None`. It mirrors `build_ingest_payload`:

- an ordinary task: AIFactory's build commit (`_locate_build_commit`);
- an adopted task (`task_metadata.json` has `approved_head_sha` or `pr_number`) with a recorded build commit: that recorded commit;
- an adopted task without one: the build commit, only when the adopted source branch is at the same commit;
- adopted metadata without `source_branch`: none, because the handover refuses it.

Otherwise there is no link, and the refusal says plainly (`REVERIFY_BLOCKED`): the task branch AIFactory would hand to TFactory and the pull request head are not the same commit; update the task branch from the pull request, or push it, then re-verify. The manual merge puts this in `error`. The watcher puts it in `detail` and logs it. Nothing here pushes.

This is a check at the time the link is issued. The route is not changed. A head that moves on GitHub after the link was issued can still be overwritten by using it. That is the route's behaviour today and a follow-up.

### D4. The merge gate reuses a pass on an identical tree

In `_build_merge_gate`'s `fetch()` closure, after the existing verdict read at the write-back base or the head, when the verdict is `None` and `tfactory_verified_sha` gives a commit other than the one asked about:

- trees equal (`_same_tree(verified, head)`) and `tfactory_verdict(head=verified)` is `"pass"`: the fetched verdict becomes `"pass"` and the evidence is recorded at the verified SHA;
- trees equal and the verdict there is anything else: unchanged, the gate holds as not passed. A fail is never turned into a result for the new head, and never into a pass;
- trees measured different: the gate notes the two SHAs for the evidence line (D5). The verdict stays `None`, so the gate holds exactly as today;
- comparison unknown: nothing is noted and the gate holds as today.

The reused pass is only the TFactory signal. Host CI and required checks are still read for the head itself, `merge_pr` still merges with `--match-head-commit <head>`, the handback veto is unchanged, and **the QA gate is unchanged**: it still requires its own approval of the head. An identical-tree head therefore merges automatically only after QA has approved that head; what is saved is the TFactory run.

### D5. The watcher reports `verification_stale`; one fixed evidence line

`watch_and_finish` gains `stale_fn: Callable[[], Mapping[str, object] | None] | None = None`. At the final timeout return, when the gate was held and the task is not paused, it calls `stale_fn` once in a worker thread. A paused task keeps `paused_timeout` and no lookup runs.

The lookup gets at most the time the watcher has left, never less than 1 second and never more than 20 seconds. With no time left, or when the lookup runs out of time, the result is the plain timeout reason. So that there is time left in the normal case, polling stops 20 seconds before the deadline when `stale_fn` is given: the last sleep is shortened and the last poll happens then. The abandoned thread ends by itself, because every read in it has its own timeout. Decided by the manager on the owner's pre-approval of 2026-12-23.

 An answer with `compared == "different"` makes the result `reason: "verification_stale"` plus `verified_sha`, `head_sha` and `reverify` (a path or `None`), and one log line with the two validated SHAs. Otherwise the result is unchanged (`merge_gate_timeout`).

It is evaluated at the timeout, for the head the pull request has then, and not remembered from an earlier poll. It is also independent of the QA gate, which usually holds first when the head has moved.

`run_pr_endgame` supplies `stale_fn`: read the pull request head (`_pr_head`), call `stale_verification`, add `_reverify_path`. It never raises.

`verify_evidence_block` gains `stale: Mapping[str, object] | None = None` and appends, only when both SHAs are full 40-character hex:

`- Verification: stale (verified `<12 hex>`, head `<12 hex>`)`

Only the fixed label and two validated, truncated SHAs are rendered. The block is rewritten on later polls as today.

The watcher does not re-handoff by itself and keeps polling to its normal deadline, so a re-verification that lands in time still merges.

### D6. The manual merge refuses a stale head with HTTP 409 and merges the head it checked

`approval._open_pr` returns `(number, state, head_sha)` from the single `find_pr` lookup. In `merge_pull_request`, for every open pull request (a head GitHub did not return counts as unknown, so a verified task is refused):

- `stale_verification(...)` (repository from `tf_writeback._github_repo(project_path)`) says `"different"`: return `(False, <fixed sentence>)` and copy the two SHAs into the caller's optional `stale` out-parameter. Nothing is merged.
- it says `"unknown"`: return `(False, <another fixed sentence: the head could not be confirmed, try again>)` without filling `stale`. Nothing is merged and nothing is called stale.
- otherwise merge with `--match-head-commit <head>`, so the head that was checked is the head that merges. This binding applies to every manual merge of an open pull request, also for tasks without TFactory.

`merge_worktree` passes a dict and, when it comes back filled, returns `{"success": False, "error": ..., "reason": "verification_stale", "verified_sha", "head_sha", "reverify"}`; the existing `@honest_status` decorator makes that HTTP 409. `reverify` comes from `_reverify_path` and may be `null`; `error` then carries the `REVERIFY_BLOCKED` sentence of D3. Decided by the manager on the owner's pre-approval of 2026-12-23.

The manual path refuses when TFactory verified another commit and the head is not proven to carry the same tree. A task with no triaged TFactory result (a repository without TFactory, a task never verified, a delegated task whose pull request was never verified), or a TFactory that cannot be reached, merges as it does today. It also does not start requiring a pass: an admin merging a build that TFactory failed at this exact head is a human decision today and stays one.

## Alternatives rejected

- **A TFactory receipt with test-bundle, plan and environment digests** (the full idea in the issue): needs a TFactory change and a contract between two repositories. Follow-up.
- **Store receipts in `services/handback_receipt_store.py` or a new table**: nothing needs remembering; the verified SHA is read live at merge time.
- **Local `git rev-parse <sha>^{tree}`**: see D2.
- **Compare trees inside `tfactory_verdict`**: changes the fail-closed contract its callers rely on; the backend client has no GitHub runner.
- **Remember staleness from the last gate call** (first draft): the QA gate usually holds before the merge gate is asked, and the handback veto can skip the gate, so the remembered value could be missing or out of date. Found in the plan review.
- **Let the QA gate accept an identical tree too**: it would make the automatic path merge an identical-tree head with no new QA approval, but it loosens the independent-review gate. Owner decision, follow-up.
- **Always offer the re-handoff route** (first draft): it force-pushes the local build commit, which would overwrite a head that moved on GitHub (update-branch, a human commit). Found in the plan review. A handoff that fetches and verifies the remote head is a follow-up.
- **Automatic re-handoff on stale**: pushes and spends a TFactory run unasked. Follow-up.
- **A separate lookup in the route before `merge_pull_request`** (first draft): two lookups can disagree, leaving the merge unbound. Found in the plan review.
- **Guard the admin `POST /prs/{n}/merge` route**: not bound to a task, so there is no verified SHA to compare.
- **Report stale on the adopted-PR path** (`_finish_adopted_pr`): it marks a pull request ready and never merges. It gets the identical-tree reuse through D4; its reason string stays.

## Risks

- **Reuse loosens the TFactory signal by one case.** A pass is accepted for a head TFactory did not run when the tree is identical. Identical tree means identical files. The comparison fails closed, applies to `"pass"` only, and QA, CI and required checks are still read for the head.
- **No re-verify link when the branch and the pull request differ.** After update-branch or a human commit, `reverify` is `null`. The merge is still blocked with the reason, both SHAs and what to do first. This is the known gap against "re-verify link" in the issue.
- **Manual merges that worked now return 409** when the head is stale, or when GitHub cannot be read to compare the trees; an admin can retry or merge on GitHub.
- **The re-handoff route still force-pushes** (existing behaviour, not changed here). The link is issued only when the handover would use the present head, but a head that moves afterwards can still be overwritten by using the route. Binding the handover push to an expected head is a follow-up.
- **The watcher stops polling 20 seconds earlier** when it has a stale lookup to run. A verification that lands in those last seconds does not merge automatically.
- **Named follow-ups, not in this change:** the CFactory card status "verification stale", and the lockfile and environment digests of the issue (they need a TFactory receipt).
- **`--match-head-commit` on every manual merge**: GitHub refuses if the head moves between lookup and merge. The existing "GitHub refused it" message covers it.
- **Manual path is not fail-closed on an unreachable TFactory** (D6), by decision.
- **Extra requests**: one TFactory and up to two GitHub requests per poll while the verdict is missing and a triaged result exists; the same once at the timeout and once per manual merge.
- **Concurrent edits to `pr_endgame.py`** by other teams in this wave: hunks are small; rebase conflicts are possible.
- The frontend does not read the endgame `reason`. In background mode nobody reads the watcher's result, so the visible signals are the log line, the pull request evidence line (when QA let the gate run) and the 409 body.

## Verification

Commands run from the repository root, as CI does (`.github/workflows/ci.yml`, the two "Pytest co-located" steps):

- `PYTHONPATH=apps/backend apps/backend/.venv/bin/pytest apps/backend/pfactory/test_tfactory_verdict.py -q -o asyncio_mode=auto`: the new reader returns the SHA only for a triaged task with a valid SHA.
- `apps/backend/.venv/bin/pytest apps/web-server/tests/test_pr_endgame_merge_gate.py apps/web-server/tests/test_pr_verify_evidence.py apps/web-server/tests/test_merge_trailers.py apps/web-server/tests/test_merge_worktree_logger.py apps/web-server/tests/test_qa_gate.py -q -o asyncio_mode=auto` with new tests:
  - head moved after a pass, different tree, QA holding: no merge, `reason == "verification_stale"`, both SHAs, and the re-verify path when AIFactory holds the head, `None` when it does not;
  - different commit, same tree, pass, QA approving the head: merges that head;
  - same tree, pass, QA not approving the head: no merge;
  - same tree, fail: no merge;
  - `_same_tree` is `None` on a failed or malformed answer and on a short SHA (with no request made), `False` only for two valid different trees;
  - a failed tree lookup is never reported as stale and never reused;
  - the evidence line appears only with two full SHAs;
  - the reason follows the head the pull request has at the timeout, and a handback that appears after a stale poll does not merge;
  - manual merge: 409 with reason, SHAs and link when stale; 409 without the stale reason when the comparison is unknown; nothing merged in both; otherwise the merge carries `--match-head-commit`.
- `ruff check` and `ruff format --check` on the changed files; the pre-commit hook runs on commit.
