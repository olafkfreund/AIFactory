# PR Endgame — auto-PR → Copilot review → merge → re-test

> Status: **opt-in, default OFF** · Added in v3.6.15 (#71 Phase 4) · Verified live 2026-06-10 (PR #10 on `aifactory-test`)

The PR endgame is the finish line of the closed PARR loop. On a **clean,
QA-passed build** AIFactory can open a pull request, request a GitHub Copilot
review, and — only on approval — merge it and re-run the tests. It is **off by
default** and degrades safely to a human-stop at every uncertain step.

## Feature flags

Toggle these **per project** from the Settings UI (Project Settings → General →
*Auto-open a PR* / *Auto-merge after Copilot approves*), or globally via env on
the web-server (`factory-gitops/apps/aifactory/manifests/manifests.yaml`). The
**per-project setting wins**; the env var is the fallback default. Both OFF by
default.

| Setting (UI) | Env / project `.aifactory/.env` | Default | Effect when on |
|---|---|---|---|
| Auto-open a PR | `AIFACTORY_AUTO_PR` | off | On a `COMPLETED` build: push the worktree branch, open a PR, request a Copilot review. Then **stop** for a human. |
| Auto-merge after Copilot approves | `AIFACTORY_AUTO_MERGE` | off | *Additionally*: merge + re-test **only after GitHub Copilot posts an APPROVED review**. |

`AIFACTORY_AUTO_MERGE` has no effect unless `AIFACTORY_AUTO_PR` is also on. The
UI toggle resolution is `is_auto_pr_enabled(project_path)` /
`is_auto_merge_enabled(project_path)` in `pr_endgame.py` (reads the project's
`.aifactory/.env`, then the global env).

### Configurable reviewer (`AIFACTORY_PR_REVIEWER`)

The merge gate's reviewer is selectable per-project (Settings → General → *Pre-merge
reviewer*), or via env. Values:

| Reviewer | How it gates | Credits |
|---|---|---|
| `aifactory` (default) | AIFactory's **own** review engine reviews the diff with the project's provider (Claude/Ollama) and the merge is gated on **its verdict** (read from `review_{pr}.json`). GitHub forbids self-approving the PR AIFactory opened, so we gate on the engine verdict, not a GitHub review event. | none beyond your Claude/Ollama usage |
| `copilot` | GitHub Copilot's review must be `APPROVED` (see below). | GitHub Copilot **code review** credits |
| `any` | Any `APPROVED` GitHub review (human or bot). | none |

`aifactory` is the default precisely because it needs no Copilot credits and rides
the same provider you build with (Claude now, Ollama later).

### Auto-feedback loop (changes-requested → fix → re-review → merge)

When the reviewer requests changes, the endgame doesn't just stop — it runs a
**bounded auto-fix loop** (`fix_fn`, ≤2 cycles): the findings are routed to the
QA-fixer (`apply_correction`), the fix is pushed to the PR branch, and the PR is
re-reviewed. It merges only once the re-review passes; after the cycle budget it
hands to a human (`needs_human_after_fixes`). A fixer failure stops immediately
(`fix_failed`). With no `fix_fn` wired, changes-requested is an immediate
human-stop. (The AIFactory reviewer's verdict vocabulary is `MergeVerdict`:
`ready_to_merge` ⇒ approve; `merge_with_changes`/`needs_revision`/`blocked` ⇒
changes; a non-empty `blockers` list also forces changes.)

Both watcher fixers (review findings and merge conflicts) run only in the task's
worktree, `.aifactory/worktrees/tasks/<task>`, never in the project's main
checkout. Changes the review fixer leaves uncommitted are committed there before
the push; new untracked `.env*` files, example files too, are left out. A fixer
that does not report a fix, leaves the branch or continues the rebase itself gets
nothing pushed. The assertion guard runs before anything is landed or pushed: a
fix that removes or weakens assertions counts as failed. In a stopped rebase a
conflicted test file must hold the changes of both the base branch and the pull
request; if that cannot be told, a person decides. What a failed review fixer
committed or left in the worktree is taken off the branch and kept under
`refs/aifactory/failed-fix/<task>/`; a refused conflict resolution is dropped with
the aborted rebase. Without
that worktree on the pull request's branch (for example a
task built as a Kubernetes Job), no fixer starts and nothing is rebased: the log
says why, a review finding ends the watch with `fix_failed` and a conflict ends
it with `merge_conflict_unresolved`.

A correction sent to `apply-correction` follows the same rule: its fixer runs in
the task's worktree or the call answers 409 (a TFactory hand-back run as a Job
uses its own clone). The server commits and pushes only after the assertion guard
passed. A hand-back fixer may commit on its own; a fix it committed in full stays
local and unpushed.

