---
status: approved
issue: 2173
spec: spec/2026-12-05-2173-gitlab-endgame-parity.md
tiers:
  1: "standard — new test file with fakes, plus one parametrize edit (done)"
  2: "heavy — changes the merge gate builder every auto-merge passes through (done)"
  3: "heavy — refactors the watcher that marks adopted GitHub PRs ready (done)"
  4: "heavy — security: new host path that must never merge and never run gh (done)"
  5: "heavy — security and concurrency: what may be marked ready"
  6: "light — changelog entry and one guide section"
reviewers:
  - agy (plan) # other provider reads the revised plan against the code before approval
  - agy (diff) # other provider than the implementer checks the diff against this plan
files:
  - apps/web-server/server/services/pr_endgame.py
  - apps/web-server/server/services/completion_orchestration.py # adopted GitLab head in the QA preflight
  - apps/web-server/tests/test_gitlab_pr_endgame.py
  - apps/web-server/tests/test_fleet_provider_propagation.py
  - apps/web-server/tests/test_pause_publish_guard.py # new _finish_adopted_pr signature
  - apps/web-server/tests/test_pr_endgame.py # new _finish_adopted_pr signature
  - CHANGELOG.md
  - guides/pr-endgame.md
  - intent/2026-12-05-2173-gitlab-endgame-parity.md
  - spec/2026-12-05-2173-gitlab-endgame-parity.md
  - plan/2026-12-05-2173-gitlab-endgame-parity.md
dependencies: []
---

# Plan: GitLab parity for the PR endgame (handover P5, W2b)

Line numbers are for `origin/dev` at `34e19b4b`. Re-locate by symbol name if
the file has moved; other teams edit `pr_endgame.py` in this wave.

Revision of 2026-12-24: steps 1-4 are implemented on this branch and merged
with `origin/dev` (the merge keeps dev's pause check and head re-read in
`_github_ready`). Steps 5 and 6 are new. The earlier steps 5 and 6 (hub
provider change and re-vendor) are removed and are a follow-up. Decided by the manager on the owner's pre-approval of 2026-12-23.

## Approved decisions (copied from the spec)

- D1. `run_pr_endgame` keeps `provider_not_github` for every provider except
  `github` and `gitlab`. For `gitlab`: `auto_merge = False`, the existing
  adopted-handoff check runs unchanged, then a new `_run_gitlab_endgame` takes
  over BEFORE `_split_repo`. The GitLab path runs **no subprocess**: no `gh`,
  no `git`. Scope limit: only branches already on the remote (the
  kubejob/packed build pushes; an adopted MR always has one). A co-mounted
  build without `WORKSPACE_URI` and without a TFactory handoff does not push:
  for such a GitLab task no MR is opened and the result is `create_pr_error`.
  Pushing from the control plane is a follow-up.
- D2. All GitLab calls go through
  `_get_project_provider(project_id, repo_ref=f"gitlab:{repo}")` and use only
  methods the vendored provider already has: `api_get`, `api_post`,
  `create_pr`. No vendored file changes in steps 1-4. The project id in URLs is
  `urllib.parse.quote(repo, safe="")` (nested groups stay whole).
- D3. `_finish_adopted_pr` becomes host-neutral: async callables `head()`,
  `ready(head)`, `label(name)`. GitLab `ready` posts a `/ready` MR note, then
  reads the MR back and is true only when it is not a draft and `sha` is still
  the verified head. GitLab labels are a quick-action note on the ISSUE
  endpoint (never `apply_labels` / `remove_labels`, which try the MR with the
  same number first). GitLab cannot mark ready conditionally on a SHA: when
  the read-back shows a not-draft MR on another head, a `/draft` note puts it
  back (best-effort) and the result is not ready. The remaining window is
  accepted, as on the GitHub path.
- D4. The gate is `_build_merge_gate(..., verdict_only=True)` with one new
  optional keyword argument, `evidence_host=(host_ci, write_evidence)`. When
  set: `host_ci(head)` is recorded as evidence only and no `gh` CI call runs;
  `write_evidence(block)` replaces the `gh pr edit` writer; and
  `writeback_base` is skipped, so the verdict is asked for the exact MR head.
  GitLab evidence is an MR note; the pipeline is the MR's `head_pipeline`.
- D5. Non-adopted GitLab task: open a draft MR with
  `create_pr(..., draft=True)`; on failure accept an existing MR only when
  exactly one open MR matches the source branch, the base and the same
  project and it is a draft; an unreadable head returns `head_unavailable`; an `expected_head`
  mismatch returns `head_mismatch`. `on_pr_opened` and the Copilot request
  are not called. `send_pr_attach` gets `gitlab:<path>`. Every line of the
  new MR description that starts with `/` gets a zero-width space (GitLab
  would run it as a quick action), and the read-back of a new or recovered
  MR must show the base as `target_branch`, the branch as `source_branch`
  and a draft, else `create_pr_error`.
