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
- `ready(head)` posts the `/ready` note, then reads the MR again and returns
  true only when the MR is not a draft AND `sha` is still the verified head.
  An error from the note is ignored; the read-back decides. GitLab has no
  "mark ready only if the head is X" call, so a push that lands between the
  last head read and the note can make an unverified head ready. When the
  read-back shows a not-draft MR on another head, a `/draft` note puts it
  back (best-effort) and the result is not ready, `factory:needs-human`. The
  remaining window (seconds, and only if `/draft` also fails) is accepted, as
  it is on the GitHub path (`shortcut:` comment at L2324).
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

### D6. Exact-member lookup (hub first)

`check_permissions` in Factory
`shared/factory-github/providers/gitlab_provider.py:781` changes to:

1. empty username -> `none`;
2. `GET /api/v4/users?username=<name>`, keep the entry whose `username` equals
   the name case-insensitively, else `none`;
3. `GET /api/v4/projects/<id>/members/all/<user_id>`; not 200 -> `none`;
4. a member whose `state` is present and not `active` -> `none`;
5. map `access_level` as today (>=40 admin, >=30 write, >=10 read).

This ships as a separate Factory PR with its test. AIFactory re-vendors the
file and bumps `HUB_SHA` in `.github/workflows/factory-github-drift.yml` only
after that PR is on hub `main`, because the drift job requires the pin to be on
`main`. Nothing in the AIFactory endgame calls `check_permissions`, so the two
parts are independent.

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
  (d) head moves between the gate and the re-read -> no `/ready` note, not
  ready, `factory:needs-human`;
  (e) `/ready` posted but the MR is still a draft -> not ready;
  (f) head moves during the `/ready` request -> `/draft` posted, not ready;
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
  `test_pr_endgame.py`, `test_pr_verify_evidence.py`,
  `test_trusted_contract_merge.py`, `test_fleet_provider_propagation.py`
  (its refusal case moves from GitLab to Bitbucket).
- Factory: a provider test where `/users` returns only `annabel` for `ann`
  -> `none`, and an exact match -> the mapped level.
- `factory-github drift` green on the AIFactory PR (no vendored change), and
  green again after the re-vendor with the new pin.
