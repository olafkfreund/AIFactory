---
status: approved
issue: 2173
intent: intent/2026-12-25-2173-gitlab-local-branch-push.md
---

# Spec: GitLab co-mounted builds get their merge request

## Design

`_push_gitlab_branch` in `apps/web-server/server/services/pr_endgame.py`, called
by `_run_gitlab_endgame` before `_gitlab_open_mr`, for a new (not adopted)
merge request only. It is best effort and never fails the endgame; opening the
merge request and the existing head check decide the result.

- D1. Push only with the provider client's token and base URL, the pair the API
  calls already use. No token: no push. The task's repo must equal the
  project's `gitRepo` setting (case ignored); unset: no push. The task's files
  name the repo, so they alone must not choose where the token writes.
- D2. The worktree's `remote.origin.url` must be an https URL of the same host
  and project as `{base_url}/{repo}.git` (userinfo and `.git` ignored; a query,
  a fragment or a port written on one side only means no push). This
  stops code from a checkout of another project being sent there.
- D3. The worktree's `.git/config` is agent-writable. The push runs in a fresh
  temporary bare repository that borrows the worktree's objects (alternates, and
  a checked copy of the `shallow` file when present), with `GIT_CONFIG_GLOBAL` set to the null
  device, `http.followRedirects=false` and `credential.helper=` (a system helper
  must not see or store the token). `GIT_SSL_CAINFO` is set from `SSL_CERT_FILE`
  when unset, because the chart sets only the latter for a private CA.
  Git calls made in the worktree set `GIT_NO_LAZY_FETCH=1` and
  `GIT_NO_REPLACE_OBJECTS=1`, and `merge_driver_pins` runs first: a changed git
  configuration means no push. The `shallow` file is agent-writable: it is
  copied only when it is not a link, is a regular file of at most 64 KiB and
  holds only 40-hex lines; anything else means no push. Git's output is never
  logged, only its exit code, because it can quote lines of files in the
  checkout (for example `objects/info/alternates`).
- D4. The token goes through the existing `_git_askpass_env` (user `oauth2`).
  It is in no argument and no environment variable.
- D5. Push only the branch `aifactory/<spec_id>`, never one equal to base, so
  the agent cannot make the push write `main`; the name must also pass
  `_safe_branch`. Push `expected_head` when given (a full 40-hex id, else no
  push), else the local branch tip. No local
  branch or unknown commit: no push (the build job pushed it). No `--force`.
- D6. A branch whose tree sets `filter=lfs` is not pushed: there is no LFS
  upload for GitLab, and pointers without objects are worse than no push.
  Nothing new is not pushed either: the commit is already what
  `origin/<branch>` names (the build job pushed it) or is already in
  `origin/<base>`.
- D7. A paused task pushes nothing (checked again directly before the push). A
  pause during the push stops the endgame before the merge request.

Documentation: `guides/pr-endgame.md` and `CHANGELOG.md`. No API change.

Decided by the manager on the owner's pre-approval of 2026-12-23: D1 to D7.

## Alternatives rejected

- Reuse `create_pr`'s git part: it runs in the worktree with a GitHub token
  environment.
- `git push origin` from the worktree with askpass: `url.*.insteadOf`,
  `http.proxy` or `http.sslVerify` in the worktree config could take the token.
- `authed_push_url`: it offers no credential to any host but github.com.

## Risks

- A server with a proxy or CA set only in its user-level git config loses it for
  this push. System config and environment variables still apply. The push then
  fails as today, with a warning in the log.
- The agent can rewrite the worktree's `.git` pointer and so choose which local
  objects are pushed to this project. The GitHub path has the same property.
- `GIT_NO_LAZY_FETCH` needs a recent git (2.39.4 or later, by release notes);
  the runtime image's git was not checked.
- SSH-cloned GitLab projects are still not pushed.
- A project without `gitRepo` in its settings is not pushed.
- A handed-over `source_branch` that is not `aifactory/<spec_id>` is not pushed.
- A skipped or failed push is not retried.
- The log of a failed push has no git message, so the cause (token scope,
  rejected ref, TLS) is found by pushing by hand.
- Opening the merge request still takes the repo from the task files (merged
  code, API only). Listed as a follow-up.

## Verification

In `apps/web-server/tests/test_gitlab_pr_endgame.py`, with real git and a bare
repository as GitLab:

- O1: `test_local_only_branch_is_pushed_before_the_mr_opens`
- O2: `test_push_ignores_the_worktree_git_config`, the `other_origin`,
  `ssh_origin`, `bad_origin`, `http_host`, `other_project` and
  `no_configured_repo` cases, and the token, redirect, helper and CA asserts
- O3: `test_push_never_overwrites_the_remote_branch`,
  `test_push_sends_the_verified_commit_not_a_later_tip`
- Hostile input: `head_not_a_sha`, `origin_query`, `origin_fragment`,
  `shallow_link`, `shallow_long_line`, `shallow_too_big`,
  `test_a_shallow_fifo_is_not_read`, `test_git_output_is_never_logged`
- O4: `test_push_is_skipped` and all existing tests of the file
- D5: `main_branch`, `branch_is_base`; D6: `lfs`, `lfs_nested`; D3 shallow:
  `test_a_shallow_checkout_is_pushed`; D3 git guards:
  `test_a_missing_object_is_never_lazy_fetched`, `lfs_replaced`, `config_drift`;
  D6 nothing new: `already_pushed`, `no_commits`; D7:
  `test_a_pause_around_the_push_stops_the_endgame`