- D5a. The completion preflight (`completion_orchestration.py:369-389`,
  `_check_gate`) reads an adopted GitLab MR head through a new
  `pr_endgame.gitlab_mr_head(project_id, repo, iid)` instead of `_pr_head`
  (`gh`). `qa_gate.check` is unchanged; an unreadable head still skips the
  endgame.
- D6. No GitLab approval by comment: this change reads no notes and calls no
  `check_permissions`. No vendored file changes, so the vendored provider stays
  equal to the pinned hub commit. The exact-member fix is a follow-up (hub
  first) and must land before anything reads a comment approval. Decided by the manager on the owner's pre-approval of 2026-12-23.
- D7. `ready(head)` (replaces the ready part of D3): read the MR; unreadable
  -> none (look again); refuse unless it is open (`state`) and `sha`,
  `source_branch` and `target_branch` are the verified head, the branch and the
  base; then, directly before the publish, paused -> none, nothing posted; post
  `/ready`; read again; true only when the MR is still open with the same three
  values and is not a draft; changed or unreadable -> `/draft`, false. Decided by the manager on the owner's pre-approval of 2026-12-23.
- D8. A paused task opens no MR (`reason: "paused"`, as the GitHub path
  returns). The gate does not call `_same_tree` (`gh`, #2171) for a non-GitHub
  host, so a head other than the verified commit holds. The report-only scope
  check (#2277) does not run for GitLab (follow-up). Decided by the manager on the owner's pre-approval of 2026-12-23.
- Out of scope (list as follow-ups in the PR): TFactory GitLab checkout and
  verdict posting (`specs.py:177`); PFactory `/approve` MR notes
  (`plan/stage_policy.py`); the hub provider's MR-before-issue behaviour in
  `add_comment` / `apply_labels` / `remove_labels`. Until the TFactory
  follow-up lands, a live GitLab MR ends at `factory:needs-human` (the gate
  cannot pass). That is expected.

## Common commands

Run from the worktree root, with a temporary `HOME` (the suite writes to
`~/.aifactory`):

```
export HOME=$(mktemp -d)
PYTEST="apps/backend/.venv/bin/python -m pytest -q -o asyncio_mode=auto -p no:cacheprovider"
```

Traps that apply to every step: never skip the pre-commit hook; never
`git stash`; guard every `cd`; commit trailers exactly as the wave rules give
them; keep the diff to this plan's `files:`.

## Steps

1. `apps/web-server/tests/test_gitlab_pr_endgame.py` (new) and
   `apps/web-server/tests/test_fleet_provider_propagation.py:147`: write the
   tests first and record them failing.
   - In `test_fleet_provider_propagation.py` change the parametrize at L147
     from `["gitlab", "azure_devops"]` to `["azure_devops", "bitbucket"]`,
     rename the test to `test_an_unsupported_host_cannot_reach_the_github_auto_pr_path`
     and add `assert runner.calls == []`. Fix the docstring's first sentence
     only as far as needed (GitLab now has its own path).
   - New file, imports as `test_fleet_provider_propagation.py:24-45` does
     (`from test_pr_endgame import CmdResult, FakeRunner`). Build a fake
     provider (a small class or `SimpleNamespace`) with:
     `provider_type = SimpleNamespace(value="gitlab")`;
     `async api_get(endpoint, params=None)` returning the next MR dict from a
     scripted list (repeat the last one), e.g.
     `{"iid": 7, "sha": HEAD, "draft": True, "head_pipeline": {"sha": HEAD, "status": "success"}}`,
     and a list for the `merge_requests` collection endpoint;
     `async api_post(endpoint, data=None)` recording `(endpoint, data)` and, for
     a body of `/ready`, flipping `draft` to `False` in the scripted MR unless
     the test says otherwise;
     `async create_pr(**kw)` recording `kw` and returning `{"number": 7}`.
   - Monkeypatch `server.routes.github._get_project_provider` with a function
     that records `repo_ref` and returns the fake; monkeypatch
     `pfactory.tfactory_client.tfactory_verdict` as
     `test_w2_approved_branch_handoff.py:271-279` does (`"pass"` only for
     `HEAD`); monkeypatch `pfactory.tfactory_client.send_pr_attach` to record
     its arguments (`:283-289`). Call
     `pe.run_pr_endgame(..., provider="gitlab", repo="group/sub/project", project_id="p1", auto_merge=True, runner=FakeRunner({}), background=False, trusted=None)`
     with a `tmp_path` spec dir holding
     `requirements.json = {"provenance": {"issue_number": 12}}`.
   - Tests:
     (a) adopted (`adopted_pr=7`): result `ok` true, `ready` true, `merged`
     false; `runner.calls == []`; recorded `repo_ref == "gitlab:group/sub/project"`;
     every recorded endpoint starts with
     `/api/v4/projects/group%2Fsub%2Fproject/`; exactly one `/ready` note on
     `merge_requests/7/notes`; one evidence note on the same endpoint whose
     body contains `host CI green: yes`; an issue note on `issues/12/notes`
     whose body contains `/label ~"factory:done"`; `create_pr` not called;
     attach called with `"gitlab:group/sub/project"`.
     (b) not adopted (`adopted_pr` omitted, no `task_metadata.json`,
     monkeypatch `pe._pr_title_body` and `pe.review_tier_note` as
     `test_org_installation_wiring.py:224-225` does): `create_pr` called once
     with `draft=True`, `source_branch`, `target_branch`; result `pr == 7`,
     `ready` true, `merged` false; `runner.calls == []`.
     (c) is the edited test in `test_fleet_provider_propagation.py`.
     (d) stale head: `api_get` returns `HEAD` on the first read and another
     SHA afterwards: no `/ready` note, `ready` false, issue note contains
     `/label ~"factory:needs-human"`. For every test that does not end ready,
     set `monkeypatch.setattr(pe, "_MAX_POLL_MINUTES", 0)` and
     `monkeypatch.setattr(pe, "_POLL_INTERVAL_SECONDS", 0.001)`: that is one
     loop iteration and a 1 ms sleep.
     (e) `/ready` accepted but the MR stays a draft (fake does not flip):
     `ready` false, `factory:needs-human`.
     (f) `expected_head` given and different from the new MR's `sha` in the
     non-adopted flow: `{"ok": False, "reason": "head_mismatch"}`, no `/ready`.
     (g) `project_id=None`: `{"ok": False, "reason": "provider_unavailable"}`,
     `runner.calls == []`.
     (h) head moves DURING ready: the fake's `/ready` handler flips `draft`
     to `False` and changes `sha`: a `/draft` note is posted after the
     `/ready` note, `ready` false, `factory:needs-human`, never
     `factory:done`.
     (i) verdict unavailable (fake returns `None`) with a `success` pipeline:
     one evidence note containing `Verdict: hold` and `Merge gate: held`, no
     `/ready` note, `ready` false, `factory:needs-human`. This is the
     expected live result until the TFactory follow-up.
     (j) verdict `pass` with `head_pipeline` `{"sha": HEAD, "status": "failed"}`
     and again with no `head_pipeline`: `ready` true, evidence note contains
     `host CI green: no`.
     (k) exact head: monkeypatch `server.services.tf_writeback.writeback_base`
     to raise `AssertionError`; run (a) again: it passes and the verdict fake
     recorded exactly `[HEAD]`.
     (l) recovery: `create_pr` raises. With one matching open MR
     (`source_branch`, `target_branch == base`,
     `source_project_id == target_project_id`) the flow continues with its
     `iid` (the fake MR is a draft); with two matches, one whose
     `target_branch` differs, or one that is not a draft, the result is
     `{"ok": False, "reason": "create_pr_error"}` and no note is posted; with `api_get` on the new
     MR raising, `{"ok": False, "reason": "head_unavailable"}`.
     (m) completion path: copy the scaffold of
     `test_qa_gate.py:590-680` (`test_completion_endgame_marker_skipped_on_failure_and_runs_later`,
     adopted case); `gather_pr_context` returns
     `{"worktree": tmp_path, "branch": ..., "base": "main", "repo": "group/sub/project", "provider": "gitlab", "adopted_pr": 17}`;
     patch `pe.gitlab_mr_head` with `AsyncMock(return_value="head-sha-1")` and
     `pe._pr_head` with a function that raises `AssertionError`; QA evidence
     approves `head-sha-1` as in that scaffold. Assert `run_pr_endgame` was
     awaited once with `provider="gitlab"` and `expected_head="head-sha-1"`.
     A second case with `gitlab_mr_head` returning `None`: `run_pr_endgame` not
     awaited.
   → verify by `$PYTEST apps/web-server/tests/test_gitlab_pr_endgame.py apps/web-server/tests/test_fleet_provider_propagation.py`:
   the new GitLab tests FAIL (they get `provider_not_github`), the edited
   refusal test passes. Keep the failing output as the `red` evidence for steps
   2-4. Do not commit a red test file alone: commit it together with step 4.
   Deps: none
   Traps: the pre-commit hook runs pytest, so a red test file cannot be
   committed on its own; a test that waits on a real 30 s poll means the fake
   is wrong, not that the timeout needs raising.

2. `apps/web-server/server/services/pr_endgame.py:2160-2250`
   (`_build_merge_gate`): add ONE keyword-only parameter after
   `verdict_only`:
   `evidence_host: tuple[Callable[[str], bool | None], Callable[[str], bool]] | None = None`
   (`(host_ci, write_evidence)`).
   - In `fetch()` L2185-2192: when `evidence_host is not None`, do not import
     or call `writeback_base`; `verified` stays `head`. Keep the
     `tfactory_verdict(spec_dir, spec_id, head=verified, vote=vote)` call and
     the `except ImportError` for both cases.
   - In `fetch()` (L2196-2203) replace the CI lines with:
     ```python
     if evidence_host is not None:
         ci = evidence_host[0](head)
     else:
         ci = None if verdict_only else host_ci_green(owner, name, head, runner=runner)
         if ci is True:
             ci = required_checks_green(owner, name, base, head, runner=runner)
     ```
   - At L2240-2244 replace the `write_verify_evidence(owner, name, pr, block, runner=runner)`
     call with
     `(evidence_host[1](block) if evidence_host is not None else write_verify_evidence(owner, name, pr, block, runner=runner))`.
   - Add one docstring sentence: `evidence_host` is for a non-GitHub host: no
     `gh`, no write-back mapping, the verdict is for the exact head.
   → verify by `$PYTEST apps/web-server/tests/test_pr_verify_evidence.py apps/web-server/tests/test_trusted_contract_merge.py apps/web-server/tests/test_merge_decision_reaches_the_merge.py apps/web-server/tests/test_pr_endgame_review_tier.py`
   (all pass, same counts as before the edit).
   Deps: none
   Traps: `required_checks_green` must stay inside the `else`: with
   `evidence_host` given and `host_ci` returning `True` it would otherwise run
   `gh`. `writeback_base` (`tf_writeback.py:92`) runs `git` and `gh` with its
   own `subprocess.run`, not the injected runner, so a `runner.calls == []`
   assertion does not catch it; test (k) does. With no new argument passed,
   behaviour must be byte-identical for GitHub. `ruff` enforces
   PLR0913; the function already carries the `noqa`.

3. `apps/web-server/server/services/pr_endgame.py:2278-2343`
   (`_adopted_issue_label`, `_finish_adopted_pr`) and its call site
   L2519-2521: make the watcher host-neutral.
   - Extract from `_adopted_issue_label` (L2284-2288) a helper
     `_provenance_issue(spec_dir: Path) -> int | None` that reads
     `requirements.json` and returns `provenance.issue_number` when it is a
     positive `int` (use `type(issue) is int`, as today), else `None`; never
     raises. `_adopted_issue_label` calls it; nothing else about that function
     changes.
   - New signature:
     ```python
     async def _finish_adopted_pr(
         pr: int,
         gate: Callable[[str], bool],
         head: Callable[[], Awaitable[str | None]],
         ready: Callable[[str], Awaitable[bool]],
         label: Callable[[str], Awaitable[None]],
     ) -> dict[str, Any]:
     ```
     Body: the same loop. `await label("factory:verifying")`;
     `current = await head()`; `verified = await asyncio.to_thread(gate, current) if current else False`;
     on success `if current != await head(): continue`;
     `if await ready(current): await label("factory:done"); return {...}`;
     otherwise as today (`break`, sleep, `factory:needs-human`, same return
     dicts). Keep the `shortcut:` comment on the GitHub wrapper instead of in
     the loop.
   - GitHub call site (L2519): build the three wrappers inline:
     `head=lambda: asyncio.to_thread(_pr_head, owner, name, adopted_pr, runner)`,
     `ready=lambda _head: asyncio.to_thread(mark_pr_ready, owner, name, adopted_pr, runner=runner)`,
     `label=lambda lbl: _adopted_issue_label(spec_dir, project_id, f"{owner}/{name}", lbl)`.
   - Add `Awaitable` to the existing `collections.abc` / `typing` import that
     already provides `Callable`.
   → verify by `$PYTEST apps/web-server/tests/test_w2_approved_branch_handoff.py`
   (passes UNCHANGED: `gh pr ready 88 --repo olafkfreund/AIFactory` seen,
   labels `factory:verifying` then `factory:done` on issue 2172).
   Deps: 2
   Traps: do not edit `test_w2_approved_branch_handoff.py`; if it needs an
   edit, the refactor changed behaviour. `asyncio.to_thread(...)` returns a
   coroutine, so the lambdas are valid `Awaitable` factories. The
   `noqa: PLR0913` on `_finish_adopted_pr` is no longer needed (5 params);
   remove it or ruff's unused-noqa rule may fail.

4. `apps/web-server/server/services/pr_endgame.py`: the GitLab branch.
   - L1634 area: add
     `def _is_gitlab(provider: str) -> bool: return (provider or "").strip().lower() == "gitlab"`.
   - L2391: change the refusal condition to
     `if not _is_github(provider) and not _is_gitlab(provider):`. Rewrite the
     comment above it (L2376-2390) in three lines: GitHub runs the `gh`
     endgame below, GitLab runs `_run_gitlab_endgame` (draft MR, verify,
     ready, never merge), anything else is refused. Directly after the refusal
     block add `if _is_gitlab(provider): auto_merge = False`.
   - Directly BEFORE `parts = _split_repo(repo)` (L2493) add:
     ```python
     if _is_gitlab(provider):
         return await _run_gitlab_endgame(
             spec_dir=spec_dir, spec_id=spec_id, trusted=trusted, branch=branch,
             base=base, repo=repo, expected_head=expected_head,
             review_tier=review_tier, review_tier_floor=review_tier_floor,
             project_id=project_id, adopted_pr=adopted_pr, runner=runner,
             background=background,
         )
     ```
     (The adopted-handoff block above it has already validated provider, repo,
     branch and base against the signed handoff and set `adopted_pr`.)
   - New `async def _run_gitlab_endgame(*, ...) -> dict` placed just above
     `run_pr_endgame`. Order of work:
     1. `ref = f"gitlab:{repo}"`. Add a small module-level helper
        `_gitlab_client(project_id: str | None, repo: str)` that returns the
        client or `None`: `None` when `not project_id`, when
        `_get_project_provider(project_id, repo_ref=f"gitlab:{repo}")` (lazy
        import from `server.routes.github`, as `_adopted_issue_label` does)
        raises, or when
        `getattr(client.provider_type, "value", str(client.provider_type)) != "gitlab"`.
        On `None` return
        `{"ok": False, "reason": "provider_unavailable", "provider": "gitlab", "repo": repo}`
        (log at info with `sanitize_log`).
        Also add the public
        `async def gitlab_mr_head(project_id: str | None, repo: str, iid: int) -> str | None`
        built on the same helper: one `api_get` of the MR, returns its `sha`
        when it is a non-empty `str`, `None` on any error. Never raises. It is
        what `completion_orchestration.py` calls (below).
     2. `pid = urllib.parse.quote(repo, safe="")`;
        `mr_path = lambda iid: f"/api/v4/projects/{pid}/merge_requests/{iid}"`.
     3. If `adopted_pr is None`: build `title, body` exactly as L2523-2533 does
        (`_pr_title_body`, `review_tier_note`, the path-floor note; move those
        lines into a tiny shared helper only if that is shorter than repeating
        them). `try: created = await client.create_pr(source_branch=branch, target_branch=base, title=title, body=body, draft=True); iid = created.get("number")`
        `except Exception`: look up
        `await client.api_get(f"/api/v4/projects/{pid}/merge_requests", {"source_branch": branch, "target_branch": base, "state": "opened"})`
        and keep only entries that are dicts with `source_branch == branch`,
        `target_branch == base`,
        `source_project_id == target_project_id` and
        `draft or work_in_progress` truthy (do not trust the server-side
        filter alone; an MR somebody already marked ready is not adopted,
        because a held verdict must leave a draft). Exactly ONE such entry:
        use its `iid`. Zero, more than
        one, or a failed lookup: return
        `{"ok": False, "reason": "create_pr_error", "error": str(exc)[:300]}`.
        `iid` must be a positive `int`, else `{"ok": False, "reason": "pr_not_created"}`.
        Then read the MR once inside a `try`: an error or a missing `sha`
        returns `{"ok": False, "reason": "head_unavailable", "pr": iid}`; when
        `expected_head` is set and the `sha` differs, return
        `{"ok": False, "reason": "head_mismatch", "pr": iid}`.
        Otherwise (adopted) `iid = adopted_pr`.
     4. Attach, best-effort, as L2498-2504 but with `ref` as the repo
        argument.
     5. Closures (all catch `Exception` and log at debug; none raises):
        ```python
        seen: dict[str, Any] = {}
        loop = asyncio.get_running_loop()

        async def head() -> str | None:
            try:
                mr = await client.api_get(mr_path(iid))
            except Exception:
                return None
            seen["mr"] = mr
            sha = mr.get("sha") if isinstance(mr, dict) else None
            return sha if isinstance(sha, str) and sha else None

        def host_ci(sha: str) -> bool | None:   # runs in the gate's worker thread
            pipe = (seen.get("mr") or {}).get("head_pipeline")
            if not isinstance(pipe, dict):
                return None
            return pipe.get("sha") == sha and pipe.get("status") == "success"

        def write_evidence(block: str) -> bool:  # worker thread -> loop
            try:
                asyncio.run_coroutine_threadsafe(
                    client.api_post(f"{mr_path(iid)}/notes", {"body": block}), loop
                ).result(60)
                return True
            except Exception:
                return False

        async def ready(verified: str) -> bool:
            try:
                await client.api_post(f"{mr_path(iid)}/notes", {"body": "/ready"})
            except Exception:
                logger.debug(...)            # the read-back decides
            try:
                mr = await client.api_get(mr_path(iid))
            except Exception:
                return False
            if not isinstance(mr, dict) or mr.get("draft") or mr.get("work_in_progress"):
                return False
            if mr.get("sha") == verified:
                return True
            # Ready on a head nobody verified: GitLab has no conditional
            # ready, so put it back.
            try:
                await client.api_post(f"{mr_path(iid)}/notes", {"body": "/draft"})
            except Exception:
                logger.debug(...)
            return False

        async def label(name: str) -> None:
            issue = _provenance_issue(spec_dir)
            if issue is None:
                return
            try:
                await client.api_post(
                    f"/api/v4/projects/{pid}/issues/{issue}/notes",
                    {"body": '/unlabel ~"factory:building" ~"factory:verifying" '
                             '~"factory:done" ~"factory:needs-human"\n'
                             f'/label ~"{name}"'},
                )
            except Exception:
                logger.debug(...)
        ```
     6. `gate = _build_merge_gate(spec_dir, spec_id, ("", repo), trusted, review_tier, review_tier_floor, False, runner, base, pr=iid, verdict_only=True, evidence_host=(host_ci, write_evidence))`.
     7. `coro = _finish_adopted_pr(iid, gate, head, ready, label)`; then the
        same `background` handling as L2522-2527 (`_BACKGROUND_TASKS`), returning
        `{"ok": True, "pr": iid, "watching": True}` or
        `{"ok": True, "watching": False, **(await coro)}`.
   - Add `import urllib.parse` if the module lacks it.
   - `apps/web-server/server/services/completion_orchestration.py:326-389`
     (the QA preflight, D5a). Add `_is_gitlab` and `gitlab_mr_head` to the
     `from .pr_endgame import (...)` list at L326-336. Just before
     `def _check_gate` (L369), and only when
     `ctx.get("adopted_pr") and _is_gitlab(ctx.get("provider", "github"))`,
     await
     `gitlab_mr_head(task_id.split(":", 1)[0] if ":" in task_id else "", ctx["repo"], ctx["adopted_pr"])`
     into a local `gitlab_head` (default `None`). In `_check_gate`'s
     `if adopted_pr:` branch (L373-384) use `gitlab_head` when the context's
     provider is GitLab, else the existing `_split_repo` + `_pr_head` lines
     unchanged. The non-adopted branch (`resolve_task_head`, local git) and
     the `qa_gate.check(spec_dir, head)` call do not change.
   - Update two stale comments: `gather_pr_context` docstring L2001-2003
     ("whether this GitHub-shaped endgame may run at all" -> names the GitLab
     path) and `completion_orchestration.py:650-652` ("refuses off GitHub" ->
     "GitLab gets its own draft-MR path; other hosts are refused").
     `merger.py:376` keeps skipping non-GitHub.
   - Update the `run_pr_endgame` docstring with one sentence on GitLab.
   → verify by `$PYTEST apps/web-server/tests/test_gitlab_pr_endgame.py apps/web-server/tests/test_fleet_provider_propagation.py apps/web-server/tests/test_w2_approved_branch_handoff.py apps/web-server/tests/test_pr_endgame.py apps/web-server/tests/test_pr_verify_evidence.py apps/web-server/tests/test_trusted_contract_merge.py apps/web-server/tests/test_org_installation_wiring.py apps/web-server/tests/test_copilot_review_request.py`
   (all pass), then `apps/backend/.venv/bin/ruff check apps/web-server/server/services/pr_endgame.py apps/web-server/tests/test_gitlab_pr_endgame.py`
   and `ruff format --check` on the same files. Commit steps 1-4 together or
   as 2, 3, then 1+4, each commit green.
   Deps: 1, 2, 3
   Traps:
   - Nothing on the GitLab path may call `runner`, `_split_repo`, `create_pr`
     (the module-level `gh` one), `mark_pr_ready`, `_pr_head`,
     `write_verify_evidence`, `host_ci_green`, `required_checks_green`,
     `request_copilot_review`, `watch_and_finish`, `merge_pr` or
     `on_pr_opened`. Test (a) asserts `runner.calls == []`.
   - Do not use `client.add_comment`, `client.apply_labels` or
     `client.remove_labels`: they fall through between the MR and the issue of
     the same number.
   - Do not use `client.fetch_pr` in the poll: it downloads the diffs each
     time.
   - The module-level name `create_pr` is the `gh` function; the provider
     method is `client.create_pr`. Do not shadow or mix them.
   - A quick-action-only note answers HTTP 202; `api_post` accepts it
     (`raise_for_status`). Do not check for 201.
   - Never log the client object or a response body verbatim; use
     `sanitize_log` for spec id, provider and repo (py/log-injection rule in
     this file).
   - `run_pr_endgame` must still never raise: every provider call above is
     inside a `try`.
   - `auto_merge = False` must be set before the `_handback_on_record` /
     `merge_disposition` block so no merge policy code runs for GitLab.
   - `_check_gate` runs in a worker thread (`asyncio.to_thread`); the provider
     is async. Read the GitLab head in the coroutine BEFORE the `to_thread`
     call, not inside `_check_gate`.
   - `_proj_id` is assigned at L428, after the preflight; do not use it there.
     An empty project id gives `None` -> `head_unavailable` -> endgame skipped,
     which is the fail-closed result.
   - `qa_gate.check` may call `writeback_base` when the reviewed head differs
     from the MR head. For a GitLab `origin` that runs one local
     `git remote get-url` and returns `None` (`tf_writeback.py:16` matches
     github.com remotes only), so no `gh` runs. Leave it.

5. `apps/web-server/server/services/pr_endgame.py`, tests first in
   `apps/web-server/tests/test_gitlab_pr_endgame.py`.
   - `_run_gitlab_endgame`: after the client check, `if adopted_pr is None and
     _paused(spec_dir): return {"ok": False, "reason": "paused"}`.
   - Replace its `ready()` with D7, using two small local helpers `read_mr()`
     (dict or none) and `unchanged(mr, verified)`.
   - `_build_merge_gate.fetch()`: look up `tfactory_verified_sha` only when
     `verdict is None and evidence_host is None`.
   - Tests: target, source or head changed before `/ready`; target or source
     changed during `/ready`; read-back fails; a closed or merged MR; one
     failed read before `/ready` is retried; a pause set during that read holds
     `/ready` until lifted; a pipeline of another commit is recorded as not
     green; paused adopted MR; paused new MR; another verified commit (the runner stays empty); no verdict (only
     the MR is read). `FakeGitLab` gains `on_ready`, `lose_read_back`, `gets`.
   → verify by the Tests command below; the new cases fail before the change,
   except the comment-approval and pipeline-commit guards.
   Deps: 4
   Traps: GitHub must not change: `_github_ready` and the `evidence_host is
   None` branches stay as they are. `_paused` is at the top of the module.

6. `CHANGELOG.md` (`## [Unreleased]`, `### Added`) and `guides/pr-endgame.md`
   (new section `## GitLab projects`): what the GitLab endgame does, that it
   never merges and reads no comment approvals, and its two limits (branch
   already on the remote; TFactory cannot verify GitLab yet).
   → verify by reading both against D1-D8.
   Deps: 5

## Post-merge

1. No deploy step. The first real GitLab task shows the draft MR, the evidence
   note and (until the TFactory follow-up) `factory:needs-human`.
2. The PR says "Part of #2173", not "Closes": the issue also names the hub
   exact-member fix and TFactory checkout.
3. Follow-up issues, if they do not exist:
   - Factory hub: exact-member `check_permissions` in
     `shared/factory-github/providers/gitlab_provider.py`, then re-vendor into
     AIFactory with a `HUB_SHA` bump (the earlier steps 5 and 6). Blocks any
     approval by MR note.
   - TFactory GitLab checkout and verdict posting.
   - PFactory `/approve` MR notes.
   - Hub provider MR-before-issue fallthrough.
   - Branch push and scope check for co-mounted GitLab builds.

## Tests

```
$PYTEST apps/web-server/tests/test_gitlab_pr_endgame.py \
  apps/web-server/tests/test_fleet_provider_propagation.py \
  apps/web-server/tests/test_w2_approved_branch_handoff.py \
  apps/web-server/tests/test_pr_endgame.py \
  apps/web-server/tests/test_pr_verify_evidence.py \
  apps/web-server/tests/test_trusted_contract_merge.py \
  apps/web-server/tests/test_merge_decision_reaches_the_merge.py \
  apps/web-server/tests/test_pr_endgame_review_tier.py \
  apps/web-server/tests/test_org_installation_wiring.py \
  apps/web-server/tests/test_copilot_review_request.py
```

Also, in `apps/web-server/tests/`: `test_pause_publish_guard.py`,
`test_qa_gate.py`, `test_pr_endgame_merge_gate.py`, `test_scope_check.py`,
`test_merge_paused_guard.py`, `test_completion_*.py`.

Expected: all pass. In CI: `factory-github drift` and the web-server pytest
job green.

## Rollback

Revert the AIFactory PR: GitLab tasks return to `provider_not_github`. No data
or schema changes, no vendored change.

## Draft review

The review below is of the first draft (2026-12-05), before the revision. Its
step numbers are the old ones (F6 is about the removed re-vendor step), and its
"re-approved" notes are about that draft. All three documents are draft now.

Codex plan review (`codex exec --sandbox read-only`, 2026-12-05), round 1:
NOT READY, 6 findings, all checked against the code by the designer.

- F1 [blocker] CONFIRMED: the completion preflight
  (`completion_orchestration.py:369-389`) reads an adopted PR head with
  `_pr_head` (`gh api`) before `run_pr_endgame`; an adopted GitLab MR would be
  skipped as `head_unavailable`. Fixed: D5a, step 4 preflight edit, test (m).
- F2 [blocker] CONFIRMED: `_build_merge_gate` calls `writeback_base`
  (`tf_writeback.py:92`), which shells out outside the injected runner and can
  replace the head with its parent. Designer's check: for a GitLab `origin` it
  stops after a local `git remote get-url`; still fixed, because the exact
  head should not depend on a remote URL regex: `evidence_host` skips it,
  test (k).
- F3 CONFIRMED (cause: spec): a push between the last head read and `/ready`
  can make an unverified head ready. Spec amended and re-approved: `/draft`
  on a moved head, remaining window accepted; test (h).
- F4 CONFIRMED: MR recovery after a failed create took the first MR of the
  branch, and the head read could raise. Fixed: exactly one match on branch,
  base and project; `head_unavailable`; test (l).
- F5 CONFIRMED: no test for the expected live hold or for pipeline
  independence. Fixed: tests (i) and (j).
- F6 CONFIRMED: step 6 compared against a possibly stale hub worktree. Fixed:
  the tree is materialized at `$NEW` with `git archive`.

Round 2 (final): NOT READY, 2 findings; F1, F2, F3, F5, F6 fixes confirmed
complete by the reviewer.

- R2-1 [blocker] CONFIRMED: a co-mounted build without `WORKSPACE_URI` and
  without a TFactory handoff does not push its branch
  (`apps/backend/core/workspace_fetch.py:183`), so `create_pr` has no source
  branch. Resolved by the option the reviewer offered: the plan and spec are
  explicitly scoped to branches already on the remote; that case returns
  `create_pr_error`; follow-up listed. Spec amended and re-approved.
- R2-2 CONFIRMED (F4 incomplete): recovery accepted an MR that was already
  ready. Fixed: recovery requires a draft; added to test (l).

The round limit (2) is reached; the round 2 fixes were not re-reviewed.
The diff review checks them.

Reviewer's UNVERIFIED items, still open: the 32-pass baseline (run by the
designer, not by the reviewer), and live GitLab quick-action behaviour through
the notes API (no live GitLab was used; recorded as a spec risk).

## Deviations

- The GitLab watcher's nested helpers (head, pipeline, notes, ready, label) became
  the class `_GitLabMR` in the same file, and an unused parameter was removed. The
  strict lint limits functions to 50 statements. Behaviour is the same.

## Evidence

- 1: apps/web-server/tests/test_gitlab_pr_endgame.py
- 2 red: `pytest tests/test_gitlab_pr_endgame.py` with the code of origin/dev → 38 failed
- 2: `pytest -n 4` on the files of `## Tests` → 822 passed, 1 skipped
- 3 red: `pytest tests/test_gitlab_pr_endgame.py` with the code of origin/dev → 38 failed
- 3: `pytest -n 4` on the files of `## Tests` → 822 passed, 1 skipped
- 4 red: `pytest tests/test_gitlab_pr_endgame.py` with the code of origin/dev → 38 failed
- 4: `pytest -n 4` on the files of `## Tests` → 822 passed, 1 skipped
- 5 red: `pytest tests/test_gitlab_pr_endgame.py` with the code of steps 1 to 4 → 14 failed, 24 passed
- 5: `pytest -n 4` on the files of `## Tests` → 822 passed, 1 skipped
- 6: CHANGELOG.md
- 6: guides/pr-endgame.md

## Review triage

- agy-plan r1: 1 finding
- agy-plan r1 F1 low [spec/2026-12-05-2173-gitlab-endgame-parity.md:229-231] vs [plan/2026-12-05-2173-gitlab-endgame-parity.md:20]: The spec's Verification section still lists `test_pr_en => fixed (20e4b5bfc3)
- agy-diff r1: 3 findings
- agy-diff r1 F1 medium apps/web-server/tests/test_gitlab_pr_endgame.py:362-427: `test_completion_reads_an_adopted_gitlab_head_without_gh[None]` passes even without the code change (on `o => fixed (3181932d66)
- agy-diff r1 F2 low apps/web-server/server/services/pr_endgame.py:2847-2853: `_GitLabMR._unchanged` uses `mr.get("state", "opened")`, which fails open if a GitLab MR response omits `"sta => fixed (3181932d66)
- agy-diff r1 F3 low CHANGELOG.md:5: Missing comma in `"passed the exact head the merge request is still open"` (should be `"passed the exact head, the merge request is still open"`). (ca => fixed (3181932d66)
