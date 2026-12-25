---
status: approved
issue: 2173
intent: intent/2026-12-05-2173-gitlab-endgame-parity.md
---

# Spec: GitLab parity for the PR endgame (handover P5, W2b)

## Design

All line numbers are for `origin/dev` at `34e19b4b`.

### D1. GitLab gets its own short endgame; other hosts stay refused

`run_pr_endgame` (`apps/web-server/server/services/pr_endgame.py:2346`) keeps
the `provider_not_github` refusal (L2391-2403) for every provider except
`github` and `gitlab`. For `gitlab`:

- `auto_merge` is forced to `False` before anything reads it.
- The existing adopted-handoff check (L2416-2436) runs unchanged. It already
  compares the provider and the bare repo with the signed handoff.
- Then, BEFORE `_split_repo` (L2493), control goes to a new
  `_run_gitlab_endgame` and never returns to the GitHub code below it.

The GitLab path runs **no subprocess at all**: no `gh`, and no `git` either.
The default runner puts a GitHub token in the child environment
(`project_github_env`), and whether a `git push` to a GitLab remote could
offer that token to the GitLab host was not checked, so the path does not
push. The build has already pushed the branch (the refusal message it replaces
says the same). If the branch is not on the remote, opening the MR fails and
the endgame returns `create_pr_error`.

### D2. Everything goes through the project's provider client

`_get_project_provider(project_id, repo_ref="gitlab:<path>")`
(`routes/github.py:1199`) returns the GitLab client with the project's own
token and base URL. Without a `project_id`, or when the client is not a GitLab
client, the endgame returns `{"ok": False, "reason": "provider_unavailable"}`.

Only methods the vendored provider already has are used, so this PR changes no
vendored file:

| Need | Call |
| ---- | ---- |
| MR head SHA, draft flag, pipeline | `api_get("/api/v4/projects/<id>/merge_requests/<iid>")`: fields `sha`, `draft` / `work_in_progress`, `head_pipeline` |
| open a draft MR | `create_pr(source_branch, target_branch, title, body, draft=True)` (`gitlab_provider.py:263`, the call `routes/pr.py:420` makes) |
| find the MR after a failed create (already exists) | `api_get(".../merge_requests", {"source_branch": ..., "target_branch": ..., "state": "opened"})`; accepted only when exactly one MR matches the branch, the base and the same project (not a fork) and it is a draft |
| mark ready | `api_post(".../merge_requests/<iid>/notes", {"body": "/ready"})` (quick action) |
| put back to draft | `api_post(".../merge_requests/<iid>/notes", {"body": "/draft"})` (quick action) |
| evidence | `api_post(".../merge_requests/<iid>/notes", {"body": <block>})` |
| issue labels | `api_post(".../issues/<iid>/notes", {"body": "/unlabel ...\n/label ..."})` (quick action) |

`<id>` is `urllib.parse.quote(repo, safe="")`, so `group/sub/project` becomes
`group%2Fsub%2Fproject` whole. `_split_repo` is never called for GitLab, so a
nested group is neither truncated nor refused as `no_repo`.

`api_get` on the MR is used instead of `fetch_pr` because `fetch_pr` also
downloads the diffs on every poll.

### D3. One watcher for both hosts

`_finish_adopted_pr` (L2306) becomes host-neutral: it takes three async
callables, `head() -> str | None`, `ready(head) -> bool` and
`label(name) -> None`, instead of `owner`, `repo` and `runner`. Its loop, poll
limits and return values do not change. The GitHub call site (L2519) passes
wrappers around `_pr_head`, `mark_pr_ready` and `_adopted_issue_label`, so the
GitHub behaviour is the same code path as today.

For GitLab:

- `head()` reads the MR and returns `sha`. It keeps the MR JSON for the
  pipeline evidence. Any error returns `None` (fail closed).
- `ready(head)` returns true, false (stop, `factory:needs-human`) or none
  (look again). In order:
  1. It reads the MR. An unreadable MR returns none. Unless the MR is open,
     `sha` is the verified head, `source_branch` is the task's branch and
     `target_branch` is its base, it returns false and posts nothing.
  2. A paused task returns none and posts nothing. The check is after the
     read, directly before the publish (same rule as GitHub).
  3. It posts `/ready` (an error is ignored; the read-back decides).
  4. It reads the MR again. Still open with the same three values, it returns
     true only when the MR is not a draft. With any of them changed, or an
     unreadable MR, it posts `/draft` (best-effort) and returns false.

  GitLab has no conditional ready. The window between step 2 and step 4 is
  accepted, as on the GitHub path. Decided by the manager on the owner's pre-approval of 2026-12-23.
