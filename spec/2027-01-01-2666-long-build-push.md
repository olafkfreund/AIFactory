---
status: approved
issue: 2666
intent: intent/2027-01-01-2666-long-build-push.md
---

# Spec: the Job keeps its branch in the object store, the server delivers it

## What happens today (checked on `dev`, 1f5689600)

**The token.** `github_app.refresh_loop` publishes a new token every 30 minutes (`github_app.py:355`, its comment names
this limit). `build_job_env` copies it into the Job once (`build_backend.py:493`). With one installation the Job starts
with 30 to 60 minutes; with an organisation map `runner_github_env` asks for at least 55.

**The wrong reason.** Three steps, the last two reproduced with a small test:

1. `run_terminal_completion` finds the marker, writes `human_review` / `branch_push_failed`, and returns `human_review`
   (`completion_orchestration.py:415-433`).
2. `_on_kubejob_build_done` hands that value to `_record_kubejob_terminal`, and `_update_plan_status` maps
   `human_review` to `PLAN_REVIEW` (`agent_service.py:690-694`).
3. So the reason becomes `plan_review` in both `task_control.json` and the plan. That write also removes the recorded
   plan approval (`task_control.py:220`).

**Why the card stayed at `dispatched`.** An event *was* sent, with the status `human_review`. CFactory does not read
that as an end: it is neither done nor failed. Its second way, the task list, maps only the reasons `completed`,
`awaiting_merge` and `errors` to a result (`adapters/aifactory.py`), so `plan_review` gave nothing. The marker
`.terminal_completion_emitted` was then written, so no later event would have been sent either.

## Design

### 1. The Job reports the result, and keeps what it cannot push

When the push in `maybe_push_workspace_branch` fails, the Job makes a git bundle of its branch without the commits that
origin has (`git bundle create <file> <branch> --not --remotes=origin`).

- Key: `build-bundle/<run id>`, beside the report. The run id is a random 128-bit value per dispatch.
- Limit: 100 MiB, checked in the Job and again on download. Above it, or with a changed LFS pointer, nothing is kept and
  the reason says "no copy was kept".
- **The Job always writes a report**, also after a good push: `{pushed: <sha>}`, or `{branch, reason, at, kind, kept,
  sha}`. `kind` is `expired` (401, bad credentials), `network` or `refused`. The bundle goes up first, the report last.
  The report uses the existing key `build-push-failed/<run id>.json`, so a Job that runs during the upgrade still fits.
- The refusal "agent-started processes survived" keeps no bundle. That tree is not trusted, as today.

### 2. One record per run on the server

Dispatch writes `build_delivery.json` in the task's folder: run id, `start_sha` (the commit the work folder starts
from, also for a resumed or adopted branch) and `state: building`. The states are:

| State | Meaning | A new start |
|---|---|---|
| `building` | the Job runs | refused by the existing check |
| `settling` | the Job ended, the delivery or the completion is not finished | refused, with this reason |
| `delivered` | the branch is on origin, `sha` says what | allowed |
| `failed` | given up, with the reason and whether a copy is kept | allowed |

`settling` is written *before* the job row becomes `done`. Today a restart between the two loses the completion for good
(`build_backend.py:_done`). Now the reconcile loop runs the completion for every record that is `settling` and due. This
is also the way for later tries and after a restart, so there is no second path.

- **A missing or unreadable report is "not known yet"**, never a success: the record stays `settling` and is tried again.
  After the last try the task fails with "the build left no delivery report". If a bundle exists, it says so.
- A damaged local record also refuses a start and is given up after the last try, so it cannot block for ever.
- A task without the file (dispatched before this change) behaves as today.
- Tries: at once, then after 1, 2, 4 and 5 minutes. The task is `in_progress` and no end event is sent. The gaps stay
  under the 10 minutes after which `reap_abandoned_tasks` calls a task dead.

### 3. The server delivers the bundle

New module `server/services/branch_delivery.py`. `deliver()` runs in a thread, **one at a time in the whole server**:

1. Read the expected branch from the server's own record (`task_branch.recorded_branch`, written at dispatch). Never
   from the bundle or the report. Refuse an unsafe name, the base branch, and the default branch of the remote.
2. Make an empty bare repository in a temporary folder that borrows the project's objects read-only. Nothing is checked
   out, so no hooks, filters or config of the project or the bundle run. Fetch the base and the task branch from origin.
3. Read the short text header of the bundle. Only one branch, with exactly the expected name, is accepted. Then
   `git index-pack --stdin --fix-thin --strict --max-input-size=100 MiB`. Damaged objects, a tree with a `.git` entry
   and missing commits end here.
4. Every git call on this data has a time limit and runs through `sh -c 'ulimit -v ...; ulimit -f ...; exec git ...'`:
   1 GiB memory, 200 MiB per file. This does the work of `prlimit` without a program that the image may not have, and
   without `preexec_fn`, which is not safe in a server with threads.
5. The new commit must **descend from `start_sha`**. An unrelated history is refused, also when origin has no such branch.
6. Push `<sha>:refs/heads/<branch>` without force. Git itself refuses when origin has commits that the work does not
   contain. Read the branch back and compare. When origin already has that commit, it counts as delivered, so a repeated
   try is safe. Write the commit to `build_sha` (the hand-over reads it).

Tried with git 2.56: a bundle of 1.4 MB that holds a 1.5 GB file was read in 4.6 s with 12 MiB of memory.

**The token is the one a new Job would get** (`runner_github_env`), not the server's strongest one. A deployment with a
narrow agent token keeps that limit, and a Job gains nothing by claiming that its token expired.

**Only `expired` and `network` are delivered automatically.** `refused` keeps the bundle and its own message: the server
would be refused too, or would walk around a rule.