A paused task takes no correction: the call answers `409 task is paused`, except
to retry a rejected approval (another hold, such as a content scan, still
refuses). A redelivery of an accepted hand-back still answers `duplicate`. When
the pause is set while a correction fixer works, nothing is pushed and TFactory
is not told; the fix is taken off the task branch, kept under
`refs/aifactory/failed-fix/<task>/` and the task log says so. Uncommitted work in
the worktree, also a person's own edits, goes with it. After the pause is lifted,
send the correction again or take the fix from that ref.

An in-pod hand-back first moves uncommitted work already in the worktree, also a
person's own edits, off the task branch. A refused or failed fix is moved off the
same way. Both are kept under `refs/aifactory/failed-fix/<task>/`. List them with
`git for-each-ref refs/aifactory/failed-fix`, and restore one file with
`git checkout <ref> -- <path>`.

### When the merge does not go through

Only a pull request that GitHub reports as conflicting or behind its base is
rebased and pushed. Any other failed merge, such as a rate limit, is tried again
on the next poll. The branch is not touched, and a merge that keeps failing ends
the watch with `merge_failed`.

### A pull request that is already merged

A merged pull request counts for the task only when its head contains every
commit on the task branch, locally and on origin. If newer commits exist, Approve
says they are not merged, and the merger leaves the task's status unchanged.
Create pull request opens a new one for them. Without a worktree, push the branch
if needed and open it on GitHub. It can also fail to push when origin has
commits that the local branch lacks; update the local branch first. A deleted
remote branch or a squash merge does not change this.

If the pull request branch was rewritten elsewhere before the merge (Update
branch with rebase, or a force-push), the old local commits count as newer
although nothing is new. Do not create a new pull request then. Move the local
task branch to the pull request's head (`refs/pull/<number>/head`), in the
project checkout and in the task's clone, then Approve again.

One agent works in a task's worktree at a time. The endgame's fixer and conflict
fixer wait while a build or a correction fixer works; while they work, a
correction, Start, Recover and a plan approval that restarts the task answer
409. A claim whose control-plane replica died expires after two minutes.

While a build is queued or running or a fixer works, merge, discard, delete,
conflict resolution, the start of spec creation and the Copilot dispatch answer
409 too. Stop a queued task before you send it to Copilot. While a fixer works,
abort-merge and the hand-over to TFactory answer 409, and archive skips the task
with a reason. A merge, discard or Copilot dispatch also answers 409 when the job
store cannot be read. A spec that is being written holds the same claim until its
process ends, so other replicas treat it like a working fixer and refuse all of
the above. Stop works only on the replica that writes it.

For 59 minutes after a Copilot hand-over, no local build of the task starts:
Start and Recover with auto-restart answer 409 and change nothing, and plan
approval and auto-fix start nothing.

A delegation (the task or project setting) that assigns the issue counts as the
same hand-over, for Duo on GitLab too. Within those 59 minutes no second
assignment is made: Start and "send to Copilot" answer 409, and plan approval and
auto-fix report the task delegated without assigning again. So pressing Start does not retry a plan
comment that failed to post. Recover on an open delegation still resets the card;
it starts no build there anyway. Apply-correction with confirm is not refused: it
still starts a QA fixer, after a delegation as after a Copilot send.

A hand-over counts only when the provider's answer shows it. When GitHub answers
without Copilot among the assignees, or GitLab Duo has no token or answers 3xx or
4xx, nothing is recorded: the task stays in the backlog, its log says why, and
a Start or plan approval that hands over itself answers 409 (`dispatch-to-copilot` answers 502, or
`fallback: true`). Fix the cause and press Start to hand over again. To build it
here instead, set `metadata.enableDelegation` to `false`
(`PUT /api/tasks/{task_id}`); the portal has no control for this yet. A Duo 5xx
answer does not say whether a workflow started, so it still counts and the 59
minutes apply.

A resume after answered questions that is refused is not retried either: the
task goes to the backlog.

Where planning runs as its own Job, the refusal comes after Start has answered:
only the task log shows it. Auto-fix does not take up a refused issue again on a
later scan; it waits in the backlog until someone presses Start.

A fixer still running after two hours is cancelled. A watcher fixer that is
cancelled ends the watch with `fix_failed`. A fixer blocked in synchronous code
cannot be cancelled and keeps its claim until the server restarts.

### Copilot's review is a hard gate (it is not bypassed)

Auto-merge requires GitHub Copilot to have **actually reviewed and APPROVED** the
PR (`require_copilot=True`, the default). Copilot finds real problems, so its
verdict gates the merge:
- **Copilot APPROVED** → merge + re-test (when auto-merge is on).
- **Copilot CHANGES_REQUESTED** (or any reviewer) → human-stop, PR left open.
- **Copilot has not reviewed yet** → keep waiting; on timeout, human-stop. Never
  a blind merge, and never a merge on a *human-only* approval when
  `require_copilot` is set. A human approval alone does not satisfy the gate.