- `label(name)` posts the quick-action note on the ISSUE endpoint. It does not
  use the provider's `apply_labels` / `remove_labels`, because those try the
  merge request with the same number first, and on GitLab issue 12 and MR 12
  are different objects. Best-effort, never raises.

### D4. The gate is the existing verdict-only gate

`_build_merge_gate(..., verdict_only=True)` (L2160) decides on the TFactory
verdict for the exact head, as it does for an adopted GitHub PR. Two optional
keyword arguments are added:

- `host_ci: Callable[[str], bool | None]`: when given, its answer is recorded
  as `host_ci_green` in the evidence, and neither `host_ci_green` nor
  `required_checks_green` (both `gh`) runs.
- `write_evidence: Callable[[str], bool]`: when given, it replaces
  `write_verify_evidence` (`gh pr edit`).

The two travel together as one keyword argument,
`evidence_host: tuple[host_ci, write_evidence] | None`. When it is set the
gate also skips `writeback_base` (`tf_writeback.py:92`, which shells out to
`git` and `gh` to map a TFactory test write-back commit to its parent): the
verdict is asked for the exact MR head. Write-back mapping for GitLab belongs
to the TFactory follow-up.

GitLab passes `host_ci` = "the MR's `head_pipeline` is for this head and its
status is `success`" (`None` when there is no pipeline), and `write_evidence`
= post the block as an MR note. The pipeline is evidence only; the verdict
alone decides, as on the adopted GitHub path. The evidence is a note, not a
description edit, because the provider has no PUT helper; the gate already
writes a block only when it changes.

The gate runs in a worker thread, so `write_evidence` calls the async provider
with `asyncio.run_coroutine_threadsafe(..., loop).result(...)`, the pattern
`_with_receipt_veto` (L2141) already uses.

### D5. Non-adopted GitLab task

Title and body are built as on the GitHub path (`_pr_title_body`, the
review-tier note, the path-floor note). A draft MR is opened. If the caller
passed `expected_head` and the new MR's `sha` differs, the endgame returns
`{"ok": False, "reason": "head_mismatch"}` and does not watch: the reviewed
commit is not what is on the remote. Then it continues as D3. The in-app
reviewer trigger (`on_pr_opened`) and the Copilot request are not called: both
are GitHub-shaped.

`send_pr_attach` is called with the qualified reference `gitlab:<path>`, never
the bare path, so TFactory cannot take it for a GitHub repository of the same
name.

### D5a. The completion preflight reads the adopted MR head from GitLab

Before `run_pr_endgame`, `completion_orchestration.py:369-389` (`_check_gate`)
reads the adopted PR head with `_split_repo` + `_pr_head` (`gh api`) and
refuses the endgame when `qa_gate.check` does not approve that head. For an
adopted GitLab MR the head comes from a new
`pr_endgame.gitlab_mr_head(project_id, repo, iid)` (provider client, never
raises, `None` on any error) instead. The QA check itself is unchanged, and an
unreadable head still skips the endgame (`head_unavailable`).

### D6. No approval by comment; exact-member lookup is a follow-up

This change adds no reader of GitLab notes and no caller of
`check_permissions`. Nothing in `apps/web-server/server` calls it, `auto_merge`
is forced to false before the human-approval path, and the gate is
verdict-only. So no GitLab comment can release anything.

The exact-member fix belongs in Factory
`shared/factory-github/providers/gitlab_provider.py` first and is then
re-vendored. It is a separate issue and must land before any code reads a
GitLab approval by comment. The vendored copy is not changed here, so it stays
equal to the pinned hub commit. Decided by the manager on the owner's pre-approval of 2026-12-23.

### D7. What `dev` gained since this spec