**No extra content check.** The Job can push the same content itself with its own token, so the bundle adds no right.
What the normal push leaves out (an LFS refusal, surviving agent processes) is left out here too.

**By hand:** **Create pull request** (and Approve in CFactory, which calls the same route) first delivers a kept branch
of any kind. The pause check and the QA gate for exactly the imported commit run after step 5 and before the push, so a
refused request leaves origin unchanged. No new route or button.

### 4. The task and the event

- After a final failure `run_terminal_completion` returns `failed`, not `human_review`. `_update_plan_status` keeps the
  reason `branch_push_failed`, as it does for `qa_rejected`.
- The task (`reviewDetail`) and the event (`halt_reason`) get the same text, made in one function: a fixed sentence per
  category, whether a copy was kept, and the first line of git's message. That line goes through the existing
  `factory_common.secrets.redact` (user names in URLs, token shapes), without control characters, at most 300 long.
- The event has the status `failed`. CFactory reads `failed` as an end, so **the card leaves `dispatched`
  with the AIFactory change alone**.
- The fire-once marker gets a `:push` tag, like `:qa`, so a later delivery can still send `completed`.
- The task page gets a badge "Push failed" and shows the detail.
- Dispatch removes `build_push_failed.json`, so a new run never shows the reason of an earlier one.

### 5. The checkpoint for a question

`_checkpoint_question_branch` uses the same function: the push fails, the bundle is kept, the pause goes on. The server
delivers before it announces the question. If that fails, the question is still asked, and the dispatch after the answer
tries again. **The branch that the resume fetches must contain the delivered commit**; otherwise the dispatch is refused
with the reason. Without this check it could continue from an older checkpoint on origin and lose work silently. When
nothing could be kept, the build fails as today, but now with the reason of the push.

### 6. CFactory (its own issue, made now by cf-cards, released together; file names on its `dev`)

- a. `adapters/aifactory.py`, `_normalize`: map the reason `branch_push_failed` to `failed`. This is the second way, for
  a lost event. `qa_rejected` is missing there too.
- b. `card_intake.py`, `_settle`: `halt_reason` is shown only when the event has an `outcome`, which AIFactory never
  sends. Show it for the code stage too. Without this the card says `failed`, but not why.
- c. `card_intake.py`, `_settle`: a code stage that is `failed` ignores a later `completed`. Accept one for the same run
  when it is newer than the failure. Without this a card stays failed after a delivery by hand.

## Every place in a long Job that uses the token after the start

| Place | After one hour | In this change |
|---|---|---|
| `workspace_fetch.maybe_push_workspace_branch`, the push | fails, work lost | fixed |
| the LFS upload before that push | fails, only logged | refused with a clear reason |
| `coder._checkpoint_question_branch`, its push and LFS upload | the build fails | fixed, LFS as above |
| GitHub MCP server and `gh` in agent sessions (`build_job_env`) | the tool call fails | not changed, the work is safe |
| Copilot provider (`providers/factory.py:196`) | the session fails | not changed, seen as a normal build error |
| base branch and hand-over fetch (`worktree.py:701`, `:1253`) | runs in the first minutes | no change needed |
| question checkpoint of a build inside the server pod (no Job) | fails, the folder stays on disk | not changed |

Spec, clarification and correction Jobs get no GitHub token. The object store credential lasts the Job's whole deadline
plus one hour.

## Alternatives rejected

- **Give the Job a new token during the run.** The Job runs code that an agent wrote. A way to get new tokens makes a
  leaked one-hour credential a lasting one, and needs a new authenticated path into the server or a Secret that is
  rewritten. It also does not help when GitHub is down or the server restarts, and keeps no copy of the work.
- **Start the Job with a fresh token.** One line, and it moves the limit to 60 minutes. Longer builds still fail.
- **Always deliver from the server.** One path instead of two, but it changes every build that works today. It is a good
  next step: the Job would then need no right to write.
- **Upload the whole work folder.** Larger, and the server would have to trust a `.git` folder with config and hooks.
- **Sign the bundle.** The run id cannot be guessed, and with `AIFACTORY_SCOPED_JOB_S3` a Job cannot list or write
  another task's keys. With that flag off, a Job holds the bucket key and can already change any stored workspace.

## Risks

- The server now pushes what a Job wrote. Limited by O5 and by using the Job's own kind of token.
- Memory: one delivery at a time, up to 100 MiB for the download plus at most 1 GiB for git, in a pod limited to 4 GiB.
- A build that rewrote its own start commit is not delivered (step 5), while the Job's own push would accept it on a
  new branch.
- If the object store is down for more than 12 minutes after a build, the task fails although the branch may be on
  origin. Create pull request reads the report again and goes on.
- Kept bundles are never deleted today: no rule exists for the role `build`. A rule is a later choice in factory-gitops.
- `git fetch` for a large repository can take minutes. It runs in a thread, and each git call has a time limit.

## Verification

- O1: a real bare repository as origin, an expired token in the Job, delivery by the server, the branch has the commit.
  After the release: a build of more than one hour in the cluster.
- O2: first try fails, a new service object (restart) delivers from the store; a store that times out; a bundle without
  its report; a second start while the first delivery is blocked, and after a restart.
- O3: the reproduced case, through both functions: reason, detail, and the one event that was sent.
- O4: a checkpoint with a failed push, then resume; and resume is refused when origin lacks the delivered commit.
- O5: one test each for the wrong branch, the base branch, diverged commits, a damaged object, a missing base, too large,
  an unrelated history without a branch on origin; and by hand, a failed QA gate or a pause leaves origin unchanged.
- O6: a 403, a protected branch and a network failure: the kind, the message, and no automatic delivery for a refusal.