### Merge gate: head-bound verdict, deadline, required checks (#1766)

For a non-legacy task, the merge-time gate also requires:
- **TFactory tested this exact head.** TFactory's task API returns the commit it
  tested (`source_sha`). The verdict counts only when that equals the PR head.
  A missing `source_sha` (older TFactory) or any later push holds the merge
  until TFactory re-tests.
- **The base branch's required checks are green on the head.** The gate reads
  them from branch protection and rulesets. A required check that has not
  posted yet keeps it waiting. If the token cannot read them, the merge holds
  and the log says `cannot read the required checks of <base>`.
- **A wall-clock limit.** The watcher stops at `max_minutes` (about 20) however
  slow GitHub or TFactory are.

Recommended: list the CI checks (and TFactory's check, where it posts one) as
required status checks in branch protection or a ruleset, so GitHub enforces the
same rule for every merge, not only the endgame's.

## GitLab projects

With `AIFACTORY_AUTO_PR` on, a GitLab task gets a shorter endgame. It uses the
project's GitLab connection, never `gh`:

- A branch that exists only in the worktree (a co-mounted build) is first pushed
  with the project's GitLab token. Only the task's own `aifactory/<spec>` branch
  is pushed, only to the project's configured `gitRepo`, and never forced. It is
  skipped, and the log says why, when no token or `gitRepo` is configured, the
  checkout's `origin` is not an https URL of the same project, the branch uses
  LFS or has nothing new, the checkout's git configuration changed during the
  build, or its `shallow` file is not a plain list of commit ids. A failed push
  logs only git's exit code, not its message. A handed-over merge request's branch is never pushed.
- A skipped or failed push is not retried, and tasks already stopped at
  `create_pr_error` stay there. Push the branch and open the merge request by
  hand. The token needs the `api` scope (it also opens the merge request) and
  at least the Developer role.
- A draft merge request is opened (or the handed-over one is used).
- The verify evidence is posted as a merge request note. The pipeline result is
  recorded there and does not decide.
- The merge request is marked ready only when TFactory passed its exact head, it
  is still open, and the head, source branch and target branch are the same. If any of them
  changes while it is marked ready, it goes back to draft.
- It is never merged automatically, whatever `AIFACTORY_AUTO_MERGE` says, and
  approvals by comment are not read. A person merges it.
- A paused task pushes nothing, opens no merge request and marks none ready.

Limits: LFS and SSH remotes are not pushed, and TFactory cannot verify a
GitLab project yet, so the issue currently ends at `factory:needs-human`.

## Flow

```
build COMPLETED (clean)
  └─ gather_pr_context  (worktree branch + repo; skip if missing)
     └─ create_pr        gh auth setup-git → git push → gh pr create
        └─ request_copilot_review   (best-effort)
           └─ watch_and_finish  (poll the review verdict, bounded ~20 min)
              ├─ APPROVED + AIFACTORY_AUTO_MERGE → merge (squash) → re-test (TFactory)
              ├─ CHANGES_REQUESTED        → human-stop (PR left open)
              ├─ review timeout           → human-stop (PR left open)
              └─ merge conflict / no repo → human-stop (PR left open)
```

Code: `apps/web-server/server/services/pr_endgame.py`, wired into the completion
hook in `agent_service.py` (the terminal `COMPLETED` branch), guarded by a
fire-once `.terminal_side_effects_done` marker in the spec dir.

## The merger: landing work the endgame never reached

**User story.** *As the person reviewing the factory's output, I want every
finished build to reach me as a pull request, and each task's board status to
say what happened to that PR, so I never have to go looking in worktrees for
work that was done and then forgotten.*

The endgame above runs only on a clean, QA-approved build. Anything else used
to stop at "branch in a worktree". On the co-mount path the build commits
locally and never pushes, so the work was invisible. In September 2026 five
tasks sat for a week holding 2-10 real commits each (Factory#2586).

The merger (`apps/web-server/server/services/merger.py`) is the landing path for everything
else. For each task it:

1. **Looks up the branch's PR in every state.** An open PR is left alone. A
   merged or closed PR is a decision already made, so no second PR is opened.
2. **Measures the work where it actually is**, whichever of the local and
   origin branch contains the other. If the two have diverged, the task is
   skipped with `diverged` and nothing is force-pushed. If the branch cannot
   be found or fetched, the result is `unmeasurable`, never "empty".
3. **Pushes and opens a PR** if there is unmerged work and `AIFACTORY_AUTO_PR`
   is on. The PR body states what was and was not verified: it is a review
   surface, not a certificate.
4. **Makes the task's status follow the PR**, only for tasks in
   `human_review`. A status a person set is never overwritten.

| PR state | Task becomes |
|---|---|
| open (new or existing) | `human_review` / `awaiting_merge` ("PR Open") |
| merged, and it contains the branch head | `done` |
| merged, newer commits on the branch or not confirmed | unchanged |
| closed without merging | `human_review` / `pr_closed` ("PR Closed") |
| no work to land | `human_review` / `no_work` ("No Work Produced") |
| could not measure | unchanged |

**It never merges.** `AIFACTORY_AUTO_MERGE` is not read by the merger.

### When it runs

- **At the end of every completed build**, after the endgame. After an endgame
  PR it just records `awaiting_merge`. Failed builds are left to the sweep.
- **On a periodic sweep** (optional), which catches failed builds with real
  work, builds from before 3.6.82, and a build-end call that errored.
- **On demand:** `POST /api/maintenance/merger/run?dry_run=false` (member role).
  `GET /api/maintenance/merger` reports what it would do and opens nothing.

### Options

| Variable | Default (unset) | Effect |
|---|---|---|
| `AIFACTORY_AUTO_PR` | off | Unset: no PR is opened. A task that would need one is skipped as `auto_pr_disabled`, with no status write. Tasks that already have a PR (open, merged or closed) still get their status synced. |
| `AIFACTORY_MERGER_SWEEP` | off | Unset: no periodic sweep. Build-end landing still happens. |
| `AIFACTORY_MERGER_SWEEP_DRY_RUN` | `true` | Anything except exactly `false` is report-only: the tick is logged, and nothing is pushed, opened or written. |
| `AIFACTORY_MERGER_SWEEP_INTERVAL_S` | `900` | Seconds between ticks. Zero or non-numeric falls back to 900. |

Recommended rollout: enable the sweep report-only, read one `merger-sweep {...}`
log line, and flip `DRY_RUN` to `false` only when the report is what you
expect.

### Is the sweep alive?

The loop runs inside the web-server pod, not as a CronJob: the spec tree is on
a ReadWriteOnce volume, so a separate pod could see nothing and still report
success. `job-watchdog` therefore cannot see it. Check
`GET /api/maintenance/merger`: `last_tick_at` advances once per interval, and
`null` means it has never ticked.

## Safety properties

- **Default OFF** — inert until a flag is explicitly set.
- **Human-stop is the default outcome** — `CHANGES_REQUESTED`, a review timeout,
  a merge conflict, or a missing repo all leave the PR open for a person.
  `CHANGES_REQUESTED` dominates `APPROVED`.
- **Never force-merges** — `gh pr merge` is only called on a clean `APPROVED`
  verdict and only when `AIFACTORY_AUTO_MERGE` is on.
- **Fire-once** — the `.terminal_side_effects_done` marker prevents duplicate
  PRs across the two completion call paths.
- **Best-effort** — any failure is logged and never blocks task completion.
- Unit-tested in `apps/web-server/tests/test_pr_endgame.py` (16 tests: flag
  gating, verdict parsing, merge-only-on-approved, timeout/human-stop, full
  chain, repo resolution).

## Prerequisites

1. **A pushable GitHub repo** for the project (resolved from `requirements.json`
   `githubIssue.repo`/`github_repo`, else the worktree's `origin` remote).
2. **gh authenticated in the pod** (`GITHUB_TOKEN`). `create_pr` runs
   `gh auth setup-git` so the raw `git push` can authenticate.
3. **GitHub Copilot _code review_ enabled for the repo/org** — see the known
   limitation below.

## Known limitation — Copilot code review must be enabled

`request_copilot_review` issues the documented request and GitHub accepts it
(HTTP 200), but **Copilot only posts a review if Copilot *code review* is enabled
for that repository/organization** (a GitHub plan + setting, not controlled by
AIFactory). When it is not active, no review is produced; the watcher then polls
`pending` until it times out and hands the PR to a human (the safe fallback).

This means the **review → auto-merge** leg cannot run end-to-end until Copilot
code review is actually active on the target repo. The auto-PR + human-stop legs
work regardless. Verified live: task 014 opened PR #10 on `aifactory-test`
(open, not merged) — but no Copilot review appeared, confirming this dependency.

To enable Copilot code review: GitHub repo/org **Settings → Copilot → Code
review** (requires a qualifying Copilot plan). Once active, re-run a clean build
with `AIFACTORY_AUTO_PR=true` (and `AIFACTORY_AUTO_MERGE=true` to close the loop).

## Operational note — deploy downtime

AIFactory currently runs as a **single replica with a `Recreate` deploy
strategy**, so each deploy has a ~1-2 minute window where the portal returns 502
while the new pod pulls its image and runs init containers. Toggling these flags
is a deploy and incurs that window. Switching to `RollingUpdate` with
`maxUnavailable: 0` (and ≥2 replicas) would make it zero-downtime.