- Pause (#2385): a paused task opens no MR (`reason: "paused"`) and posts no
  `/ready`.
- Verified-commit tree reuse (#2171) asks `gh`. The gate skips it for a
  non-GitHub host, so a GitLab MR whose head differs from the verified commit
  holds.
- The scope check (#2277) is report-only and runs `git`; the GitLab path does
  not run it (follow-up). Decided by the manager on the owner's pre-approval of 2026-12-23.

## Alternatives rejected

- **Add `update_pr` / `api_put` to the hub provider and edit the MR title and
  description.** Cleaner API use, but it puts a hub PR, a re-vendor and a
  required-check pin in front of the whole endgame. Upgrade later if quick
  actions prove unreliable.
- **A separate GitLab copy of `_finish_adopted_pr`.** Two poll loops to keep
  in step; the stale-head rule would drift.
- **Reuse `create_pr` (push, then open) with the git part split out.** Runs
  `git` with a GitHub-token environment against a GitLab remote; see D1.
- **Use `apply_labels` / `remove_labels` for the issue.** Can label an
  unrelated merge request; see D3.
- **Make the pipeline a gate.** Not asked for; the adopted GitHub path is
  verdict-only too.
- **Fix the vendored copy directly.** The drift check forbids it.

## Risks

- **End to end, a GitLab MR will not become ready until TFactory can verify a
  GitLab head.** That is the TFactory follow-up. Until then the gate never
  passes, the MR stays a draft and the issue ends at `factory:needs-human`
  after the poll limit (20 minutes). That is the correct fail-closed result.
- Quick actions through the notes API (`/ready`, `/label`) were not run
  against a live GitLab. If `/ready` does nothing (old GitLab, missing
  permission), the read-back sees a draft and the result is `needs-human`.
  Label notes are best-effort.
- One evidence note is posted each time the evidence changes (normally one or
  two per run).
- **Scope limit: only branches that are already on the remote.** The
  kubejob/packed build pushes its branch (`core/workspace_fetch.py`,
  `maybe_push_workspace_branch`), and an adopted MR always has one. A
  co-mounted build without `WORKSPACE_URI` and without a TFactory handoff
  does not push; for such a GitLab task no MR is opened and the endgame
  returns `create_pr_error`. Pushing from the control plane needs a
  GitLab-safe credential environment first (D1); follow-up.
- `_finish_adopted_pr` is refactored: a mistake there would hit GitHub adopted
  PRs. `test_w2_approved_branch_handoff.py` covers it and must pass unchanged.
- The hub provider has the same MR-before-issue behaviour in `add_comment`,
  `apply_labels` and `remove_labels`. Not fixed here; follow-up.

## Verification

- New `apps/web-server/tests/test_gitlab_pr_endgame.py`, fake runner and fake
  provider:
  (a) adopted GitLab MR on `group/sub/project` -> ready, `merged` false, the
  runner received no command at all, the provider was asked for
  `gitlab:group/sub/project`, evidence note includes the pipeline result;
  (b) no adopted MR -> `create_pr(draft=True)` called once, then ready;
  (c) Azure DevOps and Bitbucket -> `provider_not_github`, no command;
  (d) head, source branch or target branch changes after the verdict -> no
  `/ready` note, not ready, `factory:needs-human`;
  (e) `/ready` posted but the MR is still a draft -> not ready;
  (f) head, source or target changes during `/ready`, or the read-back fails
  -> `/draft` posted, not ready;
  (g) verdict not available with a green pipeline -> hold evidence, still a
  draft, `factory:needs-human`;
  (h) verdict pass with a failed or missing pipeline -> ready (pipeline is
  evidence only);
  (i) write-back metadata present -> the verdict is still asked for the exact
  MR head;
  (j) create fails and two open MRs match the branch -> `create_pr_error`;
  (k) completion path: an adopted GitLab MR reaches `run_pr_endgame` without
  `_pr_head` (`gh`) being called.
- Unchanged and green: `test_w2_approved_branch_handoff.py`,
  `test_pr_endgame.py` (only its helper calls follow the new signature), `test_pr_verify_evidence.py`,
  `test_trusted_contract_merge.py`, `test_fleet_provider_propagation.py`
  (its refusal case moves from GitLab to Bitbucket).
- A paused task: no MR, no `/ready`. A verified commit other than the head:
  no `gh` call. No verdict: only the MR itself is read.
- `factory-github drift` green (no vendored change).
