## [Unreleased]

## 3.34.2 - 2027-01-02

### Fixed

- A correction of an app with a committed environment is published with fresh lock files. A fix that added a dependency used
  to go out with the old lock, which TFactory refuses. When the lock cannot be made, the fix is kept and not pushed, and the
  task's log says why. The checks also refuse a `flake.lock` that does not fit its `flake.nix`. (#2692)

## 3.34.1 - 2027-01-02

### Fixed

- A new app gets its committed environment also when AIFactory plans the build itself. The request of the contract used to
  be lost, and TFactory then stopped because `flake.lock` was missing. A `flake.nix` that the coder wrote without a lock is
  replaced. (#2691)

## 3.34.0 - 2027-01-02

### Added

- An app with a committed environment also gets a `Dockerfile` and a `.dockerignore`, so its tests run the same way in a
  container. With `AIFACTORY_APP_CI=1` it gets a GitHub workflow too, which runs them on Linux (x86 and ARM) and macOS. Files
  that the app already has are never changed. The setting is off by default. (Factory#4091)

## 3.33.0 - 2027-01-02

### Added

- `nix develop` has the Python and Node versions of the image, the same on every computer, and `bootstrap-venv` installs
  the package versions of `requirements.lock`. CI tests with those versions too. `nix-shell` gives the same shell.
  (Factory#4091)
- A build can commit the app's environment: `flake.nix`, `flake.lock` and the language's lock file, and its final checks
  install from them. Only when the plan asks for it with `environment.provisioning.committed`, which no plan does yet.
  (Factory#4091)

### Fixed

- The secret scanner no longer takes part of a package hash for a Twilio key, which refused commits of lock files with
  hashes. (Factory#4091)

## 3.32.1 - 2027-01-02

### Fixed

- A gate that runs as a Job survives a short outage of the cluster's API server: failed calls are tried again for about
  half a minute. One server error used to fail the gate. (#2677)
- CI tests the service on Python 3.15, the version the image ships; one job stays on 3.12 (Factory#4000).
- UI: the Settings header shows the project name, not the pod path; opening Chat no longer saves an empty session; small badges use the caption size; toggles and chat buttons have names; board card titles and Preferences descriptions wrap. (#2198)

## 3.32.0 - 2027-01-02

### Fixed

- Web-server tests pass when a file runs alone and in any order: each test gets its own agent service. (#2671)
- A Python 3.11 project's final checks run on 3.11 from the pinned nixpkgs. A version the pin does not have ends
  the build before coding and names the ones that work; an exact patch runs the pinned one and says so. The checks
  fail when their Python is outside the project's `requires-python`, and see the packages of the shell. (#2649)
- A rerun of an old release can no longer tag or push it over a newer one, and only one release runs at a time.
  Only plain `x.y.z` versions are released. (#2670)
- The reviewer rejects an app that breaks a requirement stated anywhere in the spec, not only in the numbered
  acceptance criteria. (#2663)
- A test run that exits non-zero now counts as failed in the test evidence, also when it prints no failure word.
  Failed commands were not recorded at all, so an earlier green run stayed the last one. (#2644)
- The signature checks after signing wait up to a minute for the registry, and the Release workflow can be
  rerun when the tag is on the same commit and has no release yet.
- The answer to a coder's question reaches the step that asked it, also in a parallel worker. A worker's second question
  is no longer lost. (#2624)
- A terminal session that nobody watched no longer leaves a process behind when it ends. (#2668)
- A build that runs longer than its GitHub token keeps its work. When the build Job cannot push, it keeps a copy of the
  branch and the server delivers it, also after a restart. If that fails for good, the task says "Push failed" with the
  reason, and CFactory gets a `failed` event instead of none. A stop for a question is covered too. Not covered: a Job
  that is killed, work over 100 MiB, and changed Git LFS files. (#2666)

## 3.31.3 - 2027-01-01

### Fixed

- The final checks of a Rust project get enough disk (6Gi instead of 2Gi) and are no longer evicted. When Kubernetes
  evicts a check, its output now says why. (#2658)

## 3.31.2 - 2026-12-31

### Fixed

- A git push or fetch of a build that fails on the network is tried again, instead of ending the run. (#2653)

## 3.31.1 - 2026-12-31

### Fixed

- The final checks run the project's code as a normal user, not as root. A right test for a file without permission
  no longer fails there. (#2647)

## 3.31.0 - 2026-12-31

### Fixed

- The coder can compile and test Go and Rust apps: its job has both, in the versions of the final checks. (#2640)
- A Rust, Go or TypeScript app with a `tests/` folder no longer gets a Python test check that could only fail. (#2639)
- Passing test output with "0 failed" is no longer read as failed, and a test tool that was not found no longer
  counts as a test run. (#2639)
- Rust build files in `target/` are no longer committed, also in a new repository. (#2639)

## 3.30.4 - 2026-12-31

### Fixed

- The final checks no longer crash on a project file with a plain list of packages. The crash threw their results
  away, and a finished, right build was refused. (#2636)
- The check that the app serves the planned addresses runs with the app's own packages. Without them it could not
  look, and that counted as a failure. (#2636)

## 3.30.3 - 2026-12-31

### Fixed

- A coder that finds a bug in a file of an earlier, completed step fixes it there with a test. It no longer stops
  the build to ask for permission. (#2626)
- A coder's question that nobody answers in time no longer stops the build for good. The build goes on with the
  coder's own suggestion, unless the question asks for permission or has no suggestion. (#2631)
- Stop also ends a task that waits for an answer. (#2631)

## 3.30.2 - 2026-12-30

### Fixed

- Tasks with a signed contract can build steps in parallel. Every worker was refused before, and the build
  stopped after the first part. (#2622)
- A build that ends with unfinished steps fails and names them. It was reported as completed and handed over
  for testing. (#2622)
- Steps left unfinished by a failed parallel round, a crash or a restart are built again. (#2622)
- A parallel worker's changes are kept when they cannot be committed, and it starts from the newest state of
  the task. (#2622)

## 3.30.1 - 2026-12-30

### Fixed

- The final checks of a build run whatever test types its plan names. A plan with an `e2e` task switched them off
  without a word, and the build was approved. An approval now counts only with their result: a failed check goes
  back to the coder, a missing result goes to a person. (#2618)
- The final checks of a Python or Node project run with the project's own packages. (#2618)
- A final check no longer dies with "builder failed due to signal 9" when another Nix build runs on the same
  node. (#2618)

## 3.30.0 - 2026-12-30

### Fixed

- A build that adds a Python or npm package without a version constraint no longer passes its final checks: the
  coder has to add one. TFactory would hand such a build to a person. (#2614)

### Added

- A GitHub repository is watched for label intake when a `.factory.yml` on its default branch names its
  AIFactory project. No restart is needed: it is found within about 5 minutes, or sooner through a signed
  webhook (`AIFACTORY_INTAKE_WEBHOOK_SECRET`). `AIFACTORY_INTAKE_REPOS` works as before for repositories
  without the file (#2174)
- Coders on other providers than Claude can also ask you a question mid-build. (Factory#3906)

### Security

- The image carries `tar` 8.1.5 inside npm instead of 8.0.2 (CVE-2026-162048, CVE-2026-162092).

## 3.29.0 - 2026-12-29

### Added

- `POST /api/tasks/from-issue` takes the signed contract of an approved plan (`contract`). The build then
  follows the approved plan's requirements, identity and approval; AIFactory still makes its own detailed
  steps. A contract that does not verify is refused (#2605).
- The answer to an intake says whether AIFactory hands the finished build to TFactory itself
  (`tfactory_handoff`), so a cockpit does not start a second test (#2603).

### Fixed

- The coder prompts ask for a version constraint on each package they add. TFactory fails a new
  package without one (#2607).

## 3.28.1 - 2026-12-28

### Fixed

- `docker compose up -d --build` over an existing installation no longer stops with `permission denied`
  on a private folder in `data/`, such as `data/gh` (#2599).

## 3.28.0 - 2026-12-28

### Fixed

- A content-scan warning is now released only by a person who was shown it. Automatic approvals (`auto`, `auto-simple`, a trusted plan) and approvals given before the warning existed no longer let a flagged task be built or merged: it waits. Approve it on its task page, or with `python -m review.main --spec-dir <spec folder>` in `apps/backend`, which now shows the findings. Approvals already stored stay valid, and tasks without a warning run as before. `AIFACTORY_INJECTION_SCAN=warn` still switches the stop off (#2480)
- The S3 workspace snapshot upload is removed. It copied the whole project folder, `.env` and `.git` included, almost only when a plan was missing or invalid, and nothing restored a copy. `APP_WORKSPACE_S3_URI_BASE` and the chart's `workspaces.storage` are now ignored; nothing in your bucket is deleted. With a static credentials Secret, the chart no longer sets `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` in the app container; use `extraEnv` if something else there needs them (#2540)
- Per-tenant audit-anchor keys are stored in the database only. The copy the
  guides said was in Vault was never written, and the code that tried to write it
  is gone. The auditor guide, the KMS rotation runbook and the chart now say where
  the keys are (#2458).

## 3.27.0 - 2026-12-28

### Security

- Deployment secrets, settings changes, host installs/logins, server logs, cross-project search and the host's GitHub identity now need a deployment administrator (the shared token, or an account whose own role is admin or owner). Other signed-in users get 403; `GET /api/settings` gives them declared non-secret fields only, administrators see secret-named values masked, and `GET /api/settings/token` returns a masked value.
- Opening a terminal, registering or repointing a project to a local folder, creating a GitHub repository and copying the host's GitHub token into a project also need a deployment administrator. `GET /api/projects/{id}/env` no longer returns the stored git token.
- Also limited to deployment administrators: driving a terminal or a live agent console, opening a worktree in an IDE or terminal, listing the host account's repositories and branches, and any host folder outside a registered project (`git init`, adding a remote, scanning and listing). An API key counts only with an administrator owner AND the new `admin` scope (mintable by deployment administrators only); `api` or `task:merge` is no longer enough, so **every existing API key loses these routes**: mint new ones with `api` and `admin` after the upgrade. The shared token can now erase a user, search and test LLM endpoints.
- A personal API key without the `admin` scope can no longer create or change organisations, members, roles, API keys, git credentials or LLM endpoints, or erase its owner. A key sees only its own organisation in `GET /api/orgs` and `GET /api/keys`, and no key creates an organisation.
- Reading the host GitHub token and model list, the Claude credential check and MCP service detection also need a deployment administrator. A refused link answers 403.
- Let only people you trust start agent runs, clone projects or set a project's MCP commands: agents run commands as the server user.
- Repositories are cloned with `core.symlinks=false`, and a request refuses a symbolic link that leads out of a registered project or into its `.git`.
- After upgrading, follow the order in "Deployment administrators" in the environment reference before replacing any credential.
- Other users now get 403 when the portal saves their preferences or tab state, and the setup wizard cannot save for them.
- `POST /api/users/{user_id}/gdpr-erasure` is limited to that user or a deployment administrator.
- `POST /api/auth/register` is no longer open: send the deployment API token as `Authorization: Bearer`.
- An approval that named a content-scan warning releases that warning only: a new or changed finding pauses the build again, in-server or Kubernetes Job, and a Job's own warning can be shown and approved, after any warning the portal itself holds. A Job that finishes while its task holds a warning is parked for approval instead of being recorded as completed (#2547)

### Added

- GitLab co-mounted builds (#2173): a branch that only exists in the worktree is pushed with the project's GitLab token before the draft merge request is opened. Never forced; the token never meets the worktree's git configuration.

### Fixed

- A task with "Delegate coding to the project's autonomous agent" ticked is no longer built locally (a paid run) when it cannot be handed over, because it has no linked issue or the project's git provider has no coding agent. Start, plan approval and recover with restart and `POST /api/tasks/from-issue` answer 409 with the reason; Auto-Fix, for a provider with no coding agent, records it on its queue item as `failed`; automatic steps write it on the task log and park the task. To build it here, set `metadata.enableDelegation` to `false` with `PUT /api/tasks/{task_id}` (#2589).
- A task handed to Copilot or GitLab Duo is now followed by the server itself, also with no page
  open and with Auto-Fix off (#2585). Every 5 minutes
  (`APP_DELEGATION_FOLLOW_INTERVAL_MINUTES`, `0` turns it off) the agent's pull request is noticed,
  open, merged or closed without merging, and a hand-over with none after 24 hours is marked
  declined. Nothing is started. After the upgrade, old hand-overs with no pull request are marked
  declined on the first check. A Copilot pull request is now also recognised with the `gh`
  provider, and `#12` no longer matches `#123`.
- One issue gets one task (#2546). Import, `POST /api/tasks/from-issue`, the
  intake label and Auto-Fix now find each other's specs. An imported card that
  was never built is built in place, from its saved title and description,
  instead of getting a second task. A task that asks for plan review is no
  longer started past it.
- The pull request watcher no longer pushes a fix that removed or weakened tests. The before-and-after test check now stops its fixer like a failed fix: nothing is pushed and a person decides. After a rebase conflict, a conflicted test file is compared with what both the base branch and the pull request hold (#2580)
- A paused task no longer starts a correction: a TFactory hand-back or other
  correction is answered with `409 task is paused`, as a person's note already
  was (a retry after a rejected approval is still accepted). A task paused while
  the fixer works is no longer pushed to; the fix is taken off the task branch,
  kept under `refs/aifactory/failed-fix/<task>/` and the task log says so (#2579).
- Stop now also works in the moment between two steps of a task: after the spec is written, between two coding rounds and while the task is being delegated to Copilot. Nothing of the task keeps running or starts afterwards, and a stopped run no longer disturbs a later one. While a Stop or such a change of step is under way, another start of the same task is refused. A build start or spec creation no longer leaves a terminal file open in the web server (#2523).
- A `gh` call that may write (a comment, a new issue, a merge) is no longer repeated after a
  time-out; it may have reached GitHub the first time (Factory#4072).
- A hand-over to Copilot or GitLab Duo that the provider ignored or refused no longer
  counts (#2557). The task log says why, nothing is blocked, and Start hands it over
  again. `PUT /api/tasks/{id}` accepts `metadata.enableDelegation`; `false` builds
  the task here.
- Importing a GitHub issue no longer skips it because another task has `gh` and
  the same number in its title. Only the marker right after the spec number
  counts, as in Auto-Fix (#2542).
- Auto-Fix likewise no longer skips issue 2 because the title of another task
  holds `gh2` (#2542).
- The server now checks the Auto-Fix switch (#2551). A `check-new` call for a
  project with Auto-Fix New off lists and starts no issue, also from a page that
  was opened before it was switched off, and a poll that is running stops before
  its next start (`waiting` counts the issues left). A `check-new` call still
  advances delegated tasks; a page loaded with Auto-Fix off does not poll, as
  before, so their status does not move until Auto-Fix is on again or
  `check-new` is called. A script that calls `check-new` on a project that never
  had Auto-Fix switched on now starts nothing; the one-issue start still works.
- An agent is no longer assigned to an issue when planning failed (#2555). When the planner session errors, the run exits with an error or is stopped at its 5 minute limit (now with its child processes), writes no plan or an empty one, or a planning Job fails (before, its plan was posted anyway), nothing is posted or assigned. The task log says why, `/start`, `/approve-plan` and the Auto-Fix start answer 502, and an Auto-Fix queue item becomes `failed`. The failed plan is kept as `implementation_plan.failed.json` and Start runs a new planner. A second Start while the planner runs waits for it. A planner waiting for a free build slot hands nothing over; it still runs later, so press Start after that.
- A correction that the QA fixer committed itself is now pushed and reported to
  TFactory. Unpushed commits that touch bookkeeping files, add an env file, or
  (for a correction Job) touch a file the Job did not change are not pushed (#2568).
- A theme or language that could not be saved no longer stays on the screen (#2556). When the server refuses the save or does not answer, the page goes back to the saved value and says so. Other unsaved edits on Preferences are kept. Leaving Preferences with an unsaved theme preview puts the saved theme back.
- A correction never runs its fixer in the project's main checkout (#2535). Every source, a TFactory hand-back included, runs in the task's worktree; without one `POST /api/tasks/{id}/apply-correction` answers 409 (a hand-back run as a Job uses its own clone). A correction from another source is committed and pushed by the server after the assertion guard passed, like Request Changes. A hand-back whose fixer fails, or whose guard refuses or cannot run, leaves nothing of the fix on the task branch. Before an in-pod hand-back fixer starts, uncommitted work already in the worktree is moved off too, so it is never published unchecked. Both are kept under `refs/aifactory/failed-fix/<task>/`. A passing hand-back whose fixer committed everything itself is still not pushed, as before.
- A Stop that arrives while a failed run is being retried (with a fallback model or another profile) now ends the retry too: no new process is started, and one that had just started is ended. A retry with another profile no longer leaves a terminal file descriptor open in the web server (#2514).
- A `gh` call that runs out of time now ends in time, also when something it started
  still holds its output (Factory#4068).
- The workspace snapshot upload (`workspaces.storage`) no longer stops the web server from answering other requests while it runs. Uploads run one at a time on their own thread, and a build's status change does not wait for them. Today an upload starts only when a build's plan is found missing or invalid: normal phase changes do not reach it, and nothing restores a snapshot. That is not fixed here; the storage guide and the chart comment now say so (#2534; trigger and restore: #2540)
- The automatic hand-over to TFactory no longer sends a build commit that
  TFactory already took. The re-test after an automatic merge sent it again:
  TFactory normally refused it, the recorded hand-over changed to "not sent", and a
  branch deleted on merge was pushed back. A TFactory attempt that was stopped is
  no longer restarted by that re-test; "Send to TFactory" still sends on request
  (#2537).
- Stop on a task now ends within a known time when a process the agent started keeps the build's output open. A stopped or recovered build is no longer restarted with a fallback model, a process in the build's group that ignores SIGTERM is killed, and a queued build starts once Stop has freed the slot. A process that started its own session can survive Stop; Stop only stops waiting for it. A start that is cancelled half way no longer leaves its build slot taken (#2494).
- Helm chart (#2528): `redis.enabled=true` now reaches the app. The chart set `REDIS_URL` and `REDIS_CHANNEL`; the app reads `APP_REDIS_URL` and `APP_REDIS_CHANNEL`. The Secret key stays `REDIS_URL`. **Before upgrading an install that has `redis.enabled=true`:** it starts using Redis for the first time. The URL needs a `redis://`, `rediss://` or `unix://` scheme, and with `networkPolicy.enabled` (the default) you must allow egress to Redis in `networkPolicy.egress.extraRules` before you upgrade. While Redis is blocked, events do not reach the other replicas (see #2543 below). Run an image that contains this fix, upgraded before or with the chart: an older image passes `APP_REDIS_URL` to agent processes. See `docs/docs/concepts/multi-replica.md`. `APP_REDIS_URL` is not passed to agent or build processes (the web terminal shell keeps the server's environment), and a URL without a scheme no longer raises into the code that publishes an event.
- With Redis configured but unreachable, events no longer wait about five seconds each (#2543). Publishes already waiting when Redis stops answering still do; after one has failed, events reach this replica's pages at once, Redis is tried again in the background, and the log says once when sending or receiving fails and once when it works again.
- A plan sent back for review keeps which content-scan result was approved (#2536). Approving the
  new plan does not ask again about a warning you already approved from its findings, while the
  spec and the scan result are unchanged. A changed one needs a new approval on the task page, even
  when the older review approval of the plan is still valid. A build still stops until the new plan
  is approved. You may be asked again if a run ends before that approval, and you are if the warning was a
  scanner crash. Tasks sent back before this release have no record and behave as before until they
  are approved again.
- While a task's spec is being written, every control-plane replica now treats the task as busy: a second spec creation, a correction, a build, merge, discard and delete are refused, and the watchdog no longer marks it failed. Before, only the replica writing the spec knew. The claim expires two minutes after its server dies. Stopping the task still only works on the replica that writes the spec. After a restart of that server, also with one replica, the task stays busy for up to two minutes. A kubejob spec Job that outlives its server is not protected after those two minutes (#2495).
- GitLab lists apply the label and branch filter on the server and read every page up to the limit, so labelled issues behind the first page are found. Azure DevOps work items count as closed in every process, custom states included (the hub's fix, Factory#4062).
- A task that hands over to TFactory, or opens a new GitHub pull request, now pushes its build branch before the completion event, and the event names the `branch` and `source_sha` in `correlation` (and `source_sha` at top level) when that push landed, and `correlation.pr_number` for an adopted pull request (#2518). A failed or refused push still sends the event, without `branch` and `source_sha`. The event can arrive later by the time the push takes, and a web-server restart during the push can lose the event of a local build.
- A task moved back to Backlog (Recover, a board move or a status edit) now stays there. With the durable job store on, the next list read the finished run's record and put the task back in Human Review, with errors or as completed. That record is now removed by the move; if it cannot be, the request answers 503; try again. A task already stuck this way needs one more Recover or move after the upgrade. The finished run's Kubernetes Job log is no longer shown after the move (#2500).
- Request Changes in the task review works again (#2503). It called a route that did not exist and cleared the typed text. It now calls `POST /api/tasks/{id}/apply-correction` with `source: human_review` (no triage report needed), keeps the text and shows the error when the server refuses, and the QA fixer (in the pod or as a Job) works on the task's worktree, not the main checkout. Its fix is committed there after the assertion guard passes, and pushed when `origin` already has the task branch and the task is not paused. When the guard refuses, the changes stay uncommitted in the worktree and later notes are refused too, until a person restores or commits them. The pull request watcher's fixers and hand-backs behave as before. A task without a local worktree (for example one built by the kubejob build backend) is refused with a 409 and the text is kept.
- A card handed over to TFactory can be moved to Done although its subtasks are open (#2516). AIFactory built nothing for it, so those subtasks never close. No build is started. A build that is really unfinished is still refused. Check the TFactory verdict first; dragging the card to Done also closes the linked GitHub issue. For a card handed over before this release, move it to Backlog, press Start, then move it to Done.
- The Helm chart now has the `extraEnv` value its documentation describes. Entries are added to the app container as written, so secrets can come from `valueFrom`. Before, the value was ignored. If your values already hold `extraEnv`, it takes effect now: it must be a list and must not repeat a variable the chart sets. The guides now use `az://` for Azure storage and say that Azure MCP does not start with managed identity (#2507).
- Chart-configured workspace storage now works. The chart set `WORKSPACE_S3_URI_BASE`, which the app does not read; it now sets `APP_WORKSPACE_S3_URI_BASE`. An install with `workspaces.storage.enabled: true` starts uploading workspace snapshots to `uriBase` after the upgrade. Before the upgrade, check the bucket cost, and restrict who can read it: a snapshot holds every project file, including `.env` files and `.git`. The default NetworkPolicy allows only public addresses on port 443, so an in-cluster or private endpoint (MinIO on 9000), or an identity served by a metadata address (GKE Workload Identity, EC2 instance role), needs a `networkPolicy.egress.extraRules` entry first; an endpoint the app cannot reach stalls the server during uploads. If you added `APP_WORKSPACE_S3_URI_BASE` to the pod by other means, remove it (#2507).
- A merged pull request no longer marks a task done when the task branch has newer
  commits that are not in it. Approve says so, and creating a pull request opens a
  new one (#2502).
- The auto-merge watch retries a temporary merge error. It rebases and pushes the
  branch only when GitHub reports a conflict or an out-of-date branch (#2502).
- A retried issue whose build never started now starts it, once. Before, `POST /api/tasks/from-issue` answered `deduplicated: true` and started nothing after a failed start, and the intake poller labelled the issue `factory:queued`. A retry whose earlier start ended and left no record answers 409 instead. When a kubejob Job create gets no clear answer, the card now waits in human review and no retry starts another. A start that is refused for good (no build backend, or a refused Job create) is now tried again on every poll, with no label or comment; check the log. After the release, the first poll re-queues low and medium issues already stuck this way that the poller itself routed, and each starts one build; close the issue or remove its tier label before the release to prevent that (#2496).
- Start on a TFactory spec now says whether the hand-over was sent (#2497). When it was not (TFactory not configured, unreachable or refusing), or TFactory gave no confirmation (timeout or 5xx, so it may have the spec), Start answers 409 with the reason and the card goes back instead of staying In progress. When it was sent, or TFactory already has the spec, the card moves to Human Review with "Sent to TFactory", and a sent hand-over writes a `task.handoff` audit row, also from MCP `task_start` and the background answer retry. A refused MCP start writes no row.
- A build that QA did not approve (rejected at the last iteration, recurring issues, repeated errors, or QA stopped) is no longer reported as completed. It goes to Human Review as "QA Issues" (`reviewReason: qa_rejected`), sends a `failed` completion event (and, for local builds, a failure notification), and gets no TFactory handoff, PR endgame or merger pull request at build end. The server no longer pushes such a branch or opens a "not verified" pull request for it (Factory#2586); a cluster Job with a packed workspace still pushes its branch to origin, and on the local path the commits stay in the task worktree until you create the pull request yourself. The label clears when the task is started again, not after a manual `run.py --qa`. A later run that ends differently from a rejection now sends its own completion event, and so does a rejection after an earlier run's event. The build process still exits 0, so nothing retries it; it exits 1 only if the verdict cannot be written to the plan (#2499).
- Sending a task to Copilot (`POST /api/tasks/{id}/dispatch-to-copilot`) now answers 409 while a build of it is queued or running, on every backend, so the two no longer open a pull request each (not yet seen: a spec-creation run on another replica). A queued task is no longer taken out of the queue by this request (#2442 did that): stop it first. For 59 minutes after the hand-over no local build of the task starts: Start and Recover with auto-restart answer 409, and plan approval and auto-fix start nothing (#2533).
- A task handed to Copilot (GitLab: Duo) by the delegation setting now counts as that same hand-over: for 59 minutes after the assignment no local build starts, also when Copilot's pull request is already seen or delegation is turned off, Start answers 409 instead of delegating again, "send to Copilot" answers 409, and plan approval and auto-fix assign nobody a second time. Recover with auto-restart on an open delegation still resets the card and starts nothing. An assignment the provider reports as failed blocks nothing; one it ignores silently (Copilot not enabled or the issue not accessible; GitLab Duo with no token or any error answer; see #2557) still blocks for the 59 minutes. Start does not retry a plan comment that failed to post within that time (#2545).
- Saving a file in the Files view works (#2504). It posted to a route that did not exist, so every save failed with
  "Not Found". A tab saves to the project it was opened in, text typed during a save stays marked unsaved, and reading
  and saving a file keeps its CRLF line endings and byte order mark. Each open file has its own editor, so undo and line
  endings do not carry from one tab to another. Save asks before overwriting a file that changed on disk, and is refused
  for a file that is not UTF-8.
- Auto-Fix no longer starts a run for every new issue at once (#2538). One poll of
  a project starts at most 3, oldest first; the rest wait for a later poll and the
  log and the `check-new` answer (`waiting`) say how many. Change the limit with
  `APP_AUTO_FIX_MAX_STARTS_PER_ROUND` (0 starts none). Overlapping polls of one
  project no longer start an issue twice, and the page no longer sends a second
  start for each issue the server had just started. Waiting issues start only on a
  later poll while Auto-Fix New is on: every 5 minutes or on Refresh with the
  project's GitHub Issues page open, or on a direct `check-new` call. On GitHub a poll now reads the newest
  1000 open issues (was 100), so older backlog issues are started too, a few per
  poll. GitLab and Azure DevOps still read only the newest 100, so an older
  waiting issue can stay unstarted there. A poll also skips issues already built
  through the intake label, `from-issue` or a task made from one issue. Reload open portal tabs after
  upgrading: an old tab still sends the second start.
- The intake poller no longer starts a run for every labelled issue at once, and
  no longer starts an issue Auto-Fix has (#2541). One intake pass starts at most
  `APP_AUTO_FIX_MAX_STARTS_PER_ROUND` issues per project (default 3, `0` starts
  none), oldest first, counted apart from Auto-Fix's rounds. If that many of
  the oldest issues keep failing transiently (log: `intake transient failure`),
  nothing newer starts until they stop failing or lose their tier label. On
  GitLab and Azure DevOps a pass sees only the newest 100 open issues. Before
  upgrading: a setting of `0` now stops the intake poller too, and on GitHub
  older open `factory:<tier>` or `factory:queued` issues past the newest 100 can
  now start, so check those labels. Passes still run
  every `AIFACTORY_INTAKE_INTERVAL_S`, so a backlog drains at that rate. Intake
  and Auto-Fix rounds of one project now share one lock. `from-issue` answers
  `deduplicated` for an issue Auto-Fix started under the same repository name,
  with the key that spec's events carry (`af-<project>:<spec>`). After a
  repository rename or transfer it does not recognise the older spec and can
  build the issue again; a manual Start still reuses it. An imported card nothing has
  started, and an Auto-Fix start that failed, do not count. While the poller
  watches the repo Auto-Fix lists, Auto-Fix polls leave `factory:low`, `factory:medium` and `factory:hard` issues
  to it, and always leave `factory:queued` ones. On GitHub the poller now reads
  the newest 1000 open issues (was 100). Starting one Auto-Fix issue answers 503
  while the same issue is being taken in.
- `docker compose up` now passes `.env` to the app, and a data folder that uid 65532
  cannot write (the first start on Linux) now stops the app with the one `chown`
  command to run, instead of a traceback (#2506). No file is re-owned for you. Values in
  `.env` that were ignored before now apply, except `HOME`, `APP_HOST`, `APP_PORT`,
  `APP_DEBUG`, `APP_PROJECTS_DATA_DIR` and `APP_BACKEND_PATH`. Check `.env` before
  upgrading: `APP_API_TOKEN` replaces the generated token, and `APP_DISABLE_AUTH=true`
  makes the server refuse to start unless `APP_ALLOW_INSECURE_AUTH=true` is set. A
  wildcard `APP_CORS_ORIGINS` or an incomplete KMS setting also stops the server, and
  `DATABASE_URL` switches to that database. `./data` is no longer part of the image
  build context. Needs Docker Compose 2.24.0 or newer, or podman-compose 1.2.0 or newer.
- A refused save on the MCP servers page (toggles, agent servers, custom servers) no longer looks saved: an error is shown and the page shows the server's settings again (#2505).
- A refused changelog generation now shows the error instead of spinning at 0% (#2505).
- The pull request watcher's fixers now run and commit in the task's worktree, not in the project's main checkout, so a fix reaches the pushed branch. Without a worktree no fixer starts, nothing is rebased and the log says why; tasks built as Kubernetes Jobs get no automatic fix, the watch ends and a person has to fix the pull request.
- The stale-task sweep no longer lists or cancels a task that a build or a fixer still works on, on this replica, or on another when the job store records it (spec creation and the build it chains into on the subprocess backend are seen there only through their file writes), and it leaves a task alone when the job store cannot be read. Idle time is now counted from the last write to any file of the task, including its worktree copy, not from the task folder. `python -m server.services.stale_reaper` without `DATABASE_URL` now exits 1 and sweeps nothing (#2501).
- A refused settings save, PR review, Insights message or stop, Auto Fix start, or onboarding LLM endpoint step now shows the server's reason, and the page no longer shows a refused switch or branch as saved, or a review or reply that never started. A token can still be typed; refused background saves are only logged (#2512).
- The Helm chart can keep the app data directory on a volume: `persistence.data.enabled=true` (off by default, so an upgrade changes nothing). Without it portal settings, saved profiles and credentials, `.jwt_secret`, `.token` and, with `workspaces.enabled=false`, cloned repositories and their task specs are lost whenever the pod is replaced. Copy the folder out before turning it on: see the chart README (#2513).

## 3.26.0 - 2026-12-25

### Security

- `approve-plan` without `scan_digest` answers 409 while a task holds a content-scan warning that no approval covers, so an approval no longer counts a warning nobody was shown. The task page already sends the digest; the MCP approve tools cannot, so a person approves such a task on its page. The approval stores the scan result it checked. Tasks without a warning are approved as before, and automatic approvals are unchanged (#2471)
- When an SSO sign-in takes over a local password account by verified email, what whoever registered it could still use now stops: its API keys and the service keys it created are expired, its SSO sessions, email accounts and LLM endpoints are removed, older access tokens are refused, and open WebSockets and unfinished email connect flows are closed. Terminal processes already running are not stopped. Projects, tasks and organisation git credentials stay. The audit log records `user.sso_bind` with counts (#2297)
- A first SSO sign-in creates an account only when `email_verified` is `true`. Set `APP_OIDC_REALM_OMITS_EMAIL_VERIFIED=true` (chart `oidc.realmOmitsEmailVerified`) for a provider that never sends the claim, such as Microsoft Entra ID, or leaves it out of the ID token, such as Okta usually does. Accounts already linked keep signing in (#2297)

### Added

- GitLab projects get the PR endgame (#2173): a clean build opens a draft merge request, records the verify evidence as a note, and marks it ready only when TFactory passed the exact head, the merge request is still open, and the head, source branch and target branch are unchanged. A paused task opens nothing and marks nothing ready. A GitLab merge request is never merged automatically, comment approvals are not read, and until TFactory can verify GitLab projects the issue ends at `factory:needs-human`.
- A scope check, report only (#2277): before a pull request is opened, files and dependencies the build changed outside its plan are recorded under `scopeCheck` in `task_metadata.json` and listed in the PR body. It never withholds a pull request.

### Fixed

- Merge, discard, delete, conflict resolution and the start of spec creation are now refused with 409 while a build or a fixer works on the task; archive, abort-merge, the hand-over to TFactory and the Copilot dispatch are refused while a fixer works (#2491). A hung fixer of the pull request watcher is now cancelled after two hours, and a cancelled or timed-out Codex, Antigravity, Copilot or OpenCode session, or bash tool call of the local and OpenAI-compatible providers, kills its process and that process's children.
- A task now has at most one agent in its worktree. While a correction fixer or the pull request watcher's fixer works, a second correction, Start, Recover and a plan approval that restarts the task answer 409 and the watcher waits. A correction fixer still running after two hours is cancelled. Before, a second correction or a build ran next to the fixer. A redelivered hand-back that arrives while its fix runs is now answered 409 (and retried) instead of `duplicate`.
- A confirmed correction for a task that is running is now refused with 409 and changes nothing. Before, it started the QA fixer in the worktree next to the running build. The 409 says "The task is running or waits in the build queue", for both cases, so TFactory sends the hand-back again later. A preview (`confirm: false`) works as before. The PR verdict watcher now waits while a build of its task runs: it starts no fixer, rebase, push or merge (#2488).
- An answer given after TFactory already took a spec is no longer silently dropped from view: the task page says it is saved, was not passed on, and what to do (#2479).
- A build whose start fails after its process was launched is now stopped, so it no longer runs unwatched while its slot is given to another build (#2484).
- Two Start requests arriving together when all build slots are taken now queue the task once; before, it could be queued twice and run again after it finished (#2484).
- A queued build that cannot be started when its slot frees now shows as failed in Human Review, with a reason, instead of staying in Backlog without a word. A delegated planning build goes back to Backlog and is delegated as before, and a spec that belongs to TFactory still goes to Backlog. A build that starts is stored as in progress, so a reload no longer shows it in Backlog, and a card no longer stays on "Queued" when the build started while Start was still answering. Recover with auto-restart no longer says Queued for a build that left the queue while it answered (#2476).
- Start on a TFactory spec now sends what TFactory requires (`project_id`, `spec_text`, `format`); before, TFactory refused every such hand-over on the default path. Without a readable spec text or a project, Start answers `409` and sends nothing. The answered questions of a spec travel in `spec_text` with both hand-overs; some recognised secret shapes are replaced, not all. A spec TFactory has already taken does not receive later answers (#2479, #2482).
- A spec that belongs to TFactory (`handoff:tfactory`, `type:testing`) no longer starts the AIFactory coder through any web-server path; Start still hands it over. from-issue and delegation answer 409, Auto-Fix reports the refusal, and Recover with auto-restart and resuming after a plan approval say why nothing was restarted. A build already queued for such a spec is dropped when its turn comes, and its card goes back to backlog. An answered question whose hand-over was sent now counts as delivered, so the spec is not sent again. Specs imported by Auto-Fix are recognised too (#2474).
- A task that waits in the build queue now shows "Queued" on its card, in its detail dialog and in Mission Control, with a Stop button instead of Start. Stop takes it out of the queue; the card stays in Backlog and offers Start again. Before, the card looked like any Backlog card, or left the board when it was queued while the page was open. A queued retry of a failed task no longer shows the last run's progress or sits in the Failed list. Task responses carry a new `queued` field (#2448).
- Auto-Fix and apply-correction no longer put a second worker on a task that waits in the local build queue. Auto-Fix on such a task keeps its place and answers `queued`; before, it assigned the issue to Copilot while the local build stayed queued, or, without delegation, answered an error. A confirmed apply-correction answers `409` and changes nothing. TFactory does not send a refused hand-back again, so send it by hand after the build, or Stop the task first. A preview still works. Both answer `503` if the queue cannot be read (#2472).
- Starting a spec that routes to TFactory now records the hand-over in `tfactory_handoff.json`, and a failed write after the send no longer starts the AIFactory coder on the same spec. A start whose `requirements.json` cannot be read is refused with 409 (#2470).
- Moving a queued task to another column now takes it out of the build queue, so it no longer starts later by itself. This covers `PATCH /api/tasks/{id}/status`, a status in `PUT`/`PATCH /api/tasks/{id}`, Recover, merge, plan rejection, rejecting an approval question and dispatch to Copilot. Approving the plan of a queued task records the approval and keeps it queued. A move to `in_progress` or Start on a queued task keeps its place and writes nothing; Start, Recover and plan approval then answer `queued` (Start answered 500 before). These requests, and Start, answer 503 if the queue cannot be read (#2442).
- A merge that is open only in a task's worktree now shows the "Abort merge" button. The merge preview reports it as `gitConflicts.worktreeMergeInProgress`. Abort now answers `409` and changes nothing while the task runs, or when a rebase, cherry-pick or revert is open. The button is hidden in those last cases. An abort that fails in one checkout is now reported as a failure, also when the other checkout was aborted (#2449).
- The org context pack is sent once for each Codex session, not with every message. For models that take the prompt on the command line, a pack with a NUL byte is left out with a warning; it would stop the process from starting (#2464).
- `AIFACTORY_ORG_CONTEXT` reaches the build, spec, correction and PR review Jobs. Before, only sessions in the web pod got the org context pack (#2462).
- With `AIFACTORY_ORG_CONTEXT` on, every provider now gets the org context pack. Before, only Claude sessions did. Other providers get it in front of the prompt, still marked as reference material; Ollama and OpenAI-compatible endpoints get a smaller pack, and Copilot and OpenCode get none when the prompt would no longer fit on the command line. With the setting off nothing changes (#2457).
- A task held by the content scan can be approved on its task page: the page lists what the scan found and approves exactly that warning (`scanHold` on `GET /api/tasks/{id}`, `scan_digest` on approve-plan). Before, the board offered no approve button. With the default backend a build the scan stops now waits paused (`injection_scan`) instead of showing as completed or in plan review, so approve-plan without `scan_digest` answers 409 (#2447)
- A pull request is attached to the TFactory project recorded when the build was handed over. Before, `TFACTORY_PROJECT_ID` or the project name was used even when TFactory had filed the build elsewhere, so the verdict did not reach the pull request (#2450).
- A repeat hand-over whose send to TFactory fails no longer loses the project of the one that worked. `tfactory_handoff.json` still says `sent: false` and also keeps `last_sent_project_id` (#2467).
- KMS root rotation (`python -m server.crypto rotate-root`) now also re-wraps the audit signing keys, the encrypted database columns, the project settings and the sealed JSON stores, not only the per-organization data keys, and reports each. A second run finishes a partial one. It prints the data folder it used and takes `--data-dir`. If you rotated before and still have the old key, run it again before retiring that key. (#2451)
- Both `answer_question` MCP tools tell an agent to pass on what a person said and not to answer by itself (#2454).
- Stop now works on a task that waits in the build queue: it leaves the queue, goes back to `backlog` and never starts by itself. Before, `POST /api/tasks/{id}/stop` (and the MCP `stop_task` tools) answered 404 and the task started later. Deleting or archiving a queued task also removes it from the queue, and is refused if the queue cannot be read (503). Deleting or archiving a running task is now refused too: delete answers 409 and archive lists it in `errors`. Removing a project that has a queued task answers 409, as for a running one (#2434).
- GitLab: a person's access is read from the exact user name and that user's own membership. Before, it came from the first hit of a search, which could be somebody else. Inactive, expired and unclear memberships count as no access (#2444).
- An issue is no longer delegated while the content scan holds the task: the plan comment and the Copilot assignment wait for the approval, with both build backends, and merge, pull request and dispatch requests answer 409 `task is paused: injection_scan`. A board move or Recover does not lift it. An approval covers the `spec.md` and the warning that were there when it was given; a new warning needs a new approval. With the `kubejob` backend, removing the flagged content does not release the task: use Recover, then approve the plan. The same order releases a task that was flagged and built before this change (#2435).
- A project link opens the same project in every browser when its slug is unique: old entries in the browser no longer override the server's slug. `/p/constructor` works too (#2439).
- The image build stops when a copy of `foundry-local-sdk` is left after its removal. Before, the check printed the folder and the build went on (#2436).
- The image build stops when the rmux download, its checksum or its unpacking fails. Before, a wrong checksum printed an error and the archive was installed anyway (#2429).
- A command-line merge with conflicts now takes over a submodule that only the task moved: the new commit is staged, the submodule's folder is not touched, and you are told to run `git submodule update`; if your submodule does not have that commit, the merge is not reported as a success and prints how to fetch it from the task worktree. A file that the task made a folder is now merged when the base neither changed nor renamed the file; if the new files cannot be written, the file stays. (#2419)
- Sending a build to TFactory no longer overwrites commits pushed to its branch by someone else: the push now names the remote commit it expects (`--force-with-lease=<branch>:<sha>`), and `POST /api/tasks/{id}/handoff-tfactory` answers 409 when the branch is not where the task left it. This includes a task whose local branch was created again: delete the old branch on origin first. A failed push now stops the hand-over (502; `push_failed` on the automatic path), and a recorded build commit that origin holds is handed over without a push (#2421).
- The image build tries the rmux and Antigravity downloads again after a temporary refusal (HTTP 429 or a temporary 5xx) instead of failing on the first one; a 404 still fails at once. (#2428)
- A command-line merge now applies a file the task renamed, as a delete plus an add, instead of failing with a git pathspec error. If the base changed, deleted or renamed the same file, the merge is not reported as a success and names the file to resolve. If both renamed it to the same name, the two are merged from the old file. The old file is kept when the new one could not be written. On a disk that ignores letter case, a merge where a new name differs only in case from another path is refused before anything is changed (#2414).
- With the `kubejob` build backend, delegating an issue now waits for the planning Job before it posts the plan comment and assigns the agent; before, both happened as soon as the Job had started. **Start** answers `planning` in that case (#2422).
- With the `kubejob` build backend, a planning-only Job is no longer recorded as a completed build: no completion event and no pull request or TFactory hand-over, the task goes to `backlog` (also when the Job ended while the portal was down), and the planner's usage is still reported. (#2408)
- A merge is blocked when the pull request head is not the tree TFactory verified: the manual merge answers 409 and merges only the head it checked, and the automatic path reports `verification_stale`. An identical tree reuses the pass. The re-verify link is offered only when the hand-over would verify the pull request's present head (#2171).
- A command-line merge no longer gives up on the smart merge when a task changed a submodule, a link to a folder, or put a folder where a file was. A symbolic link that both sides changed is now left for the user; it could be replaced by a text file while the merge reported success. A file the task added is never merged into another file the base had renamed from the same name. (#2416)
- Approving a delegated task now hands it to the provider's agent instead of building it locally, Recover and the start after spec creation no longer build a delegated task either, and a planner-only run is no longer continued or completed as a local build. (#2399)
- Task rows had an empty `repo`: rows and completion events now report it from the project's repository records only. Settings, clone URLs and an issue repository that is not one of those records are no longer reported; self-hosted instances report none. (#2364)

## 3.25.2 - 2026-12-23

Merged to `dev` since 3.25.1.

### Fixed

- A paused task is never merged, pushed or given a pull request, whichever route asks for it. A request for a paused task answers 409, and the automatic merge waits until the pause is lifted. (#2395, #2385)

### Changed

- The test suite uses a temporary home folder, so a local run no longer writes to `~/.aifactory`. (#2393, #2388)

## 3.25.1 - 2026-12-23

Merged to `dev` since 3.25.0.

### Fixed

- The issue intake reports a watched repository whose project is missing once, in the log and in the health response, instead of failing on it every 30 seconds. (#2391, #2390)

## 3.25.0 - 2026-12-23

Merged to `dev` since 3.24.0.

### Fixed

- Local work is kept: a failed pull of a project cloned from a URL, a local merge and a direct build no longer discard uncommitted or unpushed changes. (#2386, #2381)
- The command-line merge and `resolve-uncommitted` keep the work they did not merge. (#2383, #2380, #2382, #2374)
- A paused task is not merged, also when the pause arrives while GitHub credentials are prepared, and a pause state that cannot be read counts as paused. (#2375, #2363, #2387, #2376, #2378)
- A stalled review shows a badge and a reason, and no longer starts a merge review. (#2352, #2343)
- A fix that TFactory refuses is logged and shown, and is reported and audited as not applied. (#2346, #2341, #2328, #2326, #2344, #2342)
- Every URL form of a repository counts as one identity. (#2338, #2332, #2353, #2340)
- Raw HTML in Markdown no longer crashes the page, and a refused terminal is reported once. (#2369, #2368, #2329, #2230)

### Added

- An organisation context pack in the agent prompt, off unless `AIFACTORY_ORG_CONTEXT` is set. (#2334, #2331)
- The project list carries the caller's role. (#2335, Factory#3905)

### Changed

- The project list and organisation reads load team grants once. (#2339, #2336, #2345, #2337)
- Baked agent CLI pins (claude-code 2.1.353, gemini-cli 0.74.1, codex 0.179.0), pinned GHCR base images, vite 7.3.8. (#2348, #2310, #2358, #2350)

### Security

- Redaction and repository targeting re-vendored from the hub, with one private-key rule for task logs. (#2371, #2351, #2379)
- Dependency alerts cleared in authlib, parse5, http-cache-semantics, semver, es-toolkit and the docs site. (#2360, #2359, #2367, #2377)

## 3.24.0 - 2026-12-11

Merged to `dev` since 3.23.2.

### Added

- Projects can hold several repositories in the registry, with a service registry read endpoint. (#2305, #2194)
- Project settings manage the project's repositories and service keys. (#2318, #2194)
- A service registry endpoint reads one user's project roles. (#2316, #2315)
- LLM review prompts use the Factory reviewer contract. (#2278, #2275)

### Changed

- Specialist sub-agents follow the Factory reviewer contract, and the legacy review routes are removed. (#2308, #2279)
- Portal captions and body text are larger, and the pipeline strip wraps on narrow screens. (#2322, Factory#4015)
- Build Jobs no longer inherit Kubernetes service-link environment variables: `job_dispatch.py` is re-vendored at Factory#3987. (#2283, Factory#3855)
- Baked agent CLI pins (claude-code 2.1.337, gemini-cli 0.72.0, codex 0.174.0), pinned GHCR base images, i18next 26 and react-i18next 16.6.6. (#2189, #2294, #2312)

### Fixed

- Project → General settings are grouped into Agents and Pull requests, and the unused notification switches are gone. (#2323, #2198)
- Onboarding progress announces each step to screen readers. (#2321, #2320)
- A stale TFactory handback is refused, and a branch head change during the ready flip is detected. (#2309, #2178)
- A page view makes one task-list request and writes no settings. (#2301, Factory#3873)
- Token usage reports a believable context share and shows cache reads as their own category. (#2300, #2234)
- UI test findings AIF-3, AIF-4, AIF-6, AIF-9 and AIF-10 are fixed. (#2299, #2198)
- Opening a terminal without the admin role says that the admin role is needed. (#2298, #2230)

### Security

- Every project authorization checks the request tenant. (#2317, #2314)
- OIDC binds to an existing account only on a verified email, and logs a subject fingerprint when it refuses a bind. (#2304, #2307, #2261)
- Cleared the P0 image and lockfile findings, bumped dompurify for CVE-2026-144292, and cleared high alerts in cross-spawn, websocket-driver, typescript-eslint (minimatch 11) and the docs dependencies. (#2290, #2302, #2311, #2313)

## 3.23.2 - 2026-11-28

Merged to `dev` since 3.23.1.

### Fixed

- The task list (`GET /api/tasks`) now carries each task's correlation key: the contract or synthetic `af-` key that its completion events use. CFactory's poller then keeps a `factory submit` task on the run's work item, and AIFactory's usage is no longer pruned.
  - Issue keys (`owner/repo#n`) are left out until CFactory's routes accept `/` (CFactory#603).
  - A malformed issue URL no longer breaks the list. (#2272, #2273)

## 3.23.1 - 2026-11-27

Merged to `dev` since 3.23.0.

### Fixed

- The auto-merge gate no longer holds forever when TFactory records a `not_run` verdict, which TFactory uses for a test that gave no evidence.
  - Those rows are ignored, as in TFactory's own VAL.
  - A `reject` still fails, and accept or flag passes.
  - An all-`not_run` or unknown result still holds.
  - The PR's evidence Votes line says how many rows were excluded. (#2269, #2270)

## 3.23.0 - 2026-11-27

Merged to `dev` since 3.22.0.

### Fixed

- A `factory submit` (trusted-plan) task now reports under its signed contract's correlation key wherever AIFactory used to invent `af-<task>`. This covers its completion, worker and progress events, the task list's `correlationKey` and the TFactory handoff, so CFactory threads PFactory, AIFactory and TFactory onto one work item, with AIFactory's usage on it.
  - Issue-intake tasks keep `<repo>#<n>`, which also wins over a contract key in the handoff.
  - Keys are validated: at most 128 characters from a safe set, never all digits.
  - The job-state row keeps its S3-safe key. (#2266, #2267, Factory#3939)

## 3.22.0 - 2026-11-27

Merged to `dev` since 3.21.18.

### Added

- Factory coders can ask you a question mid-build (`ask_human`). The task pauses in Needs you with the question, and you answer it in the portal, either on the task's deep link `/p/<slug>/tasks/<id>` or in the "needs input" banner. Approval questions need a signed-in user (SSO cookie session) and a short-lived confirm token. API keys, service principals and bearer JWTs are refused. The MCP server gains `questions_pending` and `answer_question`, and an optional content-free notice can go to the agent bus. (Factory#3906, #2262)

### Fixed

- The auto-PR body lists the task's approved intent, spec and plan paths, taken from the signed `provenance.source_artifacts`. Tasks without them keep the same body. (#2263, #2264)

## 3.21.18 - 2026-11-26

Merged to `dev` since 3.21.17.

### Fixed

- When TFactory commits its accepted tests onto the PR branch, the merge no longer stalls. The QA gate and the merge gate both accept the new head, but only when it is TFactory's own test-only commit made directly on the verified build. That means TFactory's writer record has to match, GitHub must report a single parent equal to the verified SHA, and every changed file must be a test file that TFactory committed. CI still runs on the real head. This also clears CFactory "Approve (PR + merge)" returning `qa_stale` (HTTP 409). (#2258, #2259)

## 3.21.17 - 2026-11-26

Merged to `dev` since 3.21.16.

### Fixed

- The merge gate looks up the TFactory verdict in the right project. The handoff records TFactory's `workspace_project_id`, and the verdict lookup sends it as `?project_id=`, so a spec id that exists in more than one TFactory project no longer returns 409 (no trusted verdict). (#2255, #2256)

## 3.21.16 - 2026-11-26

Merged to `dev` since 3.21.15.

### Fixed

- Build Job names end in a 12-hex hash of the full job id, so two projects building the same spec slug no longer collide (409 AlreadyExists); the reaper and orphan sweeper prove ownership from the `factory.io/job-id-full` annotation, and sweeper deletes carry a uid precondition. (Factory#3922, #2253)

## 3.21.15 - 2026-11-26

Merged to `dev` since 3.21.14.

### Fixed

- A task whose contract requires the `ci-green` system gate auto-merges once the host CI is measured green. Before this, nothing cleared the gate, so every planned task in a repo with CI was held at hold-blocking. Every other gate still holds. (#2248, #2251)

## 3.21.14 - 2026-11-26

Merged to `dev` since 3.21.13.

### Changed

- The PR endgame logs where an "auto_merge off" decision came from (settings not loaded, global env, or project setting), without the value. (#2248, #2249)

## 3.21.13 - 2026-11-25

Merged to `dev` since 3.21.12.

### Fixed

- The QA report endpoint serves the protected `qa_evidence_report.md` when `qa_report.md` is absent, so approved tasks no longer return 404. (#2233, #2246)

## 3.21.12 - 2026-11-25

Merged to `dev` since 3.21.11.

### Changed

- QA gate follow-ups for #2233: surface branch push failures, fetch before the QA gate and pin the pushed head. (#2243)
- Test cleanup: import pr_endgame one way in test_qa_gate (CodeQL note on #2240). (#2241)

## 3.21.11 - 2026-11-25

Merged to `dev` since 3.21.10.

### Changed

- Every task now gets an independent review: the QA gate no longer lets a task skip review. (#2233, #2239)

## 3.21.10 - 2026-11-25

Merged to `dev` since 3.21.9.

### Fixed

- The top-bar project dropdown is no longer clipped, and the page name is no longer truncated next to the project pill. (Factory#3903, #2231, #2235)

## 3.21.9 - 2026-11-24

Merged to `dev` since 3.21.8.

### Added

- The mcp-stdio server proxies the factory CLI's reject-plan and archive routes (`/api/mcp-stdio/projects/{project}/tasks/archive` and reject-plan). (Factory#3882 step 1b, #2223, #2225)

### Changed

- The Dockerfile pins the GHCR base images (phase 2), so release builds no longer pull from Chainguard. (Factory#3880, #2221)

## 3.21.8 - 2026-11-24

Merged to `dev` since 3.21.7.

### Fixed

- The top-bar project switcher no longer shows the pod filesystem path. (Factory#3887, #2224)

### Changed

- Base images are published to GHCR (phase 1: `docker/base.Dockerfile`, `base-image.yml`, pin liveness and digest auto-merge workflows), so releases stop depending on Chainguard. The phase-2 pin PR (#2221) is not in this release. (Factory#3880, #2219)
- Dependabot bumps `chainguard/python` in `/docker`. (#2222)

## 3.21.7 - 2026-11-23

Merged to `dev` since 3.21.6.

### Fixed

- `POST /api/tasks/from-plan` is idempotent on the signed `provenance.submission_id`: a repeat in the same project and tenant returns the existing task instead of allocating a new spec. (Factory#3865, #2193)
- The shared hub shell is re-vendored at hub 3b02535, so the top bar fits at 390px. (Factory#3876, #2216)

## 3.21.6 - 2026-11-23

Merged to `dev` since 3.21.5.

### Changed

- The web app adopts the shared Factory design tokens (Build accent, `data-portal="build"`) and the shared hub shell: a 48px top bar with a breadcrumb project switcher, a sidebar, a 64px pipeline strip and `WorkCard` task cards. Drag, start, stop, recover, archive and Copilot links are kept. There is no backend change. (Factory#3876, #2213)

## 3.21.5 - 2026-11-23

Merged to `dev` since 3.21.4.

### Fixed

- The project env viewer is readable at viewer role, with a redacted allowlist below admin (no git token, Graphiti keys or URL credentials). PATCH stays admin. `GET /api/projects/default-location` is new. SSO login picks the highest mapped role and syncs `User.role`; a startup migration marks backfilled team rows `provenance=backfill`. (#2198, #2200)
- Done tasks no longer light a pipeline stage. Settings and Debug show the version from `/api/health`. Ollama and OpenAI-compatible probes run only when configured. Add Project opens on Git URL. The unset provider shows "Auto (default)". Empty chat sessions are hidden. (#2198, #2201)

## 3.21.4 - 2026-11-23

Merged to `dev` since 3.21.3.

### Fixed

- The investigation test pod sets `HOME=/tmp/home` and passes it through the test-env allowlist. (#2207, #2208)

## 3.21.3 - 2026-11-23

Merged to `dev` since 3.21.2.

### Fixed

- The investigation test pod copies the source with `cp -R /src/. /work/` instead of `cp -a`, which failed on the read-only mount. (#2203, #2204)

## 3.21.2 - 2026-11-23

Merged to `dev` since 3.21.1.

### Fixed

- The investigation agent sets `ENABLE_TOOL_SEARCH=false` so `run_tests` loads up front, and investigation pods set `enableServiceLinks: false`. (#2196, #2197)

## 3.21.1 - 2026-11-23

Merged to `dev` since 3.21.0.

### Fixed

- The investigation agent pod sets `PYTHONPATH` so it can import its entry point, and the MCP keys settings page offers the `api` scope. (#2190, #2191)

## 3.21.0 - 2026-11-22

Merged to `dev` since 3.20.1.

### Added

- Per-project authorization enforcement: `require_project_role` checks token scopes intersected with project grants on every project path. `APP_LEGACY_SHARED_TOKEN_FULL_ACCESS` defaults to true, so the legacy shared token keeps full access until it is turned off. (Factory#3857 phase 2, #2181, #2182)

## 3.20.1 - 2026-11-21

Merged to `dev` since 3.20.0.

### Added

- W2 approved-branch handoff: a staged PFactory handoff adopts the approved branch/PR from the signed handoff, ready-for-review only, with a TFactory return loop. Active only for staged handoffs, which are off by default. (#2172, #2175)

## 3.20.0 - 2026-11-20

Merged to `dev` since 3.19.0.

### Added

- Read-only `investigate` run kind, off by default. (#2156, #2168)

### Fixed

- `mcp` raised to 2.2.0 past Trivy P0 CVE-2026-115563. (#2176, #2177)

## 3.19.0 - 2026-11-19

Merged to `dev` since 3.18.0.

### Added

- The new models are enabled: `opus`, `sonnet` and `haiku` resolve to Claude Opus 5.5, Sonnet 5.5 and Haiku 5.5, `fable` to Claude Fable 5.2, with GPT-6 and Gemini 4 in the Codex and agy pickers. Older ids stay pinnable. (#2160, #2164)

## 3.18.0 - 2026-11-19

Merged to `dev` since 3.17.2.

### Added

- Every project view lives under `/p/:slug`, with a Projects page and a breadcrumb in place of the project selector; old `/console/:projectId` links redirect. (#2159)

### Changed

- Projects live in the database only: stable `id`, renamable unique `slug`, normalized repo identity, default team per org, `GET /api/projects/by-slug/{slug}`; `DELETE /api/projects/{id}` archives. `projects.json` is imported once and can be exported for rollback. (#2157, Factory#3857, #2163)

### Fixed

- CLI Update/Install goes into a writable prefix and shows real errors; detection prefers the updated copy. (#2161, #2162)

## 3.17.2 - 2026-11-19

Merged to `dev` since 3.17.1.

### Fixed

- The task log viewer shows every tool call's input (redacted) instead of `null`. (#2151, #2152)

## 3.17.1 - 2026-11-19

Merged to `dev` since 3.17.0.

### Fixed

- The MCP server reports real status, the running list and logs for builds that run as Kubernetes Jobs. (#2144, #2146)
- Rust and Java toolchains are inferred, and Maven and Gradle gates run. (#2142, #2143, #2147)
- A build is no longer reaped while its dispatch is still in flight. (#2141, #2145)

## 3.17.0 - 2026-11-18

Merged to `dev` since 3.16.0.

### Added

- Model gateway, all off until configured: per-route quota (429 with `Retry-After`), token and cost counters on `/metrics` (`GATEWAY_METRICS=on`) with a `--self-test`, ordered upstream failover with cooldown, and OTLP spans with `factory.genai.*` and `gen_ai.*` attributes (`GATEWAY_OTLP_ENDPOINT`). (Factory#1959)
- `AIFACTORY_JOB_TTL_SECONDS` (default 300, recommended 600, max 3600) sets how long finished build, spec, review and apply-correction Job pods stay; `AIFACTORY_JOB_RETAIN_MAX` (default 20) caps retained finished Jobs. (#2133)

### Fixed

- Orphaned task worktrees are deregistered safely. (#2134, #2135)
- The orphan sweep no longer deletes a finished Job by creation age, which removed a long build right after it finished. (#2133)

### Docs

- `deployment-runbook` skill over the existing runbook. (Factory#1958, #2136)

## 3.16.0 - 2026-11-18

Merged to `dev` since 3.15.1.

### Added

- `AIFACTORY_JOB_SA` sets the ServiceAccount for spec and agent Jobs; falls back to `AIFACTORY_BUILD_SA`, then `aifactory-sandbox`, so nothing changes until set. (#2126, #2130)
- Bitbucket and Jira code providers vendored from the hub. (Factory#3776, #2122)

### Fixed

- The frontend WebSocket client keeps its handlers across reconnects. (#2125, #2129)
- Docs site overrides `tinypool` to `^2.1.2` (Dependabot #105, #106). (#2128)

## 3.15.1 - 2026-11-18

Merged to `dev` since 3.15.0.

### Fixed

- WebSocket key and org-lookup failures are now logged, and key sockets are closed when the org lookup fails. (#312, #2121)

## 3.15.0 - 2026-11-18

Merged to `dev` since 3.14.0.

### Added

- `apply-correction` can run as a Kubernetes Job behind `AIFACTORY_CORRECTION_BACKEND`; off by default. (#2116, #2118)

### Changed

- GitHub work-item identifiers are strings across the provider protocol; factory-github re-vendored at hub 92d2508. (Factory#3774, #2117)

## 3.14.0 - 2026-11-17

Merged to `dev` since 3.13.1.

### Added

- Model gateway resolves capability-class routes from `GATEWAY_ROUTES_PATH` and answers `X-Model-Route` (#2107); `execution.phase_routes` is consumed behind `AIFACTORY_PHASE_ROUTES=on` (#2108). Both are off by default. (#2112)
- Commits stamp a `Plan-Slug` trailer so a deploy can be joined to its plan. (#2109, #2111)
- In-pod agent paths still open are refused under FORBID. (#2095, #1932, #2104)

### Fixed

- Memory: a cross-process lock, pool merge and Graphiti caps. (#389, #2110)

### Changed

- GitHub service callers use the provider protocol; factory-github re-vendored (RFC-0022 2b). (#2103)
- Agent sandbox `.hub-sha` pinned to hub main merge fa47f57. (#2102)
- CI installs a pinned gVisor release verified by sha512 instead of apt. (#2100, #2105)

### Tests

- The marker-nonce dispatch test isolates project settings. (#2101, #2106)

## 3.13.1 - 2026-11-17

Merged to `dev` since 3.13.0.

### Security

- Agent sandbox: a git metadata baseline and refusal of remote programs in the sandboxed git environment (#2090, #3737).

### Documentation

- GitHub App setup gotchas and verified cutover (#2092); intent, spec and plan for Job-only agent flags (#2096) and GitOps SIEM wiring (#2097).

## 3.13.0 - 2026-11-17

Merged to `dev` since 3.12.0.

### Added

- Memory (RFC-0021): loaded gotchas are ranked by last confirmation, a scratchpad
  observation layer records dead ends for recall, and validation and trust gates
  decide which scratchpad signals are promoted (#2091).

### Security

- `AIFACTORY_CORRECTION_BACKEND=kubejob` runs the QA fixer of `POST /tasks/{id}/apply-correction` as a Kubernetes Job, so the TFactory fix loop works under `AIFACTORY_FORBID_INPOD_AGENTS`. The fix returns as a validated, size-capped file set applied all-or-nothing with a base-hash conflict check; no GitHub credential in the Job, scoped S3 credentials required, no in-pod fallback. Off by default; unset keeps the 409 refusal (#2116).
- `AIFACTORY_REVIEW_BACKEND=kubejob` runs PR review and task clarification sessions as Kubernetes Jobs; only `review_{N}.json` or the capped clarification text returns to the control plane. Off by default (#1932, slice A4).
- `AIFACTORY_FORBID_INPOD_AGENTS=true` refuses in-pod agent spawns for spec creation, builds, PR review and clarification, unless `AIFACTORY_LOCAL_DEV=1`. Off by default (#1932).

### Fixed

- Run transcripts (#2059): a completion event links only transcripts newer than
  the build's dispatch, so a run that dies before upload no longer shows the
  previous run's URI; spec Jobs now record and upload a transcript; a Job that
  receives SIGTERM tries the upload (bounded, `AIFACTORY_TRANSCRIPT_SIGTERM_SECONDS`)
  before exiting; the server warns at startup when the chart reaches more than
  one replica (`AIFACTORY_REPLICAS`), since revert-PR idempotency is per process.

## 3.12.0 - 2026-11-17

Merged to `dev` since 3.11.1.

### Security

- Auth failures (rejected token, failed login, bad refresh token, rejected
  WebSocket token) can be pushed to the OpenObserve `audit_chain` stream as
  `action = "auth.failure"` so factory-gitops `security-alerts` can count them.
  Off by default (`AIFACTORY_AUDIT_SIEM_*`, chart `auditSiem`); no token, email
  or path is sent. Failed logins and bad refresh tokens now also write the
  chained audit row (#2079, #2082).
- Agent children: a classic GitHub token with admin scopes is warned about or,
  with `AIFACTORY_AGENT_TOKEN_ADMIN_POLICY=refuse`, withheld; the GitHub App
  manifest permissions are widened (#1973, #2083).
- `APP_REQUIRE_ENV_SECRETS=true` makes startup fail when `APP_API_TOKEN` or
  `APP_JWT_SECRET` is empty (default off); transcript objects are keyed by the
  project-qualified job id (#1931, #2059, #2080).
- Build/spec Jobs also get the logins of operator-enabled failover providers
  (#2047, #2076).

### Changed

- Baked agent CLIs: claude-code 2.1.325, gemini-cli 0.68.0, codex 0.169.0
  (#2043).
- Re-vendored hub shared packages `factory_common` and `agent_sandbox` (#2081,
  #2084).
- The auto-PR `Authored by agent` / `Originator` lines follow
  `AIFACTORY_AGENT_COMMIT_TRAILERS` like the commit trailers (#2062). Documented
  `AIFACTORY_MODEL_GATEWAY_URL` / `_TOKEN` in the environment reference,
  `.env.example` and chart (`modelGateway`, default off) (#2079).

## 3.11.1 - 2026-11-16

Review fixes merged to `dev` since 3.11.0.

### Security

- Script runners: refuse only absolute non-system paths, `..` paths and
  basenames that shadow a base or validated command; `./tool`,
  `node_modules/.bin/x` and `.venv/bin/x` reach the unchanged allowlist
  check. Router dependency also binds a body `projectId` to the token's
  access check and org pin on writes (#2055, #2053, #2075).

### Bug Fixes

- CLI login terminal is bound to its owner, returns the session id and
  writes the login command through the session; a project-less terminal
  session is usable by its owner alone (#2067, #2074).

## 3.11.0 - 2026-11-16

Everything merged to `dev` since 3.10.16. Security hardening across the
WebSocket, terminal, sandbox, Kubernetes Job and script-runner surfaces,
per-org GitHub App installation tokens, spec creation as a Kubernetes Job
(behind `AIFACTORY_SPEC_BACKEND`), full per-run transcripts, memory
write gating, an anti-loop guardrail and a build-Job model gateway route.

### Security

- Scope `/ws/events`, `/ws/logs`, `/ws/progress` and per-task sockets to the
  caller's orgs; accept scoped `acw_` keys on WebSocket (#2027, #2061, #2050,
  #2017).
- Bind terminal PTY sessions to owner and project (#2067).
- Keep the control plane's GitHub token out of agent children (#2030).
- Run script runners only from files tracked at the base ref, and close the
  #1948 review bypasses (#2010, #2055).
- Scope each Kubernetes Job's S3 access to its task prefixes (#2052).
- Seed only the CLI logins a Job's providers use; phase markers cannot set
  terminal state (#2047, #2046).
- Adopt the shared `agent_sandbox` package, re-vendor it, skip catalog MCP
  servers the sandboxed agent cannot credential (#2057, #2068, #2058).
- dnspython 2.9.2 (CVE-2026-128089); chainguard/python digest bump clears
  libexpat1 CVEs (#2031, #2018).

### New Features

- Per-org GitHub App installation tokens, wired to the remaining paths
  (#2039, #2053).
- Spec creation as a Kubernetes Job, behind `AIFACTORY_SPEC_BACKEND` (#2026).
- Store a full redacted per-run transcript and link it from the completion
  event (#2056).
- Agent identity and originator on completion events and the PR body (#2062).
- Revert PR after a post-merge regression, with QA fallback capture (#2060).
- Default-on anti-loop guardrail and per-run token ceiling (#2051).
- Memory: exact-repeat write gate, per-session-type caps, `last_confirmed_at`
  and demotion (RFC-0021, #2019, #2063, #2049).
- Per-key expiry and rotation runbook for trusted-plan keys (#2069).
- Route the build Job OpenAI-compatible plane through the model gateway via
  `AIFACTORY_MODEL_GATEWAY_URL` (#2070).
- Confirm the Copilot review request; add copilot-ruleset reviewer (#2029).

### Improvements

- Alembic hook Job for `migrations.autoApply=false`, hardened (#2004, #2040).
- Forward `AIFACTORY_AGENT_COMMIT_TRAILERS` to build Jobs (#2015).
- Bump baked agent-CLI pins: claude-code 2.1.319, gemini-cli 0.67.0,
  codex 0.167.0 (#2011).
- Settle spec-job review follow-ups before the kubejob flag (#2045).
- Docs site refresh and compliance wording fixes (#2041, #2016); dependency
  bumps (#2020, #2032, #1992).

### Bug Fixes

- Load the completion emitter as a package (#2065).
- Isolate gh tests from the host login (#2044).

---

## 3.10.16 - 2026-10-30

Every run gate (solo, require-review, plan approval, model and thinking)
is read once at run start, coder and QA model selection comes from the
source spec dir, the synthetic correlation key is project-scoped, remote
MCP tool calls work on mcp 2.x, and joserfc moves to 1.7.5. One
behaviour change (the `af-` key); the build env gains the internal
`AIFACTORY_TASK_ID`, set by the web server. No new operator env vars. No
migrations.

### Security

- **Every run gate is snapshotted once, before the first agent session
  (#1986, closes #1983).** `run.py` captures solo, require-review, the
  review state and approved plan, and the task metadata used for
  model/thinking into a frozen `RunGates` snapshot, and reads only that
  afterwards. A gate file forged by an agent mid-run (in-process, including
  kubejob builds) is never consulted. Cross-run persistence is not closed
  (follow-ups #1985, #1987).
- **Coder, parallel-runner and QA model/thinking come from the source spec
  dir (#1980, closes #1969).** An agent editing its worktree
  `task_metadata.json` can no longer pick its own model or thinking budget,
  or downgrade its QA reviewer.
- **joserfc 1.7.5.** `requirements.lock` moves joserfc 1.7.4 -> 1.7.5
  (CVE-2026-119283 HIGH, GHSA-jpxq-7h8p-2q76), and
  `apps/web-server/requirements.txt` gains a `joserfc>=1.7.5` floor next to
  Authlib, clearing the Trivy P0 gate (#1982). Not reachable in this code:
  the flaw is in `joserfc.jwe.decrypt_json` (JWE General JSON), and the
  OIDC client only verifies compact JWS ID tokens through
  `joserfc.jwt.decode`.

### Changed

- **Project-scoped synthetic correlation key (#1978, closes #1972).** The
  synthetic key is now `af-<project_id>:<spec_id>` (was `af-<spec_id>`,
  which collided across projects) on every emitter; `<repo>#<n>` keys are
  unchanged. A synthetic key over 128 characters logs a warning and is
  dropped (never truncated); an event with no key is skipped with a
  warning. The web server sets `AIFACTORY_TASK_ID` in the build env
  (local spawn and kubejob) so worker events carry the right task id.
  **Behaviour change:** a build started before this deploy has no
  `AIFACTORY_TASK_ID`, so its worker events land on a separate CFactory
  card.

### Fixed

- **Remote MCP tool calls work on mcp 2.x (#1977, closes #1974).**
  `messages_endpoint` sets the posting key on the message POST, after the
  existing session-owner check, so `tools/call` no longer fails with
  `missing auth context`. Remote MCP stays off in prod.

## 3.10.15 - 2026-10-30

Postgres pools are capped so the factory fleet fits the shared database,
the solo flag and the QA plan grants read their gate from the source spec
dir, and a task with an issue but no known repo gets a synthetic
correlation key. Two behaviour changes; new optional env vars
`DB_POOL_SIZE`, `DB_MAX_OVERFLOW`, `DB_POOL_TIMEOUT`,
`TEARDOWN_DB_POOL_SIZE`, `TEARDOWN_DB_MAX_OVERFLOW`. No migrations.

### Security

- **A resumed run reads solo mode from the source spec dir (#1967,
  closes #1958).** `solo` and `require_review` both come from the source
  spec dir, so a `soloMode` flag written into the worktree
  `task_metadata.json` no longer switches a resumed run to the solo flow.
- **QA plan-command seeding reads the approval gate from the source spec
  dir (#1970, closes #1955).** A forged worktree `review_state.json` or a
  flipped `requireReviewBeforeCoding` no longer grants a widened plan's
  `required_commands`. A `--project-dir` at a task worktree root maps to
  its source project; any other path under `.aifactory/worktrees`, or a
  spec with no source dir, grants nothing (QA still runs).

### Changed

- **Postgres pools are capped (#1971, closes #1963).** The main web
  engine uses 2 + 2 connections per pod (was 5 + 10), tunable with
  `DB_POOL_SIZE` / `DB_MAX_OVERFLOW`; the tenant-teardown CronJob engine
  uses 1 + 0 (`TEARDOWN_DB_POOL_SIZE` / `TEARDOWN_DB_MAX_OVERFLOW`).
  `pool_timeout` drops to 10 s (`DB_POOL_TIMEOUT`), so a saturated pool
  fails fast with `QueuePool limit ... reached`. Authz and merger
  handlers release their request session earlier. SQLite is unchanged.
- **Repo-scoped correlation key (#1966, closes #1960).** A task with an
  issue but no known repo now uses the synthetic `af-<spec_id>` key, in
  completion events, task rows, the from-issue response and the TFactory
  handoff, instead of a bare issue number. **Behaviour change:** a
  repo-less task already in flight under a bare number continues on a new
  CFactory card.

### Fixed

- **A `None` anchor key version no longer raises in logging (#1965,
  closes #1961).** Two log calls in `per_tenant_anchor_key.py` format the
  version with `%s` instead of `%d`.

### Docs

- Intent and spec for containing indirect execution via agent-written
  scripts (#1968, refs #1948). No code.

## 3.10.14 - 2026-10-30

OIDC ID-token hardening now actually applies, with one operator-facing
behaviour change: the ID token's `iss` must match `APP_OIDC_ISSUER_URL`.
The Ctrl+C resume re-checks plan approval, and a refused build-backend
launch returns 503 instead of 500. No new env vars, no migrations.

### Security

- **OIDC ID-token claims are enforced (#1957, closes #1954).** The #324
  `claims_options` and asymmetric-only alg list were passed to
  `oauth.register()`, where Authlib never reads them. The callback now
  pins `id_token_signing_alg_values_supported` to RS/ES/PS 256-512 and
  validates `iss` (essential, `APP_OIDC_ISSUER_URL` with or without a
  trailing slash), `aud` (essential, the client id) and `exp`. HS256 and
  `alg=none` are refused even when discovery advertises them.
  **Behaviour change:** `iss` must match the configured issuer, not just
  the discovery document. Azure AD v1 setups using
  `login.microsoftonline.com/<tid>` must switch `APP_OIDC_ISSUER_URL` to
  the v2.0 issuer.
- **The Ctrl+C resume re-checks plan approval (#1952, closes #1946).**
  "Continue without instructions" re-runs the approval check before
  restarting the agent, reading `review_state.json` and
  `task_metadata.json` from the source spec dir rather than the
  agent-writable worktree copy. When the approval no longer matches, it
  warns and shows the TO RESUME box instead of resuming. The coder's solo
  and review-required gate also reads the source spec dir.

### Fixed

- **A refused build-backend launch returns 503 (#1953, closes #1943).**
  `BuildBackendUnavailableError` (#1942) was swallowed into an opaque 500.
  `/start`, `/create-and-run`, `/from-plan` and `/from-issue` now return
  503 with the fixed reason `BUILD_BACKEND_UNAVAILABLE`; neither the
  exception text nor the raw env value reaches the caller.

## 3.10.13 - 2026-10-30

Security hardening of the build path, with seven behaviour changes. Plan
approvals stored before this release read as stale once and may need
re-approval. Build stdout control markers need a per-task nonce. Agent
launches are refused when the build backend cannot run. When review is
required, plan-command grants come only from the run-start plan. The Bash
hook no longer trusts the agent-writable security profile or
`.aifactory-allowlist`. Authz denials and rmux console attach/detach audit
rows are now committed on Postgres. Trivy P0 CVEs are cleared in Authlib,
dnspython and the images' py3-pip-wheel. No new operator env vars, no
migrations.

### Security

- **Authlib 1.9.1 and dnspython 2.9.0 (#1949).** `requirements.lock` moves
  Authlib 1.7.2 -> 1.9.1 (CVE-2026-96760 CRITICAL, CVE-2026-114615,
  CVE-2026-114616) and dnspython 2.8.0 -> 2.9.0 (CVE-2026-114605), and the
  Authlib floor in `apps/web-server/requirements.txt` rises to `>=1.9.1`,
  clearing the Trivy P0 gate. Not reachable in this code: the OIDC client
  verifies ID tokens with joserfc, and nothing calls `authlib.jose`.
- **py3-pip-wheel 26.2.2-r1 floor (#1951).** CVE-2026-114613 (HIGH,
  pip's vendored msgpack) in the pinned Chainguard base; floored in the
  runtime and gateway images. The gateway image also drops `py3.15-pip` and
  `py3.15-pip-base`, as runtime already did.
- **Build stdout control markers are authenticated (#1938, closes #1929).**
  The control plane accepts `__EXEC_PHASE__`, `__USAGE__` and the new
  `__RATE_LIMIT__` markers only with the build's per-task nonce
  (`<marker>:<nonce>:{json}`), passed to the build as
  `AIFACTORY_MARKER_NONCE` and stripped from every agent child env. A line
  with a missing or wrong nonce is plain log text. The `[PHASE_EVENT] k=v`
  and bare `{"phase"|"status"}` JSON parsers are removed, and so is the
  free-text rate-limit match: failover now triggers only on the SDK's
  `error == "rate_limit"`. Builds in flight during the rollout lose live
  phase and cost updates until they finish; completion is unaffected.
- **Agent launches fail closed when the build backend cannot run (#1942,
  refs #1932).** An unknown `AIFACTORY_BUILD_BACKEND`, or `kubejob` without
  `DATABASE_URL`, makes start, both drains and spec creation raise
  `BuildBackendUnavailableError` instead of running agents in the
  web-server pod. At startup such a config logs an ERROR and the server
  keeps serving the UI; in-cluster `subprocess` logs a WARNING. Unset is
  still `subprocess` for local dev. Prod (`kubejob` with `DATABASE_URL`)
  is unchanged.
- **Plan-command grants come from the run-start plan when review is
  required (#1945, closes #1940).** The coder loop and parallel wave
  children no longer re-read the live, agent-writable
  `implementation_plan.json` before each session. Runs that do not require
  review behave as before.
- **The Bash hook no longer trusts the agent-writable profile (#1947,
  closes #1944).** The command allowlist is built in memory from fresh
  detection once per process and worktree, plus in-process plan grants;
  `.aifactory/.aifactory-security.json` is now output only. Write/Edit and
  Bash commands that name the profile are refused. `.aifactory-allowlist`
  is limited to `(BASE_COMMANDS | PLAN_GRANTABLE_COMMANDS) - DENY_COMMANDS`
  and is write-protected; other names need the env-only
  `AIFACTORY_EXTRA_ALLOWED_COMMANDS`. Grants that `trusted_plan.py` writes
  to the file at ingest are no longer read (the coder loop re-seeds them
  in-process).

### Changed

- **Plan approval binds plan content, not raw bytes (#1934, closes #1924).**
  The approval hash ignores progress keys (status, notes, timestamps, QA
  fields, `chunks` beside `subtasks`) and also accepts the plan model's
  saved form, so progress writes and wave-engine saves no longer make an
  approval stale. Any content edit still invalidates it. The plan-command
  allowlist reads the same content, so commands placed only in progress
  keys are no longer granted. **After deploy:** approvals stored before
  this release read as stale once (fail closed). Tasks with
  `task_control.planApproved` still resume via start; others need
  re-approval.

### Fixed

- **Authz denials are committed (#1936, closes #1919).** `authz.denied` and
  `gate.rejected` rows were rolled back with the request session on
  Postgres; they are now written on their own session. The audit chain
  head is read under `pg_advisory_xact_lock`, with
  `created_at = clock_timestamp()` on Postgres, so concurrent writers keep
  one linear chain. The 403 is unchanged.
- **rmux console attach/detach audit rows are committed (#1941, closes
  #1939).** Same fix as #1936.
- **Planner prompt no longer asks for `selectedSkills` (#1937, closes
  #1927).** The step never affected its own build. No runtime change.

### Dependencies

- GitHub Actions group (#1877): setup-python 7.1.0, setup-uv 10.3.2,
  docker/login-action 4.7.0, codeql-action 4.39.1.
- Docs site (#1865, #1866, #1867, #1868): dompurify 3.4.17, fast-uri
  3.1.9, launch-editor 2.14.2, body-parser 1.20.9.

## 3.10.12 - 2026-10-27

Five behaviour changes: `acw_` API keys authenticate for the first time
(with expiry, owner status, a live role cap and org binding), viewers can
no longer mint write-scoped keys, a JWT `role=admin` no longer bypasses org
checks, `GET /api/admin/access-review` takes only `?org_id`, and
`GET /api/audit/export` needs org admin. Remote MCP now authorizes each call
as the calling key; it stays off by default (`AIFACTORY_MCP_REMOTE_ENABLED`).
A task needing plan review now always pauses after its planner, and
auto-fix routes need project roles. One new env var:
`AIFACTORY_AGENT_COMMIT_TRAILERS` (default off). The model
gateway ships as a separate `-gateway` image that nothing deploys. No
migrations.

### Changed

- **`acw_` keys authenticate (#1914, closes #1913).** Before, every real key
  failed (REST 401, stdio and remote MCP 500). The lookup now refuses a key
  whose owner is missing or deactivated, a key past `expires_at`, a key whose
  org is deleted, and a key with no effective scopes. Effective scopes follow
  the owner's current role in `key.org_id` (below member: `mcp:read` only; no
  membership: none). REST needs the explicit `api` scope. Key principals are
  bound to `key.org_id` for project access, list filters, project create,
  org-role routes and git-credential routes. Mint with `expires_in_days` now
  works on Postgres.
- **Viewers cannot mint write-scoped keys (#1911, closes #1908).**
  `POST /api/keys` gives a caller below `member` a 403 for any scope other
  than `mcp:read`. Existing keys are not revoked (#1914 caps them live).
- **`is_service_principal` trusts only `is_service` (#1911, closes #1909).**
  A JWT with `role=admin` no longer bypasses org checks. Auth-disabled dev
  principals are marked `is_service`, so dev mode is unchanged.
- **`GET /api/admin/access-review` streams only the gated org (#1916, closes
  #1915).** It takes only `?org_id`; `?org` is gone. Before,
  `?org_id=A&org=B` let an admin of A read B's roster.
- **`GET /api/audit/export` requires org admin (#1916).** Non-service callers
  must pass `org_id` and hold `admin` in it (read from the DB). An `acw_` key
  can export only its own org. Service principals are unchanged.
- **Remote MCP authorizes each tool call as the calling key (#1917, closes
  #1910).** Read tools need viewer and write tools need member on the
  project the call proxies to; `list_projects` is filtered to the key's org;
  ids are validated against path escapes; an SSE session accepts messages
  only from the key that opened it. Remote MCP stays off unless
  `AIFACTORY_MCP_REMOTE_ENABLED` is set; it is not set in factory-gitops.
- **Plan-review gate decided from pre-planner state (#1926, closes #1922).**
  A task that needs plan review always pauses after its planner session; a
  planner clearing the flag or forging `review_state.json` has no effect.
  An approval without `spec_hash` no longer counts. Start passes `--force`
  only on a hash-valid approval or the server's `task_control.planApproved`
  record (set by approve-plan, cleared by reject-plan and any plan-review
  pause); otherwise the task is held in plan review.
- **Auto-fix routes need project roles; reused specs are not forced past
  review (#1928, closes #1925).** GET queue needs `viewer`; GET config,
  check-new and `{N}/start` need `member`; PUT config needs `admin`. GET
  config returns the bot token masked (`********`); PUT keeps the stored
  token on the mask or a missing field, and `""` clears it. Starting an
  issue whose spec already exists no longer forces past plan review.
  `requireHumanApproval` now sets `requireReviewBeforeCoding` on created
  specs.
- **Worktree spec sync mirrors only allowlisted build files (#1923, closes
  #1921).** On the subprocess backend an agent could overwrite canonical
  `task_metadata.json`, `review_state.json`, `COMPLETED.json` and others
  from its worktree. Only `token_usage.json`, `guardrail_halt.json` and
  `handback_received.json` are mirrored now. Kubejob builds never ran this
  sync.

### Added

- **Agent commit trailers, off by default (#1907, Factory#1960 slice 3).**
  `AIFACTORY_AGENT_COMMIT_TRAILERS` adds `Agent-Identity`, `Autonomy-Tier`
  and `Originator` trailers to AIFactory's parallel-wave and safety-net
  commits. Off leaves the commit argv unchanged. With the flag on, the
  local `merge --no-ff`, the Approve squash and the PR-endgame auto-merge
  carry them too, and the squash body becomes only the trailer block
  (#1918).
- **Model gateway image (#1912, Factory#1959 stage 0a).**
  `ghcr.io/olafkfreund/aifactory:{sha-*,latest,v*}-gateway`, built and
  Trivy-scanned on PRs, cosign-signed by digest on deploy and release, and
  SBOM-attested on release. Its own env vars (`GATEWAY_UPSTREAM_URL`,
  `GATEWAY_UPSTREAM_API_KEY`, `GATEWAY_CLIENT_TOKEN`, `GATEWAY_PORT`) apply
  to the gateway container only. Nothing deploys it.

### Deprecated

- **The LiteLLM sub-chart (#1912).** Chart comments and a docs admonition
  only; removal is a later slice.

## 3.10.11 - 2026-10-27

Four behaviour changes: `APP_DEBUG` no longer relaxes the disable-auth or
wildcard-CORS boot guards (each has its own opt-in), and
`POST /api/tasks/from-issue` now checks project membership and binds a
declared repo to the project's own repo.
Four new env vars: `APP_ALLOW_INSECURE_AUTH`, `APP_ALLOW_WILDCARD_CORS`
(both default `false`), `AIFACTORY_ROUTE_RESOLUTION` (default `off`) and
`AIFACTORY_MODEL_CATALOG_PATH` (default unset). No migrations.

### Changed

- **`APP_DISABLE_AUTH` off loopback needs `APP_ALLOW_INSECURE_AUTH` (#1895,
  Factory#312).** `APP_DEBUG=true` alone no longer lets the server boot with
  auth disabled on a non-loopback host. Same name as PFactory and TFactory.
  Never set in production.
- **A wildcard CORS origin needs `APP_ALLOW_WILDCARD_CORS` (#1902,
  Factory#312).** `APP_DEBUG=true` alone no longer lets the server boot with
  `*` in `APP_CORS_ORIGINS`. With the opt-in it still warns and turns off
  credentialed CORS. An explicit allowlist is unchanged.
- **`POST /api/tasks/from-issue` requires `member` on the target project
  (#1899, closes #1898).** A foreign `acw_` key gets 403. The legacy service
  token (intake poller) is unaffected.
- **A `repo` declared to `POST /api/tasks/from-issue` must be the project's
  own repo (#1901, closes #1900).** Host, path and provider are compared
  against the project's `gitRepo`, `clonedFrom` and checkout `origin`;
  anything else, or a declaration on a project with no known repo, gets 400.
  A request without `repo` is unchanged.

### Added

- **Catalog route resolution, off by default (#1896, Factory#1959 slice 5).**
  `AIFACTORY_ROUTE_RESOLUTION` (`off`/`shadow`/`on`) resolves a contract
  route tier to a model from the RFC-0014 catalog at
  `AIFACTORY_MODEL_CATALOG_PATH`, replacing only the built-in `DEFAULT_TIERS`
  fallback. Run `shadow` first: the catalog must mark superseded models
  `available: false`.
- **Task originator recorded at intake (#1897, Factory#1960 slice 2).**
  `originator` and `agent_identity` are stored in the spec's
  `requirements.json` for MCP, REST/CLI, project and GitHub-import intake
  (from-issue only when fetched through the project's provider), and returned
  by `GET /api/tasks/{id}`. Unknown stays null. No migration.

### Fixed

- **Comma-separated `APP_CORS_ORIGINS` no longer crashes boot; a `null`
  origin is treated like `*` (#1904, closes #1903).** An empty
  `APP_CORS_ORIGINS=` now means no origins; unset keeps the localhost
  defaults.

### CI and tests

- Triage tests import `server.config` one way (#1894, clears a CodeQL note
  from #1892).

## 3.10.10 - 2026-10-26

Two behaviour changes: the stdio-MCP task proxies now enforce project access,
and an `acw_` key can no longer mint keys.
One alembic migration (`7a1f3c9e2b50`, adds `api_keys.autonomy_ceiling`).

### Changed

- **MCP task proxies enforce project access (#1885, closes #1882; #1891).**
  `/api/mcp-stdio/...` routes now check the `acw_` key owner's project role as
  the REST routes do, after the scope check. Write routes (create-and-run,
  start, stop, recover, approve-plan, apply-correction, create-pr, merge) need
  `member`; read routes (task details, status, logs, diff) need `viewer` and
  return 403/404 for a foreign project. `/projects`, `/tasks` and
  `/tasks/running` are filtered to the key owner's orgs. The legacy service
  token and an `acw_` key with no user stay service principals and are
  unaffected.
- **An `acw_` key can no longer mint keys (#1887).** `POST /api/keys` with an
  `acw_` key gets a 403; mint keys with a user session.

### Added

- **Autonomy ceiling and agent identity on `acw_` keys (#1887,
  Factory#1960 slice 1).** New nullable `ApiKey.autonomy_ceiling`
  (`low`/`medium`/`hard`, no default) via alembic `7a1f3c9e2b50`, and a derived
  `agent_identity` (`agent:aifactory/<key_id>`). The key create and list routes
  accept and return them. Only an org admin can set a ceiling (403
  otherwise). Not wired into the merge path yet, so no merge
  decision changes.
- **MCP `task_apply_correction` passes `triage` through (#1881, closes #1874).**
  Adds the missing `POST /api/mcp-stdio/tasks/{task_id}/apply-correction`
  proxy route (gated by `task:write`), so the MCP tool works again under the
  3.10.9 triage default. A 422 without triage now explains both fixes.
- **TFactory ingest forwards the pre-overlay signed contract (#1883,
  TFactory#1432).** Sent as top-level `signed_contract` for signed, non-held
  contracts; `contract` is unchanged. Warn mode only on the TFactory side.

### Fixed

- **Completion webhook sends `APP_API_TOKEN` to CFactory (#1888,
  CFactory#501).** Completion and outbox POSTs to `/api/events` carry
  `Authorization: Bearer $APP_API_TOKEN`, only when the target matches the
  configured webhook origin. No token, no header. CFactory is in warn mode.
- **`GET /api/tasks?project_id=<unknown>` returns 404, not 500 (#1890, closes
  #1889).** Also fixes the MCP `task_list` proxy.
- **SBOM attestation fits rekor's size limit (#1884, closes #1879).** Each
  image's SPDX SBOM is attested without file entries (packages kept), after
  the 3.10.9 -nix attestation exceeded rekor's 24 MiB request limit.

### CI and tests

- P0 acceptance image build is cached in a gha layer cache (#1880, closes
  #1875).
- Test pins the provider credentials that reach dispatched Jobs (#1886,
  Factory#1959).

### Chores

- Baked agent-CLI pins: claude-code 2.1.310, gemini-cli 0.65.0, codex 0.164.0
  (#1871).

## 3.10.9 - 2026-10-26

Two behaviour changes: the runtime image moves to CPython 3.15, and
apply-correction now requires a triage block by default.

### Changed

- **Runtime image moves to CPython 3.15 (#1873, closes #1842).** The image is
  built on the current `cgr.dev/chainguard/python:latest-dev` digest
  (CPython 3.15.0). A new `py-build` stage compiles the venv; lxml, xmlsec and
  real-ladybug build from sdist with `--require-hashes` kept, and `runtime`
  adds the system `xmlsec`/`libxml2-16`/`libxslt` libraries. The lock is
  recompiled for 3.15 (pydantic 2.14, asyncpg 0.32, grpcio 1.84.1, uvloop 0.23
  and others). The CI P0 docker job now allows a 1800 s image build in a
  50-minute job.
- **Apply-correction requires a triage block by default (#1872,
  TFactory#1431).** `APP_REQUIRE_CORRECTION_TRIAGE` now defaults to on: a
  `POST /api/tasks/{id}/apply-correction` with no `triage` block, including a
  markdown-only call, gets a 422 before anything is written. TFactory 0.9.42
  sends triage on every handback path (TFactory#1436). Opt out with
  `APP_REQUIRE_CORRECTION_TRIAGE=false`. Known gap: the MCP
  `task_apply_correction` tool has no triage input yet, so it also gets the 422
  until #1874 lands.

### Security

- **Outbound PII scrub on direct `claude --print` spawns (#1870, closes
  #1860).** Clarification and insights task-from-chat now scrub the prompt
  before building argv, honouring the kill-switch and the project data
  classification as in #1862. Clarification fails closed to its skip default.

## 3.10.8 - 2026-10-24

### Security

- **Outbound PII scrub is mandatory for regulated projects (#1862,
  Factory#320).** A new project setting `dataClassification`
  (`public|internal|confidential|regulated`) is stored as
  `AIFACTORY_DATA_CLASSIFICATION`. Projects classified `regulated` now always
  get outbound PII scrubbing: the `LITELLM_AUDIT_SCRUB_OUTBOUND=false`
  kill-switch and per-adapter `_scrub_outbound` pins are ignored for them, and
  an unreadable settings store fails closed to `regulated`. The default
  classification stays `internal`, and the other tiers are unchanged. A bad
  value is a 422. Direct `claude --print` spawns are a known gap, tracked in
  #1860.

### Added

- **Verify verdict and vote split as PR evidence (#1863, Factory#1963).**
  Auto-merge PRs get a "Verify evidence" section in the body with the verify
  verdict, TFactory's vote split and the floor signals (host CI, VAL against
  the floor, CI parity). The verdict is evidence; the deterministic floor still
  decides, and a write failure never changes the gate result.
- **Optional `APP_REQUIRE_CORRECTION_TRIAGE` gate (#1861, closes #1858).** When
  on, `POST /api/tasks/{id}/apply-correction` rejects a request with no
  `triage` block with a 422 before anything is written. Default off until
  TFactory skills post a triage block (TFactory#1430).
- **Memory duplicate-rate baseline (#1856, RFC-0021, #389).**
  `scripts/memory_dup_baseline.py` and the first measured baseline in
  `docs/dev/memory-baseline-2026-10.md`.

### Chores

- Weekly CodeQL ratchet caller and baseline (#1857, Factory#813).
- vite 7.3.6 -> 7.3.7 (#1849); @vitest/mocker and vitest bump (#1850).

## 3.10.7 - 2026-10-24

### Fixed

- **Four real CodeQL hygiene alerts (#1853, Factory#813).** The
  `_refresh_to_remote_base` log lines now pass branch, path and git stderr
  through `sanitize_log` (log injection), a no-op `terminal_status`
  self-assignment is gone, and `_WrappedResponseStream._capture` initialises
  `msg_type` before its `try`, with a regression test.

### Tests

- **A pass verdict cannot merge past a red floor (#1854, Factory#1963).** An
  end-to-end test through `run_pr_endgame` and the real `watch_and_finish`
  proves that red host CI, VAL below the floor, or `ci_parity` false never
  calls `merge_pr`.

### Chores

- follow-redirects 1.16.0 -> 1.16.1 in `/docs` (#1845).

## 3.10.6 - 2026-10-24

### Security

- **npm-bundled undici 6.29.1 and brotli floors (#1851).** The npm
  vendored-deps overlay moves undici 6.28.1 -> 6.29.1 (CVE-2026-109869) and apk
  floors pull `libbrotlicommon1`/`libbrotlidec1`/`libbrotlienc1` to 1.2.0-r7
  (CVE-2026-111497), clearing the new HIGH CVEs the Trivy P0 gate reported.
- **dompurify 3.4.17 (#1851).** The override floor moves to `^3.4.17`, past
  GHSA-cg2g-xh64-v4q7 (critical) and GHSA-mrv2-3pqr-j5jr, which failed the
  Trivy P0 gate on the frontend lockfile.

## 3.10.5 - 2026-10-22

### Security

- **Runtime image floors (#1841).** apk floors pull `curl` and
  `libcurl-openssl4` to 8.23.0-r0 and `ca-certificates-bundle` to
  20260909-r3, and certifi moves to 2026.10.19, clearing the new HIGH CVEs the
  Trivy P0 gate reported.
- **`apk del` no longer pretends to remove `py3-pip-wheel` (#1844,
  TFactory#1350).** python-3.14 depends on it, so apk refused and exited 0. It
  now ships deliberately, and the build asserts the pip packages that are
  removed really are gone.

### Fixed

- **An unmeasured value is not a definite answer (#1557).** The merge baseline
  and the bwrap probe no longer treat a missing measurement as a pass or a
  fail.

### Documentation

- **Kubejob is the supported isolated host for trusted plans (#1846, closes
  #1760 and #1724).** `host_isolated()` stays kubejob + durable store only; the
  PID-namespaced sandbox is not widened, because a same-uid agent could read the
  per-call GitHub token.

### Chores

- Dependabot ignores `chainguard/python` digests until the CPython 3.15 move
  (#1843, tracked in #1842).

## 3.10.4 - 2026-10-20

### Security

- **aiohttp 3.14.3 -> 3.14.5 (#1836).** Fixes CVE-2026-111064 (no initial
  request/header timeout) and GHSA-2g87-pp6c-29x5 (unbounded memory and CPU
  on crafted requests). yarl moves 1.24.5 -> 1.25.1 with it. The Trivy gate
  on PRs to dev failed until this landed.
- **Server-side git no longer runs repo filters, and a late baseline is
  visible (#1832, PR #1837).** `merge_driver_pins` now also pins
  `filter.<x>.clean`, `.smudge` and `.process` empty for every configured
  filter, and every server-side `git status`, `git add`, worktree-reading
  `git diff` and the unforced `git worktree remove` use the pins. A
  `required` filter is left unpinned, so git exits 128 and the call fails
  closed; if the pins cannot be read the call refuses and a status probe
  reports "has changes". The git metadata baseline is now recorded before
  the spec pipeline's agents and before a build's first agent session, which
  covers direct mode and builds without workspaces. A baseline taken late
  still passes, but the build output now prints `WARNING: git metadata
  baseline taken late for <repo>; changes made before now are not detected`.
- **Git metadata baseline follow-ups (#1832).** The baseline now also
  tracks `lfs.customtransfer.*.path`, `lfs.*standalonetransferagent` and
  `submodule.*.update` set to `!cmd`, so a change to any of them fails the
  check. With `extensions.worktreeConfig`, each worktree's
  `config.worktree` is compared with its own baseline, so one worktree's
  config no longer reads as drift in another, and a change to it is still
  reported. A project slug of `.git-baselines` is refused, and
  `resolve_pr_conflicts` removes a baseline file it created for a build
  clone. A repo whose old baseline holds per-worktree keys reports drift
  once; rebaseline with `python -m core.git_metadata --rebaseline <path>`.

### Changed

- **Baked agent-CLI pins (#1411):** `@anthropic-ai/claude-code` 2.1.303,
  `@openai/codex` 0.163.0, `@google/gemini-cli` 0.64.0. PFactory and
  TFactory pin the same versions.
- Dependency bumps: GitHub Actions group (#1744: setup-uv 10.3.0,
  kind-action 1.15.1, setup-node 7.1.0, sbom-action 0.24.3, codeql-action
  4.39.0, upload-artifact 7.0.2, download-artifact 8.0.2); npm
  source-map-js 1.2.2 (#1739); and in `/docs` source-map-js 1.2.2 (#1654),
  shell-quote 1.12.0 (#1653), proxy-addr 2.0.8 (#1655) and compression
  1.8.2 (#1656).

## 3.10.3 - 2026-10-17

### Added

- **Opt-in repo lint gate (#1742).** With `AIFACTORY_REPO_LINT_GATE=1`, the
  trailing gates run the target repo's CI linters that AIFactory has a
  curated command for (`ruff check .`, `flake8`, `ktlint`), never the CI
  step text. A lint that fails goes to `GATE_FAILURES.md` and the QA fix
  loop; a missing tool reads `skipped`. The planner prompt also names the
  linters CI runs. Off by default, because it can fail builds that pass
  today. `ci_linters` now refuses a repo with more than 64 workflow files.

### Security

- **Legacy and from-issue tasks need a real verified green to auto-merge (#1697).**
  Tasks without a signed contract (including MODE 0 from-issue tasks) now
  go through the same merge-time gate as signed ones: auto-merge needs a
  TFactory pass and green host CI on the head commit. A missing verdict or
  missing CI now counts as not passed, and `task_metadata.json` can only
  tighten these signals, never loosen them. The path risk floor is always
  enforced for these tasks, whatever `AIFACTORY_PATH_RISK_FLOOR_ENFORCE`
  says. **Breaking for projects without TFactory or without CI:** their
  legacy and from-issue tasks no longer auto-merge. The PR stays open and
  the watcher times out to a human stop.
- **Agent children can no longer read the parent's secrets through `/proc` or `$HOME` (#1762).**
  Each agent CLI spawn (Claude SDK paths, codex, copilot, gemini/antigravity,
  opencode and the tool-loop Bash) gets a private 0700 HOME that holds only
  that CLI's login file and a `.gitconfig` with `user.*` and `safe.directory`.
  A refreshed login is written back only if the real file is unchanged. If
  the private HOME cannot be built the spawn fails; nothing falls back to the
  real HOME. Agent children also get an env allowlist (#1757), so
  `SSH_AUTH_SOCK` and other inherited names are dropped. Breaking for
  operators: agents lose `~/.ssh` and home-folder tool configs; add needed
  env names with `AIFACTORY_AGENT_ENV_EXTRA`, and name an MCP server's host
  vars with `env_keys`. On local runners the `/proc` window stays open (#1724).
- **The merge gate binds the TFactory verdict to the head commit and checks the base branch's required checks (#1766).**
  A TFactory verdict counts only when its `source_sha` equals the head being
  merged; a missing, empty or different SHA means not passed. The PR watcher
  now also stops at its `max_minutes` deadline. Once host CI is green, every
  required check of the base branch (classic protection and rulesets) must be
  present and green on the head; red refuses, missing or pending holds, and a
  token that cannot read them holds the merge. **Breaking until TFactory
  returns `source_sha` (TFactory#1378):** every gated auto-merge holds
  (`merge_gate_timeout`). PR #1824.
- **Server merges, rebases and previews no longer run a planted merge driver (#1761).**
  Every `merge.*.driver` key is pinned empty (`-c merge.<name>.driver=`) on
  the `merge-tree` previews and on the real merge and rebase sites, so git
  reports a conflict instead of running the program. If the keys cannot be
  read, previews report conflicts and merges do not start. Real merge drivers
  no longer run on server merges either, so files they would resolve show as
  conflicts. The `--no-ext-diff` scan now also covers `show`, `blame`,
  `range-diff` and `stash show -p`. PR #1829.
- **Server merges are refused when the repo's git metadata changed since its baseline (#1746, #1747).**
  When a worktree is created, SHA-256 hashes (never values) of the
  exec-bearing local git config keys (including `merge.*`, `filter.*`,
  `diff.*`, `core.attributesFile`) and of `info/attributes` are recorded in
  `~/.aifactory/git-baselines/` (or `AIFACTORY_GIT_BASELINE_DIR`). Every
  server merge, rebase and preview, and the end of each agent session, checks
  them and refuses on any change, naming the keys. A human re-baselines with
  `python -m core.git_metadata --rebaseline <repo>`. A repo without a
  baseline gets one at its first check, with a warning. PR #1818.
- **`pnpm`, `yarn`, `bun` and `uv run` check the program they run implicitly (#1812).**
  A first word that is not a built-in subcommand is checked as a command
  (`pnpm nc` checks `nc`), `uv run` and `bun run` targets are checked, and
  `pnpm recursive`, `yarn workspace` and `yarn workspaces foreach` are
  followed. Unknown global options and options on `uv run`/`bun run` are
  refused. **Breaking:** script shorthands such as `pnpm build`, `yarn lint`
  or `bun run dev` are refused unless the name is allowlisted; `pnpm run
  <script>` and `yarn run <script>` still work. `uv run --frozen …` is
  refused. PR #1823.

### Fixed

- **Agents see the image's pre-baked npm globals and Playwright browsers again (#1757).**
  The private agent HOME hid the npm global prefix set in `~/.npmrc` and the
  browsers under `~/.cache/ms-playwright`, so `npx` MCP servers fetched from
  the registry again and Playwright reported a missing executable. The agent
  env now sets `NPM_CONFIG_PREFIX` (the `.npmrc` itself is not copied, as it
  can hold tokens) and `PLAYWRIGHT_BROWSERS_PATH`, and allows
  `PLAYWRIGHT_BROWSERS_PATH`, `PLAYWRIGHT_SKIP_*` and `FONTCONFIG_FILE`.
  PR #1828.
- **A build has one owner: start and approval no longer stop a running build, and orphans are reaped only on proof (#1704, #1705, #1714).**
  Start and plan approval answer 409 while the build is running anywhere (or
  the store read fails) instead of stopping it. Running rows record their
  pod and boot; another pod's row is failed only when its pod returns 404.
  The reaper lists task Jobs that no running row names and deletes those
  older than 10 minutes one at a time, but only logs "would delete" unless
  `AIFACTORY_JOB_SWEEP_DRY_RUN=false`. A failed Job dispatch holds the
  credential until the Job is confirmed gone. PR #1819.
- **A failed gate Job names the pod phase (#1737).**
  On a non-success result the gate output ends with the pod phase and each
  container's waiting or terminated reason, e.g. `[pod Pending; runner:
  waiting ErrImagePull (...)]`, or `[no pod found]`. PR #1831.
- **The remote MCP router works on mcp 2.x (#1820).**
  `server/mcp_remote/server.py` uses the mcp 2.x `Server(on_list_tools=,
  on_call_tool=)` API instead of the removed decorators, so enabling
  `AIFACTORY_MCP_REMOTE_ENABLED` no longer fails with an `AttributeError`.
  The web-server now requires `mcp>=2.0`, and the opt-in OpenAPI spec lists
  `/api/mcp-remote/sse` and `/api/mcp-remote/messages/`. PR #1827.

## 3.10.2 - 2026-10-17

### Security

- **Server git and the web terminal pin the remaining agent-writable git config keys (#1745).**
  `child_env()` now also pins `core.askPass` (empty), `credential.helper`
  (reset, then `!gh auth git-credential` for github.com) and
  `sequence.editor`, and defaults `GIT_PAGER` to `cat`, which overrides
  `pager.<cmd>`. A `.git/config` an agent writes can no longer make the
  server run a program through any of them. The web terminal gets the same
  pins and keeps the user's `EDITOR`/`PAGER`. After the reset it re-adds the
  user's own system and global credential helpers (`store`, libsecret, glab),
  so HTTPS pushes from the terminal keep working, and a helper planted in the
  repo config still does not run. On the server, a host credential helper
  other than gh no longer applies to factory git. Use `GITHUB_TOKEN` or
  `gh auth login` there. Not covered: `filter.*` and merge drivers (#1761).
- **Git config and exec settings can no longer be smuggled in through the environment (#1754).**
  `GIT_CONFIG_COUNT`/`KEY_n`/`VALUE_n`, `GIT_SSH_COMMAND`, `GIT_EXEC_PATH`,
  `GIT_DIR` and every other `GIT_*` key outside a short safe list (author and
  committer identity, prompt, locks) are refused wherever a command sets them:
  as a prefix, through `env`, `export`, `read`, `printf -v` or a `for` loop
  variable. `LD_*` keys and array-subscript names are refused too.
  `GIT_PAGER`, `GIT_EDITOR`, `PAGER`, `EDITOR` and `VISUAL` accept only
  `cat`, `true` or `:`. Clearing the environment (`env -i`, `env -`,
  `exec -c`) or unsetting the git safety pins is refused, as are `let`,
  `set -a`/`set -o allexport` and `mapfile -C`.
- **`time`, `source`, `npx` and `cargo watch` no longer hide the program they run (#1784).**
  `/usr/bin/time CMD` now checks `CMD`. `source` and `.` take only a literal
  file. `npx`, `pnpx` and `npm exec` accept a fixed set of options and refuse
  `-c`/`--call`/`--shell-mode`, which run a shell command string. `cargo watch`
  is refused and `cargo-watch` leaves the Rust allowlist.
  `npm` options before the subcommand must be known ones, so `npm -w x exec -c …`
  is checked as `npm exec`, and `cargo --config` accepts only a `.toml` file path.
  Every npm option before `--` must be on a list of common options, so
  `--script-shell`, `--node-options` and `-c` after the subcommand or package
  are refused; `-p`/`--package` is refused. `source` and shell script operands
  under `/dev` or `/proc` are refused after path normalisation.
  The program `npx`, `pnpx`, `npm exec` and `npm x` run is now checked
  against the allowlist like any command, and `-y`/`--yes` (install without
  asking) is refused for them.
- **`pnpm exec`/`dlx`, `yarn exec`/`dlx`, `bunx`, `bun x`, `uvx`, `uv tool run` and `pipx run` no longer hide the program they run (#1807).**
  The program they run is checked against the allowlist like any command, and
  a dynamic program or subcommand is refused. Options before the program are
  refused for them (and now for `pnpx` too), as is a global option before the
  runner subcommand (e.g. `pnpm --filter x exec`).
- **Command substitution inside `${…}` and heredoc bodies is refused (#1797).**
  The Bash command parser does not parse the inside of `${…}` or a heredoc
  body, so `echo ${X:-$(cmd)}` and a heredoc containing `$(cmd)` checked only
  the outer command. A `$(` or backtick in either now blocks the command;
  plain `${X:-default}` and `$VAR` in heredocs still work. Also refused: `${…}` forms that evaluate
  text as code: the `@P`, `@E` and `@A` operators, `${!x}` indirection, and an
  offset, length or array subscript that is not a plain integer.
- **Quoted heredocs and the `time` keyword no longer block a command (#1809).**
  `cat <<'EOF'`, `<<"EOF"`, `<<\EOF` and `<<-'EOF'` now parse, so the usual
  `git commit -m "$(cat <<'EOF' … EOF)"` form works. bash never expands a
  quoted heredoc body, so it is treated as text. `time CMD` checks `CMD`
  the same way `/usr/bin/time` does. Unquoted heredoc bodies keep the
  #1797 check, and any other command the parser cannot read is still refused.
- **Commands inside redirect targets are now checked (#1783).**
  The Bash command parser skipped redirect targets, so `ls > $(nc …)`,
  `cat < <(nc …)` and `cat <<< $(nc …)` checked only the outer command. It
  now walks every node of the parsed command, so no part of it can hide a
  command.
- **A variable as the Bash command word no longer bypasses the allowlist (#1753).**
  The command parser skipped a command whose first word was `$X`, `"$X"`,
  `${X}`, `$(...)` or a backtick, so `echo hi; $X status` was allowed with
  only `echo` checked. Any non-literal command word now fails closed and the
  command is blocked, including a bare `` `cmd` `` or `$(cmd)` used as the
  command.
- **Project settings moved out of the agent-reachable project clone (#1795).**
  Per-project settings now live in the web-server database (`project_settings`
  table, sealed with the same KMS key material as the other stores) instead of
  `<project>/.aifactory/.env`, which agents can write. On the first read an
  untracked `.aifactory/.env` is imported once (allowed keys only) and renamed
  to `.env.migrated-<date>`; after that the database wins and a reappearing
  file is ignored. The web-server passes MCP config to every launcher and the
  build Job as `AIFACTORY_PROJECT_MCP_CONFIG`, so an agent that writes the file
  can no longer change MCP commands (#1791), tokens or the auto-PR and
  auto-merge flags.
- **The QA Fixer can no longer delete the handback receipt that holds a merge (#1696).**
  A confirmed TFactory handback is now also recorded in the `handback_receipts`
  table, and auto-merge is withheld when a row exists, both in
  `run_pr_endgame` and at merge time. A failed read holds the merge. The
  existing `handback_received.json` check stays, so a receipt from before the
  upgrade still holds.
- **Agent runners fail closed when they cannot become non-dumpable (#1762).**
  `create_client`, `create_simple_client` and `get_provider` now exit when
  `prctl(PR_SET_DUMPABLE, 0)` fails, as the server already did, instead of
  only logging a warning. Non-Linux stays a no-op. The child env strip list
  is now matched case-insensitively. PR #1810.

### Changed

- PR bodies now state the review tier the merge gate decides on (#1698). For
  a verified trusted task the body says `Effective review tier: <tier> (signed
  floor <tier>)`, and when the agent-writable `reviewTier` is below the signed
  tier it adds a "Possible tampering" warning naming both. The merge decision
  is unchanged. The merger's PR body no longer echoes the raw on-disk tier; it
  shows a constant label marked "not checked against a signed contract".
- A held task contract now shows on the task (#1709). The hold reason
  (e.g. `contract held (digest mismatch); normal build`) is written to the
  task plan as `contractHold`, returned on the task row and shown as a neutral
  "Contract held" badge in the task header. It never changes the task's status
  or review reason, so a hold is not counted as a build failure. A held
  migration still stops the build with exit 1, as before.
- Gemini credentials and the TFactory handoff are now checked before a phase
  is spent (#1646). A new `probe_google` checks `GEMINI_API_KEY` with one
  generation-free request (key in a header, never the URL or logs), and
  `gemini*` models use it on the build path. `send_handoff` probes the
  providers in the contract's `phase_models` before posting (3 s timeout).
  `AIFACTORY_AUTH_PREFLIGHT=warn` (default) only logs, `enforce` refuses a
  definite rejection, `off` skips the probe. An inconclusive result never
  blocks.

### Fixed

- **Pushes now upload Git LFS objects at every push site, and the image ships git-lfs (#1721).**
  One shared routine uploads the LFS objects the pushed ref points to before
  the push, at the web-server and backend push sites. It runs only for an
  `https://github.com/` origin in a repo that uses LFS, so other repos push as
  before. An upload failure is logged and the push goes ahead. Nothing writes
  git config; new large files are not converted to LFS pointers.
- **Gates inside the build Job now use the operator's gate timeout and sandbox network (#1796).**
  The build Job now forwards `AIFACTORY_GATE_TIMEOUT_SECONDS` and
  `AIFACTORY_SANDBOX_NETWORK`. `AIFACTORY_DATA_ROOT` is not forwarded: the Job
  does not mount the data volume at that path.

## 3.10.1 - 2026-10-15

### Security

- **Only allowlisted keys from `.aifactory/.env` reach subprocess environments (#1745).**
  The review, task and spec-creation launchers now load the project `.env`
  through one shared loader that copies only the keys the factory writes or
  reads. Loader, shell and exec variables (`LD_*`, `NODE_OPTIONS`, `PYTHON*`,
  `PATH`, most `GIT_*` and others) and the operator-only `AIFACTORY_*` security
  knobs are always refused. Skipped keys are logged by name only. The
  git-config parts of #1745 remain open.
- **Simple-client helpers get only their own tool set (#1741).** Helpers run
  under `bypassPermissions`, so `allowed_tools` restricted nothing and the CLI
  offered its default tools. Each helper's list is now passed as the SDK base
  tool set. `insights` and `batch_analysis`, which read untrusted text, lose
  WebSearch and WebFetch.
- **A pod can tell a server `legacy` verdict from no server (#1711, #1710).**
  The server now sends `AIFACTORY_TRUSTED_CONTRACT=legacy`. A pod that gets
  `legacy` but finds a contract file holds the task, which closes the #1673
  residual gap. A kubejob test now checks that each verdict reaches the build pod.

### Fixed

- **Completion events use a repo-scoped correlation key, `<repo>#<n>` (#1775).**
  The repo is read from the spec's provenance or GitHub issue. Needs CFactory
  with CFactory#487, which accepts both key formats.
- **A kubejob build stays running when one status poll fails (#1693).** A
  per-row poll error keeps the row if it was live on the previous tick, so the
  log streamer, cockpit badge and `/recover` guard keep their answer.
- **The build Job sees the same nix-store settings as the control plane (#1736).**
  `AIFACTORY_PACKED_NIX_IN_IMAGE` and `AIFACTORY_NIX_STORE_PVC` are forwarded
  together, and the build Job no longer mounts the unseeded `/nix/store` PVC.
- **`apps/backend` writes timezone-aware UTC timestamps (#1740).** Stored naive
  values are read as host local time, so mixing old and new snapshots no longer
  raises `TypeError`.
- **The dev placeholder `GET /` is no longer in the OpenAPI spec (#1731).**
- **`bump-version.js` also updates `package-lock.json` (#1727, #1631).**

### CI

- TechDocs fails when turning on a feature flag would change the OpenAPI spec (#1729).
- CI runs the `scripts/` node tests (#1727).
- New tests pin agent-env blanks before the MCP env merge (#1758) and guard
  credential names on env passthrough lists (#1759).

## 3.10.0 - 2026-10-15

### Security

- **Tool-loop Bash and Grep commands no longer inherit host secrets in their environment (#1713).**
  The Ollama, Ollama Cloud, OpenAI-compatible and GitHub Models runtimes now
  spawn model-written commands with `child_env()`: every denied secret and
  every `*_KEY`/`*_TOKEN` name is dropped, and git hooks are off. Commands
  that need a token from the environment (`gh`, a private `npm install`) no
  longer get one. `OLLAMA_API_KEY` is denied to agents (the local runner and
  Jobs still get it), and the deny list now matches names in any case. Not
  yet closed: a same-user child can still read its parent's
  `/proc/<pid>/environ` and credential files under `$HOME` (#1762).
- **Server diffs no longer run a diff driver or textconv from the agent's repo config (#1718).**
  Every server-side `git diff`/`git diff-tree` now passes `--no-ext-diff --no-textconv`,
  so a `diff.<x>.textconv`, `diff.<x>.command` or `diff.external` planted in a
  worktree's `.git/config` cannot run a program when the server reviews, gates or
  summarises that worktree. The command validator also refuses
  `git config diff.<x>.textconv` and `git -c diff.<x>.textconv=…`. Binary and
  LFS-pointer files now show raw (or as "Binary files differ") in diff views and
  the merge security gate, and count as 0 lines in `--numstat`.
- **The TFactory test profile now comes from the trusted contract (#1750).**
  `start_task` hands TFactory the `tfactory` block from the verified signed
  record, not from `implementation_plan.json`, which the agent can edit. When
  the record cannot be verified (store unreachable, tampered contract, or a
  host that does not isolate the agent) the handoff is still sent with an
  empty profile, TFactory infers its own plan, and a warning is logged.
  Trusted-plan tasks on hosts other than kubejob with `DATABASE_URL` therefore
  lose their declared profile; legacy tasks are unchanged.
  `pfactory.load_tfactory_block` is removed.
- **The GitHub token no longer reaches the worktree's git children, the push helper's env, three Claude agent SDK sites, or ~/.config/gh (#1723).**
  The worktree base fetch and the push/force-push get the token per call
  through `GH_CONFIG_DIR` (no askpass and no `GIT_PASS` env). `gh auth
  setup-git` is no longer run during builds. The insights, follow-up review
  and AI-analyzer agents get `GITHUB_TOKEN` and `GH_TOKEN` blanked. Web login
  now stores its token in `~/.aifactory/gh`. An existing
  `~/.config/gh/hosts.yml` token is left in place with a startup warning, so
  re-log in and remove it.
  Accepted residual risk: the runner process still holds the token by design,
  and the same-uid `/proc/<pid>/environ` exposure is out of scope.
- **Verified tasks auto-merge only on a TFactory verdict and green CI that AIFactory fetched itself (#1695).**
  At merge time the PR endgame reads the TFactory verdict from TFactory's API
  and the host-CI result from GitHub checks for the exact head commit, and
  merges only that commit. `task_metadata.json` can still hold a merge but no
  longer clear one. Operator-visible: a host without `TFACTORY_BASE_URL`, or a
  repo without CI, never auto-merges a verified task; it times out to a human
  after 20 minutes. A head pushed by the endgame's own fix or conflict cycle
  also goes to a human. Legacy and from-issue tasks are unchanged (#1697).
- **An agent-written `.git/config` can no longer choose the server's ssh command, pager or editor (#1717).**
  `child_env()` also pins `core.sshCommand=ssh`, `core.pager=cat` and
  `core.editor=true` (`GIT_CONFIG_COUNT` is now `n+6`). Operators can still
  override them with `GIT_SSH_COMMAND`, `GIT_PAGER` or `GIT_EDITOR` in the
  server environment.
  A repo `pager.<cmd>` setting still wins over `core.pager`; it only runs on a
  tty, which no server spawn has (tracked in the follow-up).
- **The git, rm, chmod and db validators now read the command inside a wrapper (#1720).**
  The bashlex walk is the only unwrapper for both the allowlist and the
  validators. It now also unwraps `command`, `exec` and `timeout` and grouped
  `-c` flags (`bash -lc`), and refuses `env -S`/`--split-string`. A validated
  command run by `xargs` or `find -exec` is refused, because its arguments
  cannot be checked: use `find -delete` instead of `-exec rm`. Wrapper options
  are parsed the way GNU env, xargs and bash read them, so an option value or
  a dash-named command can no longer hide the real command. Without bashlex
  (a required dependency), every Bash command is refused.
- **The remaining task-contract readers act only on a trusted contract (#1708).**
  The house-standards, constitution and deployment prompt blocks now read the
  contract through `contract_trust.trusted_contract` and are withheld when the
  server holds it or the plan is unverified. The TFactory handoff `contract`
  argument is now required, and `AIFACTORY_TRUSTED_CONTRACT` is blanked in the
  agent env.
- **Agent file writes into `.git` are now refused (#1719).** Write, Edit,
  MultiEdit and NotebookEdit on any path with a `.git` component are blocked,
  for SDK agents and the Ollama/OpenAI-compatible ToolExecutor. Utility
  (simple) Claude clients no longer get write tools or Bash. Not covered: Bash
  writes (follow-up after #1720), external-CLI providers and MCP tools.

- **An agent-written git config can no longer run commands in the server (#1689).**
  Every `child_env()` process now pins `core.fsmonitor=false` next to the
  `core.hooksPath` pin (`GIT_CONFIG_COUNT` is now `n+2`). The bash guard refuses
  `git config` on command-running keys and the `-e`/section edit modes, and the
  key list now also covers `.program`, `credential.*`, `core.askpass`,
  `core.gitproxy`, `diff.external`, `*.driver`, `*.uploadpack`/`*.receivepack`,
  `include.path` and `includeif.*`. The guard validates every `&&`/`||`/`;`
  segment, not only the first, for all validators. `WorktreeManager` git calls
  use the scrubbed, pinned env, so project hooks no longer run there. Not
  covered: direct writes to `.git/config`, `bash -c` wrappers, and
  textconv/filter drivers.
- **The GitHub token no longer sits in web-server child environments (#1688).**
  Every `gh` and `git` the web server starts gets the token per call through
  a fresh 0700 `GH_CONFIG_DIR` holding a 0600 `hosts.yml`, removed when the
  call ends (stale dirs are swept at startup); git authenticates through
  `gh auth git-credential`. `gh auth setup-git` is removed from the server,
  and the workspace clone's askpass reads its credential from a 0600 file
  instead of `GIT_PASS`. The file is still readable by the same uid while a
  call runs. Not yet covered: the agent runner, `core/worktree.py`, the
  build push and `gh auth login`'s stored token (#1723); the `/proc` window
  (#1724).
- **Non-Claude agent CLIs no longer inherit the runner's credentials (#1692).**
  Codex, Antigravity/Gemini, Copilot and OpenCode (text-only and agentic)
  start with the scrubbed child environment plus only their own key: Codex
  `OPENAI_API_KEY`/`CODEX_API_KEY`, Gemini its Gemini/Google keys and
  `GOOGLE_APPLICATION_CREDENTIALS`, Copilot `COPILOT_GITHUB_TOKEN` (a Copilot
  login through `GH_TOKEN`/`GITHUB_TOKEN` must switch to it or the on-disk
  login), and OpenCode only the key for its configured model's provider when
  that provider is a known LLM provider, never `ANTHROPIC_API_KEY`. Git hooks are off in these children. On-disk logins
  under `HOME` and `SSH_AUTH_SOCK` are still reachable (#1732); the
  OpenAI-compatible/Ollama tool loop is tracked in #1713.
- **A verified trusted task's review tier now comes from its signed contract (#1672).**
  `task_metadata.json` and the path floor can only raise the tier, never lower
  it, so an agent that rewrites `reviewTier` to `low` no longer turns a hold into
  an auto-merge. A verified contract without a signed `execution.review_tier`
  holds, and a mismatch logs a warning. Not yet covered: forged gate signals
  (VAL, parity, verdict, host CI), the handback receipt, and legacy and
  from-issue tasks (follow-ups: #1695, #1696, #1697, #1698).
- **Deploy scaffolding and migration mode act only on a contract the server
  verified (#1673).** The agent can write `context/task_contract.json`, so the
  build process no longer trusts it. The web server passes its verdict to
  `run.py` in `AIFACTORY_TRUSTED_CONTRACT` (a digest of the verified contract,
  or `hold`; unset means legacy). It is set by the server per spawn and
  stripped from the environments the web server passes on (the agent's own
  environment still carries it; #1708). A held contract withholds the deploy
  scaffold and stops a migration build with a non-zero exit; any other held
  contract builds normally without it. Migration builds stop on in-pod and
  sandbox hosts until `host_isolated()` is revisited after #1680; held
  deploy scaffolds are withheld.
- **Processes the web server starts no longer inherit its secrets (#1680).**
  Every `git`, `gh`, runner and CLI child gets the server's environment minus
  the agent scrub set (`DATABASE_URL`, `JWT_SECRET`, API tokens, trusted-plan
  keys, cloud credentials); a child that needs one credential gets it by name.
  Every git the server runs sets `core.hooksPath=/dev/null`, so hooks in an
  agent-written worktree no longer run, including on server-made merge and
  conflict commits. Agent runners make themselves non-dumpable before starting
  an agent. A test fails on any spawn site that passes the full environment.
  Children other than the agent runner also drop every `*_KEY` and `*_TOKEN`
  name, and `KMS_*` keys are now scrubbed from agents too. LFS objects are now
  uploaded explicitly on the 4 server PR pushes where git-lfs is installed; a
  failed upload fails the push. The build-Job push, the TFactory push and
  git-lfs in the image are pending (#1721). Follow-ups: #1688 (token per call),
  #1689 (other `.git/config` command paths), #1692 (non-Claude agent env).
- **Agent sessions no longer inherit six more host keys (#1674).**
  `APP_CFACTORY_READ_KEY`, `CONTEXT7_KEY`, `RAPIDAPI_KEY`, `LANGCHAIN_API_KEY`,
  `OPENAI_COMPATIBLE_API_KEY` and `S3_ACCESS_KEY` matched neither deny list and
  reached agent Bash tools and MCP servers. The Context7 MCP now runs without a
  key. The runner keeps `OPENAI_COMPATIBLE_API_KEY` (via `RUNNER_KEEP`) but no
  longer gets `S3_ACCESS_KEY`. kubejob still forwards both
  `OPENAI_COMPATIBLE_API_KEY` and `S3_ACCESS_KEY` to the Job, where `run.py`
  blanks them for the agent. An operator MCP server that needs `RAPIDAPI_KEY`,
  `LANGCHAIN_API_KEY` or `CONTEXT7_KEY` must declare it in its catalog `env`.
- **AIFactory can open and merge its PRs as a GitHub App (#1671).** Set
  `AIFACTORY_GITHUB_APP_ID`, `_INSTALLATION_ID` and `_PRIVATE_KEY` (Helm
  `githubApp.*`). The server mints an installation token at boot, refreshes it
  every 30 minutes and pops the key from its environment. The PR author is then
  a bot, so a maintainer's approval of the head commit can clear the
  `human-approval` gate. With the App on, the server refuses to start if a PAT is
  in its environment or `gh` `hosts.yml`, and the chart refuses the MCP GitHub
  PAT. Unconfigured installs are unchanged, and log a warning when a task waits
  on a human approval. See `docs/docs/concepts/github-app.md`.

### Changed

- Trailing gates now record CI linters that no gate ran (e.g. `ktlint: skipped`)
  instead of omitting them; reporting only, never blocks (#1627).

### Fixed

- **The stale sweep is no longer skewed by the host's UTC offset (#1624).**
  Web-server timestamps are now aware UTC (`datetime.now(UTC)`), matching the
  aware `updated_at` written since #1619, so live work is not reaped on hosts
  east of UTC. The `DTZ005`/`DTZ006` lint gate is on for the web-server; the
  backend and `scripts/provider_benchmark.py` are carved out until #1740.

- **OpenAPI generator pins opt-in feature flags off (#1632).** `apps/web-server/openapi.yaml`
  no longer depends on `.env` or exported flags; output is written as UTF-8.

- **A build that stops, fails, is reaped or pauses for review now reports what it
  spent (#1633).** The cockpit showed $0.00 for builds that stopped at
  `human_review` or failed on Kubernetes, because usage was pushed only on
  success. Every `run.py` exit now pushes usage; the server keeps the higher
  token count when it fetches it; failed, stopped and reaped kubejob builds
  send a `failed` usage snapshot; a kubejob build that pauses for review
  reports `human_review` usage instead of a completion. Usage values are
  validated (no NaN, negatives, bools or values over the caps; numbers stored
  as strings are rejected), and per-worker OTel metrics are emitted once, at
  terminal completion.
- **A Kubernetes-Job build started by another web-server replica is now
  seen as running (#1669).** Task status, the running badge, Stop and
  Recover read the shared job-state store. A store read failure reads as
  running, so Recover refuses rather than double-starting the build.
  Start and plan approval are still pod-local; #1704 tracks them.
- bump-version.js now updates apps/web-server/openapi.yaml info.version in the same commit, and fails before writing if the spec or its info.version is missing (#1631).
- The packed gate path now honours `AIFACTORY_PACKED_NIX_IN_IMAGE` like
  the build path. Runtime behaviour does not change, because the build Job
  inherits neither variable (#1620, follow-ups #1736, #1737).

- Kubernetes builds: if recording a dispatched Job fails, the Job is deleted
  instead of running untracked (#1677).
- The kubejob log streamer reads only the active-build set (#1670).
- A task whose subprocess monitor raises is now recorded as terminal `failed`
  instead of left running (#1771).
- `fix-stuck-tasks.py` no longer rewrites a `failed` or unknown plan status to
  `in_progress`; an unknown status is reported and left unchanged (Factory#3589).

## 3.9.0 - 2026-10-09

### Security

- **A `human-approval` system gate now clears only on a GitHub review (#1663).**
  The review must approve the head commit, come from someone other than the PR
  author, and not be a bot, with no other reviewer's change request standing.
  The merge is bound to that commit. A contract or `task_metadata.json` can no longer
  mark its own gates satisfied. Until AIFactory has its own bot identity, every
  such task merges by hand.
- **The merge gate acts only on the contract PFactory signed (#1667).** The
  signed contract is now stored in the web server's database
  (`trusted_contracts`) at `/from-plan`, and the merge gate verifies it and the
  build's isolation instead of reading `context/task_contract.json`, which the
  coding agent can edit. A trusted task is auto-merged only if its build ran as a
  Job (`kubejob`, with `DATABASE_URL` set), its signature still
  verifies (a retired or removed key holds it), and the spec copy of the
  contract is unchanged. On a host that does not isolate builds, no record
  counts as verified for the merge, the path floor or the TFactory handoff
  (#1686). Trusted tasks no longer honour
  `satisfiedSystemGates` in `task_metadata.json`; a human merge clears a
  `system_gates` hold. A held task is handed to TFactory without a contract, so
  TFactory infers.

  **Upgrade notes.** Unless the host runs `AIFACTORY_BUILD_BACKEND=kubejob` with
  `DATABASE_URL` set, auto-merge is now held for **all** tasks. A PID-namespaced
  sandbox does not count yet: `run.py` inside it still carries the server's
  environment (#1680).
  Trusted tasks in flight at rollout have no stored record and hold once: merge
  them by hand or re-run `/from-plan`. The release runs an Alembic migration
  that adds `trusted_contracts`.

## 3.8.3 - 2026-10-09

### Security

- **Agents in the web-server pod can no longer read the server's secrets
  through `/proc`.** The server ran dumpable, so any process with its uid,
  including the in-pod agents with read tools, could read
  `/proc/1/environ`: `DATABASE_URL`, `JWT_SECRET`, `API_TOKEN` and the
  trusted-plan keys. The server now sets itself non-dumpable at startup and in
  the app lifespan, and refuses to start if that fails (#1679). Child
  processes still inherit the full environment; that is #1680.

### Fixed

- **A kubejob build is marked active from the moment it is dispatched.** A
  build dispatched between reconcile ticks could be reported as not running,
  and a racing tick could drop it (#1662).

## 3.8.2 - 2026-10-08

### Security

- **Agents no longer inherit the trusted-plan signing keys or the poller
  token.** The agent environment scrub missed `AIFACTORY_TRUSTED_PLAN_KEY_*`
  and `AIFACTORY_TOKEN`, both set in production. An agent running in the
  web-server process could read the plan HMAC key and re-sign a task contract
  it had edited, or call the API with the poller token. Kubejob builds pass an
  explicit environment and were not exposed (#1668, part of #1667).
- **Simple-client agents get the same scrub.** `create_simple_client` never
  applied it, so batch analysis, conflict resolution, commit-message and other
  simple-client agents inherited every host secret, including `API_TOKEN`,
  `JWT_SECRET` and `DATABASE_URL` (#1676).

### Fixed

- The model picker labels `opus` and `sonnet` with the models they resolve to
  (Claude Opus 5.5, Claude Sonnet 5) instead of Opus 4.8 and Sonnet 4.6 (#1666).

## 3.8.1 - 2026-10-08

### Fixed

- **The deployment overlay now holds the live merge.** With auto-merge on, a
  task whose contract declares a production target or a high risk class is held
  for a human on the live merge path, whether or not the path-floor flag is set;
  before, the live path applied the overlay only with
  `AIFACTORY_PATH_RISK_FLOOR_ENFORCE` on. An unreadable task
  contract (bad JSON, a non-object, deep nesting, non-UTF-8) also holds the
  merge instead of auto-merging or aborting the PR. The published autonomy
  matrix now shows hold-blocking in all four B5 rows (#1658, #1664).

## 3.8.0 - 2026-10-08

### Changed

- **Opus 5.5 is the flagship.** The `opus` shorthand now resolves to
  `claude-opus-5-5` everywhere it is read: the phase resolver, the approved-model
  registry, the budget catalog and the enforcement pricing table. `opus-4.8` was
  added as a pin so the previous flagship stays selectable, alongside the
  existing `opus-4.7` / `opus-4.5` pins. Adaptive thinking and the
  interleaved-thinking beta now key off a named set of Opus ids rather than a
  pair of `in (...)` tests, so the next bump is one line instead of three.

  Two things the bump surfaced and fixed: `budget_enforcement` pinned `sonnet`
  to `claude-sonnet-4-6` while the phase resolver meant `claude-sonnet-5`, so a
  `sonnet` run was budgeted against the wrong catalog row — which matters now
  that Sonnet is the default coding model; and the registry-override test keyed
  on a hard-coded flagship id, so a model bump failed it with a different
  refusal than the one it was written to check.

  **Pricing for opus-5.5 is provisional**: it mirrors Opus 4.8 in both the
  catalog and the enforcement table, and is marked as an assumption in each.
  Any `$` figure reported for this model is not a quote until the published
  rates are confirmed.

- **Opus plans, Sonnet codes.** `DEFAULT_PHASE_MODELS` sent every PARR stage to
  Opus 4.8. The stages differ in what they are hard at: `spec`, `planning` and
  `qa` are single long-context judgements where a better call changes the whole
  run, while `coding` executes decisions already made across many small,
  well-specified subtasks — and it is where the wall-clock and the tokens go
  (the 21-subtask demo build spent 145 minutes almost entirely in coding). The
  default now spends the flagship where judgement compounds and Sonnet 5 where
  volume dominates. Per-task `phaseModels` still overrides either, so a task
  that needs Opus to code can say so (RFC-0014 precedence, #1397).

### Added

- **A generated autonomy matrix** (Factory#1962). `scripts/gen_autonomy_matrix.py`
  calls `merge_policy` over probe inputs and renders what it returns — tiers →
  disposition, the RFC-0013 overlay, VAL-floor semantics, the path floor, gate
  determinism and a control-objective mapping — to
  `docs/docs/compliance/autonomy-matrix.md` and a JSON twin for Fides. The
  required `autonomy matrix matches the policy` check fails any PR that changes
  the policy without regenerating. It also states one live gap plainly: the
  deployment overlay is advisory on the live path (#1658).

### Fixed

- **Opus 5.5 is callable from the image** (#1661). The API refuses
  `claude-opus-5-5` from Claude Code older than 2.1.280, and the image ran
  2.1.235 (bundled with claude-agent-sdk 0.2.140) and 2.1.238 (on PATH). The
  SDK is now floored at 0.2.164, which bundles 2.1.292, and the PATH CLI is
  pinned to 2.1.293. Without this, every Opus phase would return 400.
- The web Auto profile now sends `coding: 'sonnet'`. It used to send `'opus'`,
  which overrode the backend default, so web tasks never got the Sonnet
  coding default (#1661).
- A build row carrying a live Job reference is no longer treated as terminal (#1635).
- The cockpit reports a running build truthfully (#1629).
- 11 of 12 npm lockfile CVEs closed, including a shipped DOM XSS (#1643);
  PyJWT and brace-expansion bumped off their CVEs (#1637).
- CI: uv's HTTP timeout raised off its 30 s default (#1642); chainguard/python
  base image bumps.

## 3.7.0 - 2026-09-29

### Added

- **The operator runtime allowlist is enforced.** RFC-0014's allowlist governed
  nothing: `get_runtime_provider()` consulted it and had no production caller,
  while the live path — `infer_provider_from_model` → `get_provider`, from eight
  call sites — never did, so a `codex:`/`copilot:` model string selected a
  provider with nothing in the way. It is now enforced at the one point both
  factory entry points converge on. `claude` is always enabled, so a deployment
  that names no runtimes is unaffected. Set `AIFACTORY_RUNTIMES` to opt in.
  (#1607)

  The gate's vocabulary is now **derived** from the provider registries rather
  than restated: the two lists had already drifted, and `copilot`,
  `github-models`, `openai-compatible` and `opencode` were resolvable by
  `get_provider` and absent from the gate — so enforcing without this would have
  made them permanently unreachable. Allowlist tokens also normalise through the
  factory's alias table, so `gemini` enables `antigravity`.

- **GitHub Copilot is selectable as a coder runtime.** Its provider, credential
  and CLI were already present; only the registry entry was missing. (#790)

- **Build Jobs declare the disk they need.** The Job asked for cpu and memory and
  said nothing about ephemeral storage, so the scheduler could not refuse a build
  that would fill the node — the first sign would have been the kubelet evicting
  arbitrary pods. A 4Gi limit (not a request: a node can advertise far more
  allocatable ephemeral storage than it really has) now bounds it, with 2Gi on
  the gate pod. Landed in the Factory hub canonical first (Factory#3207).
  (#1425)

### Fixed

- **A crashed dispatch no longer leaks a concurrency slot.** Dispatch created the
  Kubernetes Job and only then wrote `worker_ref`; a crash between the two left a
  `job_states` row `running` that no reaper could touch, holding a slot against
  the global cap forever, silently, recoverable only by editing Postgres. The
  root cause was `admit()` stamping `worker_ref={"kind": "subprocess"}` before any
  backend had been chosen, which made the leaked row indistinguishable from a live
  subprocess build. Admission now stamps `pending`, and the reaper rebuilds the
  deterministic Job name and asks the API rather than assuming the Job is absent.
  (#1606)

- **Builds no longer re-download the CLIs the image already pins.** An
  `install-clis` initContainer npm-installed claude-code, codex and gemini-cli
  into a `/clis` emptyDir and prepended it to `PATH`, shadowing the pinned copies
  the Dockerfile bakes — 790 MB per pod, unpinned, on the critical path of every
  build, so two builds an hour apart could run different CLI versions. The
  control plane dropped the same initContainer under #791; the build path has
  caught up. `codex` and `gemini` now carry build-time `--version` assertions, so
  a missing CLI fails the image once in CI rather than every build that needs it.
  (#1621)

- **CI: four required checks failed on every PR.** MinIO gated its images at
  every registry, and the S3 step's `docker run` exit took lint and unit tests
  down with it despite the step's own claim that the tests would skip. Replaced
  with SeaweedFS, pinned by digest, and the step can no longer fail the job — the
  tests skip visibly instead, while `main` stays strict. Separately, seven copies
  of a test helper produced a bare `postgresql://` URL and left the driver to
  SQLAlchemy, whose default moved from psycopg2 to psycopg v3; the suite now names
  the driver in one place. (#1612)

### Changed

- A signed Task Contract's `execution.runtime` reaches the executor instead of
  being silently dropped in translation. (#1607)

## 3.6.85 - 2026-09-23

### Fixed

- **Approve works for kubejob builds whose branch the control plane never
  fetched.** A kubejob build pushes the task branch from its own pod, so the
  control-plane checkout may not have the ref, and `create-pr` and `merge`
  refused with "Could not determine task branch" before reaching the 3.6.84
  existing-PR and PR-merge paths. Both now resolve with
  `resolve_task_branch_fetching`, which fetches origin and retries once on a
  miss. `resolve_work_ref` shares it. (CFactory#457, #1598)

- **CI: SBOMs are uploaded where they are generated.** After the SBOM job
  split, the `release` job still uploaded SBOM files that only `sbom-attest`
  creates, which would fail every release and skip attestation. The TechDocs
  Dependabot write-back also committed the base-branch generator by restoring
  it from the index. Both fixed. (#1600)

### Changed

- CI: the SBOM attestations retry and are re-runnable (#1583, #1595), and the
  TechDocs dependencies page is regenerated on a Dependabot PR. (#1588, #1594)

## 3.6.84 - 2026-09-23

### Fixed

- **Approve works on a task whose PR already exists, and after its worktree
  was cleaned up.** `create-pr` now returns an open or merged PR for the task
  branch (`existing: true`) instead of failing with "already exists", which
  stopped CFactory's Approve before its merge step. `merge` merges the PR
  without needing the worktree; only the no-PR local merge still requires one.
  GitHub projects only. (CFactory#457, #1596)
- Gates: evidence is read from the tree it describes (#1550, #1563), and the
  gate marker comes home on the co-mount Job path (#1550, #1579). A Python test
  script is refused in a JavaScript project (#1443, #1562). Gates no longer
  download their toolchains (#1541, #1581).
- Security: an unscanned merge is no longer reported as a clean one. (#1454, #1561)
- Audit: task actions on the REST API now write an audit row. (#1466, #1564)
- Tasks report their recorded creation time, not the spec dir's ctime. (#1569, #1584)
- Docker: the build fails if apk ever installs nodejs. (Factory#1710, #1575)
- CI: runsc's helper binaries are copied into the Kind node (#1585, #1589), and
  the backend spec package's isort group is pinned. (#1565)

### Added

- Usage records cache creation and cache reads separately. (#1398, #1580)

### Changed

- Deploy ships on a version bump, not on every merge (#1559, #1591), and one
  deploy writes one gitops commit. (#1465, #1587)
- Digest auto-merge applies only to PRs into `dev`, and is disarmed when a
  Dependabot PR is retargeted off `dev`. (Factory#1710, #1574, #1576)
- `kotlin.yaml` re-vendored from hub `19f5c409` (Factory#1712, #1577); hub pins
  refreshed to `5477f12a`. (#1592, #1593)
- Dependencies: chainguard/python base `c9be3f0` (#1582, #1590), GitHub Actions
  group (#1578), js-yaml 4.3.2 (#1535), postcss-selector-parser 6.1.4 in `docs/`. (#1586)

## 3.6.83 - 2026-09-18

### Fixed

- **The runtime image's Node can no longer outrun its glibc.** Node came from
  apk, rebuilt on the rolling Wolfi index against the newest glibc, while the
  chainguard base pins glibc exactly in `/etc/apk/world` and apk deps are
  unversioned sonames. apk Node needed exactly the image's `GLIBC_2.44`, zero
  headroom; that broke every PR on 2026-09-03. Node now comes from the official
  `node:24` image (this repo's `.nvmrc`), which needs `GLIBC_2.28`. A build-time
  guard fails on `.nvmrc` drift, and npm is pinned to 11.19.1 because every
  `node:24` image to date bundles an npm with HIGH CVEs. (Factory#1710, #1571)

### Added

- **Green Dependabot base-image digest bumps merge themselves.** Digest bumps
  used to sit for weeks, which is the window in which the glibc break recurs.
  A workflow enables auto-merge only for Dependabot docker PRs that touch only
  Dockerfiles; required checks still decide. Verified live. (Factory#1710, #1572)
- **Docs: the merger**, its options and how to tell the sweep is alive
  (`guides/pr-endgame.md`). (Factory#2586, #1570)

### Changed

- Chainguard python base bumped to `075c08a`. (#1452)

## 3.6.82 - 2026-09-18

### Fixed

- **Finished work now reaches a pull request.** The merger (#1552) existed but
  nothing ran it, and it measured only the branch on origin. On the co-mount
  path the build commits locally and never pushes, so five live tasks holding
  2-10 real commits were reported as `no_content` and skipped for a week. The
  merger now measures whichever of the local and origin refs contains the
  other (diverged refs are skipped, never force-pushed), and it runs at the
  end of every completed build. (Factory#2586)

### Added

- **Task status follows the PR.** Once the merger knows a task's PR state, a
  task in `human_review` gets `awaiting_merge` (PR open), `done` (merged),
  `pr_closed` (closed without merging) or `no_work` (nothing to land). A status
  a human set is never overwritten. The board shows the new reasons as badges.
  (Factory#2586)
- **Backstop merger sweep.** `AIFACTORY_MERGER_SWEEP=true` runs the sweep
  in-process every `AIFACTORY_MERGER_SWEEP_INTERVAL_S` (default 900). It is
  report-only unless `AIFACTORY_MERGER_SWEEP_DRY_RUN=false`.
  `GET /api/maintenance/merger` returns `last_tick_at`, so a dead loop is
  visible. (Factory#2586)

## 3.6.81 - 2026-08-25

### Fixed

- **An enumerated API now reaches the coder as a hard requirement.** Two live
  failures on the same card, both after the spec was fixed to carry the API at
  all: one build read emptyBoard/move/winner/winningLine and shipped
  newGame/checkWinner/isBoardFull (1 of 4); the next wrote nothing at all,
  reporting that the work "was already completed -- description matches this
  spec almost verbatim". It was judging by DESCRIPTION while the existing module
  exported different names. The prompt now names the required exports, says why
  they bind (later cards import them), and tells the agent to VERIFY each one in
  the checkout before concluding the work is done. (#1434)

- **A reaped failed build now reaches the task.** The reaper's failure path
  wrote only the job-state row, which nothing downstream reads, so a failed
  build kept reporting its last phase: the cockpit showed a live agent for a
  build that had died 50 minutes earlier and the dispatching card never left
  "dispatched". `on_fail` mirrors the `on_done` hook added in #852 -- minus the
  completion event and TFactory handoff, since nothing was built. (#1433)

- **"The coder implemented nothing; check the credentials" was wrong advice.**
  When a build produces nothing and the spec enumerates an API the checkout does
  not provide, the failure now names the missing exports instead of pointing at
  the provider. Nothing was wrong with the credentials. (#1433)

## 3.6.80 - 2026-08-25

### Fixed

- **An enumerated API listed as bullets was invisible to the contract check.**
  Run against the real card body from #1421 -- the tic-tac-toe card whose API
  came back 0/4 then 1/4 -- `required_exports` returned nothing. That card lists
  its functions under "## What to build", and the first cut only looked under
  headings matching exports/api/interface, so the check was inert on the very
  card that prompted it. A list item whose first token is a backticked call now
  counts, at two or more per document. (#1429)

- **A build that died before writing its plan file stayed "in_progress"
  forever.** Task status lives in `implementation_plan.json`, so a terminal
  status had nowhere to land and was dropped -- the cockpit showed a live agent
  for a build that had failed 50 minutes earlier, and the dispatching card never
  left "dispatched". The earlier a build failed, the more certainly it was
  recorded as running. A terminal status now writes a minimal plan when none
  exists; an existing plan is never replaced. (#1430)

## 3.6.79 - 2026-08-25

### Fixed

- **An API the card enumerated was treated as a suggestion.** A card naming the
  exact functions to export got a working implementation with different names,
  twice on the same card: 0/4 at low tier, 1/4 at medium. The first run reported
  24 passing tests, all passing, none exercising the API the card specified --
  the coder writes the tests too, so a green suite against an invented API is
  indistinguishable from a green suite against the required one.

  The cost was not cosmetic: the card declared those functions so the next three
  cards could import them, and with the names changed each dependent card
  re-implemented the whole thing.

  QA sign-off now refuses when the spec enumerates an API the build does not
  define, at the same gate as the #1396 empty-build refusal and deferring to it
  when nothing was built at all. It fires only on a contract the author wrote --
  an exports block, an export declaration, or backticked names under an API
  heading -- so a card that never promised an API cannot be blocked for breaking
  one. (#1421)

## 3.6.78 - 2026-08-24

### Fixed

- **The coder image had no browser, so screencast evidence was impossible.**
  `@playwright/mcp` was installed but no browser binary existed, and nothing in
  the cluster could fetch one. Egress from the build Job reaches exactly two
  destinations -- the Wolfi apk mirror and the npm registry. Every binary CDN is
  blocked in a way that reads as slowness rather than failure: Playwright's own
  download opens, transfers ~9MB of a ~170MB Chromium, then stalls indefinitely,
  and `ffmpeg-static` fails identically against GitHub releases. A 50-minute
  probe sat at 9,068,719 bytes without moving.

  Both halves now arrive through the two channels that work: `chromium` from apk,
  and `@ffmpeg-installer/linux-x64`, which ships its binary inside the npm tarball
  rather than downloading on postinstall. The npm route is required for a second
  reason -- Wolfi's own ffmpeg carries no VP8 encoder, only the `vp8_v4l2m2m`
  hardware wrapper, so Playwright's webm pipeline died on `-deadline` (a libvpx
  private option) before writing a frame, and no `libvpx` package exists in the
  index.

  Playwright resolves both binaries from versioned cache directories *before*
  consulting `PLAYWRIGHT_*_EXECUTABLE_PATH`, so the env vars have no effect and
  symlinks are required. Revisions are derived from `playwright install
  --dry-run` rather than hardcoded, so a version bump re-links instead of
  silently falling back to a download that cannot complete. Two `test -L`
  assertions fail the build if either link is missing.

  Scoped to the `build-runtime` stage: the API server has no use for a browser
  and should not carry its CVE surface. Verified in-cluster on the pinned build
  image -- screenshot 8,640 bytes, webm 18,244 bytes, both from
  `chromium.launch()` with no code changes.

## 3.6.77 - 2026-08-24

### Fixed

- **The #1070 evidence gate condemned real builds.** A build with one commit,
  five files and 29 passing tests was recorded as failed, which also skipped its
  TFactory handoff and PR endgame. Both evidence sources failed the same way on
  the kubejob path: git correctly cannot answer (the control-plane worktree stays
  on the base branch), and the commit ledger answered `0` because it is written
  once at build start and only appended per subtask — a build that commits once
  at the end records nothing. `build_commit_count` now asks **origin**, where the
  build pushed its branch, after local git and before the ledger. Fails to `None`
  rather than `0`, so an unreachable remote never condemns a build (#1414).

## 3.6.76 - 2026-08-24

### Fixed

- **The service layer joined `spec_id` onto filesystem paths with no barrier.**
  `safe_spec_component` existed and worked, but only the route handlers used it
  -- they sanitise by reassignment before joining. The services built the same
  paths themselves and guarded 2 of their 31 joins across 13 modules;
  `agent_kubejob` split a job id on ":" and joined the tail onto a path with
  nothing in between. `specpath.py`'s own docstring already claimed services
  "keep their own barrier for the paths they build directly", and they did not.
  The join now lives behind the barrier in one `spec_dir_for()` constructor,
  because a per-site guard leaves the next site unguarded. `Path` joins collapse
  traversal silently, so validation has to happen before the join (#1410).

## 3.6.75 - 2026-08-23

### Fixed

- **The cockpit's token and cost figures were $0.00 for every run, and nothing
  said why.** `.terminal_completion_emitted` was written BEFORE the RFC-0001
  emit, and the emit only runs when that marker is absent -- so the first
  failure wrote a permanent "already done" tombstone and every later terminal
  call skipped delivery entirely. Measured live: 6 of 7 specs carried the marker
  while CFactory had received 2 POSTs in 24 hours, one of them a hand-sent
  probe, and 12,492 log lines mentioned the webhook zero times because the
  failure logged at DEBUG. The marker now records a confirmed delivery, a
  failure leaves none so the next call retries (CFactory dedups by
  service/correlation_key/status), and webhook failures log at WARNING (#1407).
- **`metadata.phaseModels` selected nothing.** It was honoured only when an
  undocumented companion flag `isAutoProfile` was also set, so a request naming
  a backend ran the default model and reported the default honestly -- four
  benchmark cells asking for three different backends all ran
  `claude-opus-4-8`. A partial map also pinned every unnamed phase to the
  default, short-circuiting the CLI argument and the routing tier. The sibling
  resolvers for betas and thinking carried the same gate (#1397).
- **Concurrent tasks in one project all built the newest spec.** Ownership was
  decided by "whichever spec directory has the newest mtime", correct for one
  task at a time and wrong the moment two run together: three tasks adopted one
  spec, built it, and pushed to its branch while two specs were never built and
  all three reported success. The task's own recorded spec dir is now read
  instead (#1395).
- **QA signed off on builds that produced nothing.** A run with zero commits and
  a clean worktree was recorded as `approved` with
  `tests_passed: {"unit": "1/1"}`. Approval now requires evidence of work --
  a commit not yet on any origin branch, or an uncommitted change (#1396).
- **A workspace holding an escaping symlink was permanently unbuildable.** The
  packer archived links that the extract-side guard must reject, so the failure
  landed inside the build Job after the archive reached object storage. Fixed in
  the hub canonical and re-vendored (Factory#944).
- **`build_report` reported `parallel_wall_s: 0.0` for every serial build** -- a
  hardcoded literal, so the field never carried a measurement. It is now `None`
  when nothing timed the run, matching `serial_baseline_s` beside it (#1399).
- **`aifactory-task.yml` posted `project_id: ""`.** It read
  `AIFACTORY_PROJECT_ID` from `secrets.` for a value stored as a repository
  variable; `secrets.` on a variable resolves to empty rather than erroring. The
  workflow now fails closed when configuration is missing instead of producing a
  green check that created no task (#1389).

- **A credentialed git argv no longer reaches the log files.** `_inject_credential`
  embeds the PAT in the fetch URL, which becomes an argv element, and `_run_git`
  logged `" ".join(args)` at DEBUG unconditionally *and* interpolated the argv
  into every `GitOperationError` message. Driving the real logging pipeline put
  the token on **three** lines across two files -- the DEBUG line, plus both
  copies `error_reference` makes of the exception (its message and its
  `exc_info` render) -- and this fleet forwards application logs off-host. The
  400 response was never affected: `client_error` returns a reference id, and
  the JSON formatter keeps the `exc_info` render inside a string field; both are
  now pinned by tests rather than assumed. The argv is no longer logged or
  interpolated, and the logged subcommand is a module constant rather than a
  value derived from the argv. stderr is still logged, because the credential is
  no longer in the argv for it to echo. The credential remains in the child
  process argv (`ps`/`/proc`); removing it entirely is PFactory#602. (#1356)
- **Starting a task with auto-continue off no longer crashes it, after the agent
  has already spawned.** The review gate -- `spec_dir`, `should_pass_force`, and
  `_write_skill_context` -- sat one indent level too deep, inside
  `if auto_continue:`. `auto_continue` is a client-supplied API field, so `POST`
  with `"auto_continue": false` reached the `spec_dir` read at
  `agent_service.py:1153`, outside the block, and raised `UnboundLocalError` --
  *after* `create_subprocess_exec` had returned. The caller was told the task
  failed while an orphaned agent process kept running against it, and the task's
  selected skills were silently dropped. CodeQL flagged this defect in PFactory
  and TFactory but not here, so it was found by walking the AST for stores
  inside the block with loads outside rather than by trusting the alert list.
  (#1356)
- **Choosing a cloud KMS backend no longer produces a pod that writes
  credentials in plaintext.** `charts/aifactory/values.yaml` advertised five
  `kms.backend` values but only `fernet` was given anything usable at the pod:
  `aws_kms` and `gcp_kms` read a ConfigMap entry that defaulted to `""`, and
  `vault_transit` and `azure_kv` got nothing at all - no `VAULT_ADDR`,
  no `VAULT_TOKEN`, no `AZURE_KEYVAULT_URL`. Since #1276 routed the JSON
  credential stores through the same KMS, and `secret_field.seal()` degrades to
  writing plaintext rather than failing a profile save, `--set
  kms.backend=vault_transit` meant OAuth tokens went back on disk in the clear
  while the operator believed they were encrypted, with only a log line saying
  otherwise. Two fixes, because the chart alone cannot see an empty Secret or an
  unreachable KMS: `helm template` now fails when a selected backend has no key
  configured (the same trap `otel.enabled` uses), and the app refuses to start
  when a *selected* backend cannot be constructed. The unconfigured default is
  untouched - no backend chosen still degrades with its one-time warning, which
  is honest, because nothing was ever provisioned. A KMS that breaks *after*
  boot fails the individual write instead of crash-looping the pod. (#1290)

### Changed

- **The secret scanner stops printing the secrets it finds.** `mask_secret`
  returned a match verbatim when it was eight characters or shorter, and
  otherwise handed over its first eight to twelve characters - and every caller
  writes that result somewhere durable: the pre-commit terminal output, the DLP
  filter's WARNING (which ships to whatever log sink the deployment has), the
  pre-commit block message, and `security_scan_results.json` on disk via
  `security_scanner`'s own second copy of the same idea. The tool built to keep
  credentials out of those places was putting a usable prefix of every
  credential it found into them, and the tests pinned that behaviour in place
  (`assert masked == "sk-12345***"`). It is now one helper,
  `redacted_fingerprint`, returning the match's length and twelve hex of
  SHA-256: enough to tell a token from a PEM block and to recognise the same
  credential across files and runs, and nothing that can be turned back into
  the credential. Callers already report the rule name and `file:line`, which is
  what triage actually navigates by.

- **The reaper writes, instead of reporting that it did.** The orphan sweep
  detected dead-worker tasks correctly, logged what it was clearing, and did not
  write - the log line sat next to the update rather than after it, so every run
  reported a clean sweep and the rows survived. It had been running for days,
  saying the right thing and changing nothing. Paired with detecting orphaned
  tasks whose worker died, and sweeping them on a schedule rather than only when
  someone looked (#1001).
- **Approve merges the pull request, not a local branch.** On an ordinary task
  both produced the same outcome, so it survived review and use. Where the pull
  request had moved - a rebase, a review commit, a force push - Approve merged
  something that was no longer what the reviewer had read.
- **Auto-merge is gated on `reviewTier` (#1158),** so a change requiring a higher
  review level cannot merge past it.
- **A signed plan is gated on baseline freshness, not just signature.** The
  signature proves the plan came from the planner unaltered; it says nothing
  about whether the plan is still applicable. A plan signed against a baseline
  that has moved is authentic and stale, and building it faithfully implements a
  superseded requirement.
- **Agent memory pools at PROJECT level so it compounds (RFC-0021 Phase 0).**
  Per-task memory meant every task relearned the same things. Deliberately modest
  for now: the failure mode of pooling - one task's wrong conclusion contaminating
  every later task - is worse than no memory, so promotion gates come next.
- **Output-side DLP scans agent-authored git output (#323),** and
  **authentication failures, authorisation denials and gate rejections are
  chained into the tamper-evident audit log (#313).** The input side already had
  guards; the side where an agent writes a file containing something it should
  not, and the events an investigation actually needs, were the gaps.
- **`ollama-cloud` is a routing decision, not a label (#1213).** It was being
  routed at localhost regardless of the configured endpoint.
- **`target-version` is declared in the root ruff.toml, and `scripts/` is gated
  (#1211).**
- **Seven modules Python could never load were deleted,** and per-worker duration
  is measured rather than defaulted to 0.


- **Outbound PII scrubbing is ON by default and fails closed (#320).** The pre-send scrub added in v1.2 was opt-in via `LITELLM_AUDIT_SCRUB_OUTBOUND=true`, so out of the box the redactor only cleaned the stored audit row and the prompt reached the LLM provider with the PII still in it. That variable is now a kill-switch instead: unset means ON, and only `false`/`0`/`no`/`off` restores audit-row-only redaction. Only the built-in high-precision set is scrubbed outbound — hyphenated SSN, email, US phone, Luhn-validated credit cards — and operator `extraRedactionPatterns` stay audit-scoped, because this is a code factory and a broad pattern applied to a prompt full of identifiers would corrupt the code it is asked to write. Both fail-open paths are closed: a redactor that cannot be imported or constructed, and (the likelier one) a redactor that builds fine but whose redaction pass raises. The second was a real leak — with the built-in patterns forced to fail, the provider completed the HTTP call and the payload carried the SSN and email verbatim, because `PiiRedactor.redact()` logs a WARNING and returns the input unchanged. That contract is right for the audit row and wrong on the wire, so `redact_outbound()` now runs it strict and the provider refuses to send rather than sending unredacted. **Operator note:** a genuinely broken redactor now errors LLM calls instead of leaking; the kill-switch is the escape hatch. Scope is the text-only `openai-compatible` provider; the agentic and other adapters are tracked in #1128.

### Fixed

- **Test evidence is scoped to the subtask being completed, so a verification subtask can no longer ride an earlier one's test run (#1187).** The #851 honesty gate asks "did a real test command run", and read `read_test_evidence(spec_dir)` — a summary of every run recorded for the whole *build*. So the second and every later verification subtask inherited the first one's green `pytest -q` and passed having executed nothing. Reproduced on `origin/dev`: with an earlier subtask's `pytest -q` on record, a subtask whose only declared deliverable was `docs/plans/030-testing-strategy.md` completed green, refusal `None`. The gate now asks "did a test command run *while this subtask was being worked*". The window boundary is written by the harness, in the same append-only ledger, by the one funnel that accepts a completion: `record_subtask_completed` appends a marker when a subtask is allowed to complete, and everything after the last marker naming a *different* subtask is this subtask's own work. Not the plan's `started_at` — nothing writes it (`Subtask.start()` has no caller in either engine), so that window would fall back to build-wide on every real build, and it would be model-supplied, which is the one thing a gate must not depend on. Kept off honest work: only verification subtasks are asked the question at all, so a subtask that correctly runs no tests is untouched; a marker for the *same* subtask is not a boundary, so re-reporting a completion is not refused for the run it already made; and the marker is written only after the gate accepts, so a refusal leaves the runs there for the retry it asks for. Both engines now mean the same thing by it — the wave path was already per-subtask (a child records into its own worktree spec dir, #1178) while the serial path was build-wide, so "a test ran" depended on which path a build took. Backward compatible: every ledger line on disk today is a run with no marker, so an existing evidence file reads exactly as it did and nothing already completed is retroactively refused. Shares the single escape hatch `AIFACTORY_TEST_EVIDENCE_GATE=off`; no second flag. Coder-path code that runs inside the build Job, so it ships via the `-nix` build image.

- **The PR that Approve opens is mergeable again: current base, and no factory-internal file in the diff (#1106).** Found on camera while recording the Factory#245 HITL governance demo — Approve opened a PR and GitHub refused the merge with `mergeable: false, mergeable_state: dirty`, conflicting on `.aifactory-status`, a factory-internal file with no business being in the PR. Two defects compounded, and either alone breaks the platform's human-oversight control. **Stale base:** the project checkout a build runs in is cloned once and reused, so its *local* base branch drifts behind `origin/<base>` by however many merges have landed (observed: local `main` one merge and a full day behind), and `WorktreeManager.create_worktree` cut the task branch from that stale ref — so the PR was based on an old commit and raced the next merge. Only the kubejob backend refreshed, pre-dispatch (#960); the subprocess backend never did. `create_worktree` now fetches `origin/<base>` and cuts from the fetched tip, which fixes both backends at the one point they route through. It deliberately does not move the local ref: the #960 `reset --hard` is safe only on the disposable kubejob clone, not on the shared checkout the subprocess backend runs concurrent builds and merge-backs against. **A fetch that fails now raises**, rather than falling back to the local ref — falling back *is* the bug, producing a green-looking build whose PR cannot merge, discovered only when a human clicks Approve. There is deliberately no "`origin/<base>` matches, so it must be fine" escape hatch: a remote-tracking ref is the memory of an earlier fetch, not evidence of currency, and in a checkout that never fetched it equals the stale local branch exactly. Only a repo with no `origin` at all proceeds, having nothing to be stale against; `gh auth setup-git` runs first so a missing credential helper is not mistaken for a broken remote, and `GIT_TERMINAL_PROMPT=0` plus a timeout keep the new network call from hanging a headless build instead of failing it. **Committed bookkeeping:** `.aifactory-status` (the ccstatusline file) was written at the *repo root* of the worktree and rewritten on every subtask, so in any project that already tracks it the coder staged it straight into the PR; the pathspec-exclude meant to prevent that failed outright in the pod, taking the whole safety-net `git add` down with it, and a `.gitignore` entry does nothing for an already-tracked file. `StatusManager` now writes `.aifactory/status.json` inside the gitignored runtime dir, so no repo-root file exists to stage, and the safety-net commit stages then unstages the bookkeeping instead of excluding it by pathspec — a pathspec quirk can no longer take the whole add down, and its failure logs at ERROR instead of being swallowed as a warning. Worktree commit/diff stats now compare against the remote base to match what the branch was cut from, so a two-commit task does not report dozens in the cockpit.

- **The merged tree is now verified against the service's real entrypoint, once, at the end of every build (#1123).** #1111 closed the per-subtask hole, but it judges the worktree a subtask is working in, which in a parallel wave is not the merged tree — so a worker that breaks a sibling's route when it merges later, and wiring that can only exist after the merge (the planner rightly splits "write the module" from "register it"), both stayed invisible. Measured on the final merged `aifactory/101-vat-quote-endpoint-with-half-u` tree with its own 91 tests: the suite passes **91/91 both with and without** `app.include_router(vat_quote_router)`, because every test naming `/api/quote` builds a throwaway `FastAPI()`. Deleting the one line that makes the endpoint reachable changed nothing; the feature shipped with zero coverage of the endpoint a user can call. The trailing-gate step — the only point in a build where every wave has merged and nothing is pending — now emits one more gate that imports the application entrypoint the repo's own tests name (`from app.main import app` and friends) and asserts every HTTP path the plan promised resolves on it, reading the OpenAPI schema and recursing into included routers so FastAPI 0.141's lazy `include_router` is still seen. It runs through the existing gate runner, so it inherits the host / factory-sandbox / k8s-Job / Nix-devshell backends and executes in the same environment the project's own `pytest` gate does; a failure lands in `GATE_FAILURES.md` for the QA/fix loop exactly as the #601 layout and #611f dependency guards do. Kept off correct work: no gate at all when the plan promises no HTTP path or no test names an entrypoint, only loopback URLs are treated as promises (a link to somebody's documentation is not a route this build must serve), and an app that cannot be imported is reported **skipped, never passed** — a lane that never ran must not read quieter than one that failed. Shares the single escape hatch `AIFACTORY_TEST_EVIDENCE_GATE=off` with #851/#1111; no second flag. Coder-path code that runs inside the build Job, so it ships via the `-nix` build image.
- **The test-evidence gate now checks the test touched the deliverable, not just that a test ran (#1111).** #851 proves a test *executed*; it cannot prove the test exercised what was *built*. Observed live on `101-vat-quote-endpoint`: wave worker C2 wrote a correct `APIRouter`, never registered it in `app.main` (deliberately, to avoid a file another wave worker might edit), and tested it through a `FastAPI()` instance constructed inside its own test file. 45/45 genuinely green, #851 satisfied, `POST /api/quote` a 404 on the shipped service — the tests passed against an application that existed only inside the test file. A later wiring subtask happened to catch it, which was luck of the plan shape, not a control. `update_subtask_status` now also refuses to complete a subtask that names an HTTP path (description, acceptance criteria, or the planner's `verification.url`) when every Python test mentioning that path fails to reach the shipped app — a file counts as reaching it by importing an application entrypoint (`app.main` and friends, `conftest.py` included so the ordinary `client` fixture pattern passes) without constructing a rival app, or by calling a live server over HTTP. Deliberately narrow so it never fires on correct work, because a gate that does gets switched off: no HTTP path in the subtask means no check at all (pure-function unit tests are untouched), no Python test mentioning the path means no check (a Go service is never judged by a Python heuristic), and one honest file frees the hollow ones. ON by default with the existing escape hatch `AIFACTORY_TEST_EVIDENCE_GATE=off`. Coder-path code that runs inside the build Job, so it ships via the `-nix` build image.

## 3.6.74 - 2026-08-18

### Fixed

- **Deploys reach the cluster again: cosign v3 signatures were invisible to Kyverno (Factory#799, Factory#804).** `aifactory` ran two days behind `main` with every CI check green. ArgoCD was reconciling normally and the gitops bump had landed; Kyverno was denying the Deployment at admission with `no signatures found`. #1286 bumped `sigstore/cosign-installer` v3.7.0 -> v4.1.2 on 2026-08-13, taking cosign v2 -> v3, and cosign v3 stores signatures as an OCI 1.1 referring artifact instead of the legacy `sha256-<digest>.sig` tag. `cosign tree` shows the split directly: the last image Kyverno accepted reports "Signatures for an image tag: ...sha256-....sig", the first it rejected reports "artifacts via OCI referrer". Kyverno is not behind — v1.18.2 vendors `sigstore/cosign/v3 v3.0.6` — but its `buildCosignOptions` never sets `ExperimentalOCI11`, which is what gates the referrers lookup, so it reads the legacy tag only. `type: SigstoreBundle` does not rescue it either: tested against the live cluster on a throwaway policy in its own namespace, it still reported "no matching signatures found" including with a `.*` subject regexp, because cosign v3 writes the OLD payload at the NEW location and that matches neither Kyverno verifier. The pin is reverted to v3.7.0 in all three signing workflows with a Dependabot ignore for its majors, since cosign v3 offers no supported way back: `--registry-referrers-mode=legacy` is a fetch mode that does not change where `sign` writes, `--tlog-upload=false` is refused outright, and `--new-bundle-format` warns it will be the only supported format in future versions.

- **A signing change that the cluster cannot verify now fails the build instead of the next deploy (Factory#804).** The existing "Verify signature (self-test)" step stayed green through the entire outage above, and structurally had to: it runs the same cosign that produced the signature, so it verifies a format only that version can read and agrees with itself by construction. A check that cannot fail when its consumer breaks is not a check. `.github/scripts/assert-signature-location.sh` asserts the signature is at the legacy tag — the one place Kyverno looks — and is called after every signing step in deploy, release (all three images) and build-nix. Verified against the two real images before being wired in: it passes the cosign v2 build and fails the cosign v3 one, so it would have gone red on the build that caused the outage rather than surfacing three days later as a stale deployment.

## 3.6.73 - 2026-07-23

### Fixed

- **Provider coder CLIs baked into the image (#791).** The `install-clis` init container npm-installed claude-code/codex/gemini into an emptyDir at pod boot; on a slow/hung npm registry it ran 8+ min and stalled the whole rollout, stranding in-flight specs. The image now bakes the pinned CLIs into `.npm-global` (already on PATH) at build time so the control-plane boot never touches npm. Mirrors the TFactory/PFactory fix; the gitops init-container removal follows once this image is live.

## 3.6.72 - 2026-07-23

### Fixed

- **Abandoned `in_progress` tasks are reaped so the cockpit stops showing them as running (#1001).** A build's Job can die without a terminal event (killed pod, node drain, control-plane roll, or a cleared job-state row); `reap_kubejob_builds` only touches tasks that still have a durable job-state row, so a task whose row is gone lists as `in_progress` forever. New `reap_abandoned_tasks` (task-level complement, run on a ~60s cadence in the kubejob reconcile loop) marks a task `failed` when its status is `in_progress`, it is not running in this pod's subprocess table, it has no `running` durable job-state row, and its spec dir has been untouched past a generous deadline (600s). The staleness grace prevents false-reaping a just-dispatched or genuinely-live build. Producer-side mirror of TFactory's #95 liveness sweep; downstream CFactory (#186/#187) then reflects reality.

## 3.6.71 - 2026-07-22

### Fixed

- **Plan-driven builds now auto-hand off to TFactory for testing (RFC-0008).** A PFactory→AIFactory handoff (`POST /api/tasks/from-plan`) built the code and opened a PR but stopped at `ai_review`, never reaching TEST: completion orchestration only hands off when `task_metadata.auto_handover_tfactory` is set, and only the from-ISSUE intake path set it. The from-PLAN handler now sets it too (merging into the execution profile, not clobbering it), gated on the same `AIFACTORY_INTAKE_AUTO_HANDOFF` opt-out and a no-op unless `TFACTORY_BASE_URL` is configured. Verified live: a finished clamp build was accepted by TFactory (`/api/specs/ingest` → 200).


## 3.6.70 - 2026-07-22

### Fixed

- **Builds no longer churn on spurious commit failures (#994).** After #991 stopped builds crashing, `commit_in_worktree` surfaced a pre-existing bug: it only treated `nothing to commit` as an empty-commit no-op, but git also says `no changes added to commit` and writes it to STDOUT (not stderr) with a non-zero rc — so a re-run whose worktree already carried the code was misread as a hard failure and the build churned in `coding` without opening a PR. It now matches every empty-commit phrasing across both streams. It also surfaces the real failure detail (rc + stdout + stderr + the git-add result) instead of printing an empty `Commit failed:` when the git error lands on stdout.


## 3.6.69 - 2026-07-22

### Fixed

- **Handoff builds no longer die when bwrap can't run, and the recovery path is crash-proof (#991).** A real PFactory→AIFactory build committed nothing, pushed no branch, and exited 1 → human_review. Two causes: (1) `sandbox.is_enabled()` only checked bwrap was INSTALLED, not that it can RUN — on a node that denies unprivileged user namespaces bwrap fails at exec (`No permissions to create a new namespace`), so every wrapped git commit failed. `_bwrap_works()` now probes bwrap once and degrades to an unwrapped passthrough when it can't spawn (same as bwrap absent), warning to enable `kernel.unprivileged_userns_clone=1`; the bash allowlist still applies. (2) With no commits, `recovery._load_attempt_history` re-opened the file after `_init_attempt_history`, but a per-subtask worktree spec_dir is torn down mid-build so `memory/` had vanished — an uncaught `FileNotFoundError` crashed the build. `_init_*` now re-create `memory_dir` before writing.


## 3.6.68 - 2026-07-21

### Fixed

- **The empty-build guard no longer blocks every kubejob build (#984).** 3.6.67's guard refused a real build — 7 commits, 5 files, 1247 added lines (TFactory run 5, issue #749, PR #750) — reporting `empty_build`, so verify never ran on perfectly good code. `_build_commit_count` measured the control-plane worktree, but the kubejob path builds inside the k8s Job and leaves that worktree on the BASE branch, exactly as the `_BASE_BRANCHES` comment a few lines above states. Confirmed in the pod: `HEAD=dev`, `count vs origin/dev: 0`. So `git rev-list --count origin/dev..HEAD` returned 0 for every kubejob build, empty or not; it looked correct only because the run it was written for happened to be genuinely empty too, so the right answer came out of a wrong measurement. The count is now trusted only when the worktree HEAD is the branch the build was supposed to produce; anything else is unknowable and fails open. **Scope reduction, stated plainly: empty-build detection therefore no longer fires on the kubejob path (the common one)** — at handoff time the control plane cannot see that build's commits, and detecting it properly needs a remote branch-vs-base comparison with credentials the handoff does not hold and must not take via argv. #984 remains open for that. A missed empty build wastes a verify cycle and leaves a diagnosable negative; a blocked real build silently drops verification from the pipeline, which is strictly worse.


## 3.6.67 - 2026-07-21

### Fixed

- **A build that produced no commits is no longer handed to verify (#984).** A build that wrote nothing reported success, opened no PR, and still handed off to TFactory, which then checked the branch out, found no implementation, generated tests against the missing feature and reported a rigorous-looking negative for code that was never written — the same hollow verify as TFactory #729, reached from the build side. Observed live on TFactory #741: `aifactory/005-mcp-health-check-block-metadat` was the same commit as its base (zero commits, zero changed files), the build still finished in four minutes reporting success, and the only signal was `pr_endgame -> pr_not_created`, which reads as a PR hiccup rather than a build that produced nothing. `maybe_auto_handoff_tfactory` now refuses when the build added zero commits on top of the base resolved by `_task_base_branch` (#980). `_build_commit_count` returns `None` when the question cannot be answered locally (no worktree — the RFC-0017 packed path returns outputs via MinIO and leaves the control-plane worktree's gitdir pointer broken), and only an explicit `0` blocks: refusing a build that merely could not be measured would be a worse bug than the one being fixed. The build still reporting `succeeded` for a no-op remains open in #984.


## 3.6.66 - 2026-07-20

### Fixed

- **The factory can open PRs against its own repositories again (#980).** Two separate guards compared the worktree's HEAD against a hardcoded `{"main", "master"}` to decide "is this the base branch?". On a repo integrating via `dev` neither fired. In `pr_endgame` that made `git fetch origin dev:dev` fail ("refusing to fetch into branch checked out at ...") so the branch was pushed but no PR opened. In the TFactory handoff it sent `dev` as `source_branch`, so verification checked out a tree **without the built code**, generated tests against the unimplemented feature, and correctly rejected all of them as permanently red -- a hollow verify reported as an ordinary negative result (TFactory #729). Both now compare against the task's actual `base_branch`. Only ever reproducible outside the demo repos, which all use `main`.


## 3.6.65 - 2026-07-20

### Security

- **The portal no longer executes third-party JavaScript (#975).** `@monaco-editor/loader` defaults to a jsDelivr URL and nothing overrode it, so opening the editor page fetched and ran CDN-hosted script inside an authenticated session that can dispatch builds — with no Content-Security-Policy anywhere to constrain it. Neither scanner covered this: the frontend builds in a separate stage and only its built assets reach the runtime image, so `node_modules` never lands in a layer Trivy inspects, while Dependabot's dompurify findings were unfixable because the version came from the hard-coded CDN URL. Monaco is now an exactly-pinned dependency vendored into the served static root, a CSP pins script execution to our own origin (`APP_CONTENT_SECURITY_POLICY` overrides it; empty disables), and the P0 gate scans the frontend lockfile directly.
- **Docs site dependencies: critical and high cleared (#976).** 28 advisories down to 19 moderate — `websocket-driver` (critical) and `serialize-javascript` (high, via an `overrides` pin) among them. Build-time only; nothing ships. Also pins `@docusaurus/theme-mermaid` exactly, matching its siblings — it was the lone caret range and drifted to a version its core rejects.
- **CodeQL analysis enabled (#977)** for Python and TypeScript, on push, PR and a weekly schedule.

### Fixed

- **Plan->AIFactory handoff no longer 404s "Project not found" (#321).** PFactory addresses the target project by the repo it planned against (`project_id=owner/repo`), but `POST /api/tasks/from-plan` matched that against the project registry keyed by internal UUID, so the planned-task handoff 404'd and never landed. Added `resolve_project_id()` (UUID | project name | `owner/repo` slug, matched against each project's `name`/`path`) and `from-plan` now resolves the incoming id before the registry lookup. Proven by driving a real plan through PFactory `emit-contract{dry_run:false}` — previously masked by the #324/#321 500 fix, now the handoff reaches the registered project. Exact-UUID stays the fast path.
- **Cleared the copilot HIGH-CVE class at the source (#971).** `@github/copilot` vendors `foundry-local-sdk` (a Microsoft Foundry local-model runtime the fleet never invokes) deep inside its platform bundle, and that subtree keeps surfacing HIGH npm CVEs one after another — adm-zip 0.5.17 (CVE-2026-39244), then serialize-javascript 6.0.2 (GHSA-5c6j-r48x-rmvq) once the first was patched. The image now removes the whole unused subtree instead of patching packages individually, replacing the per-package pin from 3.6.59. The CLI is verified with `test -x` rather than executed, because running it makes copilot re-download the same bundle into `~/.cache/copilot` and bake the vulnerability back in.


## 3.6.63 - 2026-07-19

- feat(pr-endgame): attach the opened PR to the TFactory verify task so the verdict posts back (#964). The verifying handoff is sent before the PR exists, so TFactory had no PR number to comment on. `_on_pr_opened` now calls `send_pr_attach` (best-effort) which POSTs `{pr_number, repo_slug}` to TFactory's new `POST /api/specs/{project}/{spec}/pr`; TFactory back-fills source.json (and posts immediately if verify already finished). Closes the structural slice of #964 (branch + issue slices shipped in 3.6.62 + TFactory#716). Companion: TFactory#717.


## 3.6.62 - 2026-07-19

- fix(handoff): thread the origin GitHub issue into the TFactory handoff contract provenance so the verify task correlates with its build + plan (#964). The label-driven `factory:low` fast path carries no PFactory plan, so `contract.provenance.github_issue` was empty and TFactory wrote `aifactory.github_issue: null`. `build_ingest_payload` now backfills it from `requirements.json` (`githubIssue.number` / `provenance.issue_number`), `setdefault` so a signed contract's issue always wins. Companion TFactory PR #716 reads the nested key and resolves `source_branch` so the VAL verdict's accepted tests commit back to the PR branch. Found via the live daily-driver demo (aifactory-demo#382 -> PR #383).


## 3.6.61 - 2026-07-18

- fix(build): return the kubejob build branch to the control plane so auto-PR can push (#959, PR #962). On the packed kubejob path the Job pushes `aifactory/<spec>` to origin (#751), but the control-plane `pr_endgame.create_pr` ran against a worktree that never had the branch, so `git push` failed `src refspec ... does not match any` and no PR opened. `create_pr` now `git fetch origin <branch>:<branch>` before pushing; fail-safe no-op on the co-mount path. Closes the last output-propagation slice — kubejob builds now open PRs unattended.
- fix(build): refresh the workspace base branch before each task so builds use current source (#960, PR #961). The registered workspace clone was cloned-once and never re-fetched, so per-task worktrees drifted behind the real default branch (built stale source). Each build now fetches + resets its disposable per-task clone to the remote base head (config-honouring main/dev), fail-open on network errors.


## 3.6.60 - 2026-07-18

- fix(coder): propagate `AIFACTORY_GRAPHIFY_ENABLED` to the kubejob build Job. With `AIFACTORY_BUILD_BACKEND=kubejob` the coder runs in a fresh Job whose env is an explicit allowlist (`_PASSTHROUGH_BUILD_ENV`), so the flag never reached `client.py` and graphify was silently off for every kubejob build. Added the flag to the passthrough; tooling (`graphifyy[mcp]`) was already in the build image. Unblocks the #804 graph-cache enablement run. (#804, PR #957)


## 3.6.59 - 2026-07-18

- fix(intake): self-heal orphaned `factory:queued` issues that were routed but never built. A dropped dispatch or pod-roll left an issue labeled queued with a confirmed processed-store claim, hiding it from every recovery path — orphaned forever. The poller now re-dispatches a queued issue with no build after a grace (`AIFACTORY_INTAKE_REQUEUE_AFTER_S`, default 600s), counted in a new `requeued` heartbeat bucket; conservative (never touches an issue that has a build, is within grace, or is hard-tier). (#951, PR #952)


## 3.6.58 - 2026-07-18

- fix(pr-endgame): resolve a base-branch worktree HEAD to the canonical build branch so the auto-PR opens against aifactory/<spec_id> instead of a rejected main->main PR (the #938 twin in the PR endgame). Completes hands-free intake: build -> auto-PR -> verify. (#948, PR #949)


## 3.6.57 - 2026-07-17

- fix(tasks): defensively coerce/skip malformed planner subtask fields (float id, off-type fields) so a single poisoned spec can no longer 500 GET /api/tasks or orphan every new intake issue. Completes the #942 fix. (#941, PR #946)
- feat(skills): seed the coding-skill library (40 provider-neutral skills across languages/backend/frontend/data/infra/quality); the existing matcher now has content to select and inject as skill_context.md. (#945)


## 3.6.56 - 2026-07-17

- fix(tasks): tolerate out-of-enum subtask status in load_spec_metadata instead of 500ing GET /api/tasks; an LLM-emitted "ready" status crashed the whole task list. May relieve the intake-orphaning symptom if dispatch loads specs through the same path. (#942, PR #943)


## 3.6.55 - 2026-07-17

- fix(handoff): never send a base branch as the verify source_branch. On the kubejob path the build runs inside the k8s Job and leaves the control-plane worktree on the base branch (main), so the auto-handoff read `main` and sent TFactory to verify a branch without the built code — every label-driven intake build failed at test (`planner_replan_budget_exhausted` / `triaged_empty`) despite correct code on `aifactory/<spec_id>`. A detected base branch (main/master) now falls back to the canonical build branch the Job always pushes. Dogfood-blocking; found stress-testing the intake path (Factory#295). (#938, PR #939)


## 3.6.54 - 2026-07-17

- feat(intake): the auto-PR endgame now respects the repo's integration branch and links its origin issue. `AIFACTORY_INTAKE_REPOS` entries accept `base_branch` (threaded intake -> from-issue -> task_metadata -> `gather_pr_context`, which previously defaulted to main whenever requirements named the repo); the auto-PR body carries `Fixes #N` from the stamped provenance issue number. Unblocks fleet dogfooding: PRs against dev-integrating repos land on dev, not main. (PR #936)


## 3.6.53 - 2026-07-17

- feat(tenancy): tenant-scope tasks/projects and stamp tenant on handoff events. Tenant resolved from `X-Tenant-Id` (default `"default"`) behind `AIFACTORY_MULTI_TENANT`; stamped into task metadata at intake and `/execution`; flag-gated tenant filtering on task/project lists; optional additive tenant on the TFactory ingest payload plus a local `tfactory_handoff.json` marker. Flag off is unchanged behavior. Part of the fleet multi-tenancy program (factory-gitops#13/#14). (#925, PR #934)


## 3.6.52 - 2026-07-17

- fix(plan): give `Story` the `is_handoff` property it promised. Story-mode plans put `Story` objects into `Phase.subtasks`; `Phase.is_complete()`/`get_pending_subtasks()` touch `.is_handoff` on every member and crashed with `'Story' object has no attribute 'is_handoff'`, which killed mark_complete and merge-back for every worker in the first live parallel wave — 2 of 3 workers' finished outputs were discarded and redone serially, cutting the ~3x wave speedup to ~1.6x. (#930, PR #932)


## 3.6.51 - 2026-07-17

- fix(kubejob): thread quick-mode (`--skip-qa` + `QUICK_MODE=true`) and selectedSkills (skill_context.md written into the spec dir before dispatch) into dispatched build Jobs; also thread an explicit `base_branch` override to the Job argv — the previous behavior silently dropped it and only looked correct when the auto-detected base happened to match. Completes #916. (PR #929)
- fix(credentials): auto-switch failover check falls back to the legacy data-dir `auto-switch.json` location. (#911, PR #923)
- fix(intake): from-issue intake is idempotent by issue number — redelivery of the same GitHub issue returns the existing task (`deduplicated: true`) instead of creating a duplicate spec and build, keyed on the already-stamped provenance issue number. (#878, PR #928)
- test(e2e): rewrite the e2e workflow coverage removed by the #903 suite triage against the current API. (#912, PR #927)
- ci: auto-close issues whose fix reached main via PR-body keywords (Factory#293 pilot replication), including the pipefail fix for pushes without closing keywords. (PR #924)


## 3.6.50 - 2026-07-17

- fix(prompts): load the real planner schema prompt (`apps/backend/prompts/planner.md`) instead of a non-existent `prompts_pkg/prompts/planner.md`; on a missing prompt the generator now hard-fails instead of silently substituting a one-sentence fallback. Every dispatched Job build had been planning schema-less, which is why plans lacked `parallel_safe`/file footprints and `--parallel` never produced waves. (#920, PR #921)
- fix(kubejob): derive `--force` from caller intent instead of passing it unconditionally, and only emit the plan-approval bypass warning on a real bypass. (#916, PR #919)
- style: ruff-format 4 files that landed unformatted on dev via a `--no-verify` merge, healing the repo-wide format gate. (PR #921)


## 3.6.49 - 2026-07-17

**3.6.48 shipped empty — this release is what 3.6.48's notes described.** The 3.6.48 release branch was cut from a stale local `dev` (the checkout failed silently behind a suppressed stderr, so the branch was taken from the previous release branch instead). It carried only a version bump and a CHANGELOG describing four fixes that were not in the build. The entry below is left in place, corrected, rather than rewritten: a changelog that quietly edits away a bad release is exactly the kind of lying artifact the fixes in this very release exist to stop.

Everything listed under 3.6.48 ships **here**, verified present in the built tree before tagging: #915 (#914 kubejob `--parallel` seam), #913 (#874 `factory:hard` -> PFactory planning), #910 (#903 web-server tests collected), #908 (#906 OpenAPI regeneration).


## 3.6.48 - 2026-07-17 [EMPTY RELEASE — contents did not ship; see 3.6.49]

### Fixed

- **Parallel execution now actually reaches run.py in dispatched build Jobs (#914).** 3.6.47 shipped the full control surface (labels, portal setting, env) and it resolved correctly all the way into `task_metadata.json` — but `KubejobMixin._start_build_unit` forwarded `parallel`/`workers` **only on its subprocess branch**, so the kubejob path dispatched without them and the Job's argv never carried `--parallel`. Since RFC-0016 made the kubejob backend the live default (#671), the #376 wave harness was inert on the cluster for **every** path — intake labels, the portal setting, and PFactory-planned contracts alike (PFactory derives `parallel`/`workers` from the epic's dependency shape and attaches them to every contract; they were dropped at this seam). Proven live by aifactory-demo#335: `task_metadata` said `"parallel": true` while the Job ran `run.py --spec ... --auto-continue --force` and built strictly serial (17 subtasks, 36.5 min). `build_run_py_job_manifest` now reuses `services/task_phase.py::_append_parallel_flags` — the same helper the subprocess path uses — rather than duplicating flag logic that would drift.
  Every layer was unit-tested and green; nothing tested the **seam** between task_metadata and the Job's argv. That seam now has tests.

### Added

- **`factory:hard` issues auto-route into PFactory planning (#874).** `POST /api/plan/sessions/from-issue` accepts the intake poller's payload and opens a plan session, preserving the RFC-0001 correlation key: `PlanSession.origin_issue_number` is kept distinct from `emitted_issue_number` (the epic PFactory creates), and `correlation_key_for` gives the origin precedence, repo-qualified. Still gated on `PFACTORY_INGEST_URL`; unset, the intake poller keeps refusing loudly with a maintainer-actionable message rather than mis-POSTing. Requires the PFactory side (PFactory#306), which cannot reach production until PFactory#303 (dev is ~19k lines behind main) is reconciled.

### Changed

- **TechDocs OpenAPI regeneration works and fails loudly (#906).** The step had failed on every run since **3.4.2** — `execution.py` imports apps/backend's `qa` package (and so `claude_agent_sdk`), declared only in `apps/backend/requirements.txt`, while the job's venv installed only the web-server's; the import could never resolve. `continue-on-error: true` hid it, so the job stayed green while the committed spec rotted ~20 releases behind. Both requirement sets are now installed, `continue-on-error` is gone, and the doomed bot-push to protected `dev` is replaced by a loud failure naming the drift and the fix. The spec is regenerated (v3.6.45, 290 paths).
- **`apps/web-server/tests/` is collected by CI (#903).** 301 tests had never gated a PR. 30 of 37 failures were `sys.path` accidents (fixed with one conftest). ~3,200 lines were deleted rather than repaired because they provably asserted nothing — including 35/35 `assert True` placeholders in `test_cli_integration_endpoints.py` and a `test_performance.py` that imported zero server code. Result: 231 tests, green and stable; measured coverage loss zero. Intent behind the removed tests is tracked in #911/#912.


## 3.6.47 - 2026-07-17

### Added

- **User-controllable parallel (multi-agent) execution for intake builds (#901, #902, #905).** AIFactory has been able to run a build's independent subtasks concurrently since #376 — each coding agent in its own child git worktree, disjoint file sets enforced by the wave scheduler, sequential merges, parent-owned plan state. PFactory-planned tasks have always used it (the planner derives `parallel`/`workers` from the epic's dependency shape and attaches them to every contract). Label-driven **intake** builds never did: nothing set the flag, so they always ran serial. Three control surfaces now exist, resolved most-specific-first — **label > portal setting > env > off**:
  - **Issue labels** (#902): `factory:parallel`, `factory:serial` (always wins), `factory:workers=N`; the GitLab scoped form `factory::parallel` is accepted, mirroring the RFC-0011 tier labels.
  - **Portal settings** (#901): `parallelExecution` + `parallelWorkers` (1-8), in Settings beside Solo Mode.
  - **Env** (#902): `AIFACTORY_INTAKE_PARALLEL`, `AIFACTORY_INTAKE_WORKERS` for a fleet-wide operator default.
  The setting deliberately outranks env (inverting solo mode's order): a portal toggle that an env var could override would be dead UI. `parallelExecution` is tri-state (`bool | None`) so "never expressed an opinion" is distinct from "chose off" — otherwise saving any unrelated setting (theme, uiScale) would have silently and permanently killed an operator's `AIFACTORY_INTAKE_PARALLEL=true`.
  Resolution happens once in `AgentService.start_task_execution` — the single point every entry path funnels through (intake, /start, plan-approval, auto-fix, delegation, both queue drains) — so an explicit argument still wins and no caller was special-cased.
  **Off by default**: the wave path has never run on a live intake build and interacts with the packed-KubeJob worktree layout behind #893. Opt in per issue with `factory:parallel` and watch a run before making it a fleet default.
  Worker bounds are intentionally three ceilings owned by three layers, not one number: portal 1-8 (outer envelope) > PFactory 4 (contract cap) > coder 3 (fallback). The narrowest in play wins, so a portal preference can never raise a contract's cap.

### Changed

- **TechDocs dependencies page refreshed (#904).** The techdocs job regenerates it and pushes straight to `dev`, but `dev` is protected and requires the `backend (ruff + pytest)` check, so the bot's push is rejected and the job fails whenever the page drifts. Committed via PR instead. The underlying design flaw (a bot that cannot push to a protected branch) is tracked separately.


## 3.6.46 - 2026-07-17

### Fixed

- **Worktree git commands no longer inherit ambient `GIT_*` env (#819).** Git exports `GIT_INDEX_FILE=.git/index` — a *relative* path — into every hook environment, so anything running under a pre-commit hook inherits it. Each git child re-resolves that relative path against its own cwd; inside a linked worktree `.git` is a FILE, not a directory, so `git worktree add` died with `fatal: .git/index: index file open failed: Not a directory`. `WorktreeManager` drives git across several repos and worktrees, so an inherited `GIT_INDEX_FILE`/`GIT_DIR`/`GIT_WORK_TREE`/`GIT_COMMON_DIR`/`GIT_OBJECT_DIRECTORY` silently aims git at the wrong index; `_git_env()` now scrubs them for every git subprocess. The retry that treated `index file open failed` as a transient hiccup is removed — it never was one, it was hiding this. The test suite is scrubbed process-wide too: five other tests shelled out to git under the poisoned env and, passing `capture_output` without `check=True`, failed SILENTLY (staging nothing, surfacing as baffling empty-diff assertions). Diagnosed as deterministic, not a load-dependent race: 5 failed -> 4388 passed under a hook env.


## 3.6.45 - 2026-07-17

### Fixed

- **Build no longer hard-fails "0/N no runnable subtask" on an unsatisfiable planner plan (#896).** An LLM planner slip that gives the entry phase an unsatisfiable dependency (forward dep, phantom phase, or cycle) left `get_available_phases()` empty forever, so `get_next_subtask()` returned `None` and the coder failed the whole build without running a single subtask. `get_next_subtask` now falls back, when no phase's deps are satisfiable but pending work remains, to the earliest incomplete phase with pending subtasks (deps ignored, logged) — the same "a bad planner output never bricks a build" stance as the wave scheduler. Never fires on a genuinely complete plan. (Also cleaned plan.py's pre-existing mypy-strict debt to 0; behaviour-neutral.)


## 3.6.44 - 2026-07-17

### Fixed

- **Intake -> TFactory handoff now conveys the built branch, so verification examines the actual build (#893).** `build_ingest_payload` derived `source_branch`/`git_url` solely from the local build worktree; for a packed KubeJob build (RFC-0017) the worktree on the control plane is not a git-valid checkout, so `_git_info_and_push` returned nothing, `source_branch` was omitted, and TFactory verified against BASE — seeing no diff/no built symbol and failing with `planner_replan_budget_exhausted`. Now, when the worktree can't provide them, `source_branch` falls back to the fixed build-branch convention `aifactory/<spec_id>` (already pushed to origin by the build) and `git_url` resolves from the project's shared base-repo origin. `source_branch` — the load-bearing field — is now always set.


## 3.6.43 - 2026-07-16

### Added

- **Intake builds now auto-hand off to TFactory for independent verification.** The AIFactory -> TFactory handoff (`maybe_auto_handoff_tfactory`, #852) has been wired into the completion path since #852, but gated on `auto_handover_tfactory` in task_metadata — which only the `/execution` API set. The intake (from-issue) path never set it, so the independent verifier — the fleet's core differentiator — had never run on an autonomous intake build. `from_issue` now sets `auto_handover_tfactory=true` on the created task (default on; opt out per deployment with `AIFACTORY_INTAKE_AUTO_HANDOFF` in {0,false,no,off}). Safe when TFactory is absent: the handoff is a no-op unless `TFACTORY_BASE_URL` is configured. On the live cluster `TFACTORY_BASE_URL` + `APP_API_TOKEN` are already set, so a completed intake build now triggers TFactory verification.


## 3.6.42 - 2026-07-16

### Fixed

- **Coder commit hygiene: no more `chore(agent): safety-net` commits from bookkeeping churn.** The safety-net (`commit_uncommitted_changes`) did `git add -A`, which staged `.aifactory-status` (ccstatusline) and `.aifactory-security.json`; those churn every subtask and, once tracked, every later safety-net re-committed them — leaving a safety-net commit as the branch tip. It now excludes that bookkeeping and makes no commit when only bookkeeping changed, so a build's branch tip is the coder's real `aifactory: N.N - ...` commit. Also nudged the coder prompt (STEP 13) to stop writing standalone `FINAL REPORT` summary files — the commits + plan + build-progress are the record.


## 3.6.41 - 2026-07-16

### Fixed

- **FileLock async deadlock under contention (#885).** `FileLock.__aenter__` ran the spinning sync `_acquire_lock` via `run_in_executor`, holding a worker thread for its whole `time.sleep` wait. With more waiters than the thread pool has threads (~6 on a 2-CPU host), the spinning acquires starved the pool and the lock-holder's release could never get a thread — a real deadlock in a utility the GitHub runner uses. The async path now polls the non-blocking flock in the event loop with `await asyncio.sleep`, holding no thread during the wait.
- **GitHub rate limiter (#882, #883).** `TokenBucket` no longer raises `ZeroDivisionError` on `refill_rate=0.0` (a valid "hard cap, never refills" config); and the `@rate_limited` decorator now consumes a token on every GitHub call instead of only when the bucket was already empty — so the 5000/hr cap is actually enforced and requests are recorded.

### Changed

- **CI now collects the 303 co-located tests under `apps/backend` (#854)**, which `testpaths = tests` had never run. Triaged the fallout (a stale mock, an obsolete test, a never-propagated rename, and the two rate-limiter + one file-lock bugs above). Added `.envrc.example` and removed live secrets / `ANTHROPIC_API_KEY` from the tracked `.envrc` (#831).


## 3.6.40 - 2026-07-16

### Fixed

- **A crash mid-route no longer strands an intake issue forever (#870).** The poller claimed an issue then routed it; if the pod died between the two, the durable claim persisted with no build and the issue was never retried — stuck invisibly (how it presented as "the poller stopped", #868). Seen live on `aifactory-demo#325`. Fixed with a crash-safe, multi-replica-safe two-phase claim: a claim is inserted UNCONFIRMED, `confirm_processed` marks it done the instant the route succeeds, and a claim still unconfirmed after 600s is reclaimed via a single atomic conditional UPDATE. The `confirmed` column defaults to 1 so existing claims are never mass-reclaimed on upgrade. A rare residual (route created a task but crashed before confirm -> reclaim duplicates) is tracked as #878 (from-issue idempotency).


## 3.6.39 - 2026-07-16

### Fixed

- **Intake + CI cleanup sweep.** (#838) Removed the never-functional `aifactory-review` workflow that went red on every PR — it POSTed to a route that never existed and, being on AIFactory's own repo, could never reach the project-scoped review engine. (#861) The intake poller now creates its own missing `factory:*` labels on demand instead of leaving routed issues stuck at `factory:low` (gh fails the whole label apply if the label is absent). (#843) The RFC-0011 hard tier — which has no PFactory endpoint to route to — now refuses with a maintainer-actionable message instead of an internal `PFACTORY_INGEST_URL unset` error; the real correlation-preserving ingest endpoint is tracked as #874. (#847) The intake API token no longer falls back to `GH_TOKEN` (a GitHub PAT can only 401 against our own API) — it uses `APP_API_TOKEN`; the issue-number correlation and poll-count visibility halves were already resolved by earlier work and #868.


## 3.6.38 - 2026-07-16

### Fixed

- **Intake poller could look dead and (theoretically) wedge (#868).** `poller_loop` only logged `intake poll:` when it routed or failed something, so a healthy poller whose issues were all already-queued logged nothing and was indistinguishable from a hung one — which is exactly how it looked while verifying #851. Added an idle heartbeat (INFO, ~every 5 min) so liveness is visible, and a per-poll `asyncio.wait_for` timeout so a hung provider/network call (`_fetch_issues` has no hard timeout of its own) is abandoned for that tick and the loop keeps ticking instead of wedging. Separately filed #870: an issue claimed then never routed (pod killed mid-route) is stranded with no retry.


## 3.6.37 - 2026-07-16

### Added

- **Honest-verification gate: the coder can no longer report a test/verification subtask complete for tests it never ran (#851).** The Dishonest Coder, live — on the first autonomous run the coder wrote `[x] Run all tests` and `Ready for merge` for a Go repo with no toolchain to run `go test`; the tests never ran and the correct patch was luck. A PostToolUse hook now records every real test-command Bash run (tamper-evident — the actual execution, not the model's self-report) to `.aifactory/test_evidence.jsonl`, and `update_subtask_status` refuses to mark a test/verification subtask `completed` unless a test command actually ran and did not clearly fail, with guidance to run the tests or honestly mark it `failed` (RFC-0006). ON by default; escape hatch `AIFACTORY_TEST_EVIDENCE_GATE=off`. This is coder-path code that runs inside the build Job, so it ships via the `-nix` build image (auto-rebuilt + re-pinned by #856).


## 3.6.36 - 2026-07-16

### Fixed

- **A finished kubejob build now reports to CFactory and hands off to TFactory (#852).** After #857 a green k8s-Job build reaches `done`, but the reaper only WRITES the job-state row — it did none of what the in-pod path does on completion. So a successful packed build (the default path) leaked its pooled Claude credential, never drained the build queue, emitted no completion event (CFactory blind), and never fired the TFactory handoff (the independent verifier had never run on an autonomous build). The completion half is Factory#253's "output propagation": the Job writes its plan/usage/task_logs into an ephemeral `/work` emptyDir and pushes them to object storage (#853), while the control plane reads its own pre-dispatch copies. Fix: an `on_done` callback injected into `KubeJobBuildBackend`, fired once from `_done`, that releases the credential, drains the queue, and runs the SAME `run_terminal_completion` the in-pod path uses — fetching the pushed artifacts and emitting the event + handoff, so the two backends finish identically (RFC-0016 parity). The board still surfaces the build for human review via the durable `done` overlay; the PR endgame stays off unless enabled; the handoff only fires when the task opted in (`auto_handover_tfactory`).


## 3.6.35 - 2026-07-15

### Fixed

- **Every kubejob build was reaped as "stranded" and escalated to `human_review`, however well it went (#857).** `job_dispatch`'s contract said "the Job writes its own job-state row; the control plane reconciles by polling Postgres" — **that contract was never implemented**. `run.py` has no job-state write, and `mark_terminal` does not exist anywhere in `apps/backend`; every writer lives in the control plane. So no build ever wrote a terminal row: the reaper waited out `ttlSecondsAfterFinished` (300s), found the Job GC'd, and failed it. Proven live on `aifactory-demo#320`/`#322` — correct patch, branch pushed, task escalated ~300s after the Job finished, exactly the TTL. The answer was already in hand: `_job_exists` fetched the Job object every 15s and returned a bool, discarding `.status.succeeded`, so the reaper saw the succeeded Job ~20 times and ignored it each time. Now `_job_outcome` returns `succeeded | failed | running | gone` and the caller acts on it (`succeeded` -> done, `failed` -> failed, `running` -> the existing deadline guard, `gone` -> the existing stranded reap, now a genuine anomaly). `.status` is authoritative because `backoffLimit: 0` means one attempt. Chosen over implementing the documented contract: needs no Job-side code, no `DATABASE_URL` in a container running agent-authored code, and no new build image — so it cannot ship dead behind the stale-image trap (#856). The module docstring, which asserted the unimplemented contract, is corrected too.


## 3.6.34 - 2026-07-15

### Fixed

- **Every successful packed build escalated to `human_review`: the Job's `implementation_plan.json` never reached the control plane (#852, Factory#253 "output propagation").** The packed Job unpacks into `/work` — an emptyDir, deliberately, since that is what makes it node-agnostic (RFC-0017 #190) — and records each subtask `completed` in the plan there. The control plane counts completed subtasks from the data-PVC spec dir, which the packed path never populates, so it saw **0** and applied the #287 guard ("a clean exit with no successful subtask is emitted as FAILED"). Correct guard, stale input. Proven on the first autonomous handover (`aifactory-demo#320`): a correct patch, branch pushed, and still `human_review` / `errors` / `subtasks: 0` — the control-plane spec dir held only `requirements.json`, `spec.md`, `task_metadata.json` while the branch carried the finished plan. The branch escapes via `git push` (#751); the plan did not. Fixed by extending the existing return leg (`maybe_push_usage`/`maybe_fetch_usage` for `token_usage.json`, `maybe_push_task_logs`/`maybe_fetch_task_logs` for `task_logs.json`) with `maybe_push_plan`/`maybe_fetch_plan` at the same two call sites — `implementation_plan.json` was simply never added to it. Unlike its siblings the fetch **overwrites**: the control plane wrote the pre-dispatch original (all subtasks `pending`), so a bail-if-present guard would keep the stale copy and preserve the bug. This unblocks the AIFactory -> TFactory handoff, which never fired because no build ever reported success.


## 3.6.33 - 2026-07-15

### Fixed

- **Every build Job died before starting: `runAsNonRoot` without a numeric `runAsUser` (#848).** #812 set `runAsNonRoot` and deliberately omitted `runAsUser` ("the task images declare their own non-root uid"), but the kubelet cannot verify a *name*. The build image declares `USER nonroot`, so the kubelet refused every task container: `container has runAsNonRoot and image has non-numeric user (nonroot), cannot verify user is non-root` -> `CreateContainerConfigError`. Observed on the first Claude Code -> Factory handover run: **342 retries over 76 minutes, zero code written**, while the task reported `in_progress` and the Job showed `Running` — the exact silent-no-op class the July benchmark measured as 22/50 empty patches. The initContainers already pinned numeric uids (busybox/node default to root), which is why *they* started and the task container did not. This is the second victim of the same #812 premise from the opposite direction: the gate image *is* root and needed `runAsNonRoot` dropped (#840/#841); the build image is non-root *by name* and needs a numeric uid. Now pins `runAsUser: 65532` — verified from the image (`id` reports `uid=65532(nonroot)`) and already the uid the control plane creates worktree files as, so it changes no behaviour and only lets the kubelet verify what was already true. `runAsNonRoot` is kept: unlike the gate image, this one genuinely is non-root.


## 3.6.32 - 2026-07-15

### Fixed

- **The web-server ran blind after startup: alembic's `fileConfig` destroyed the app's logging (#844).** `MIGRATIONS_AUTO_APPLY=true` runs `alembic upgrade head` inside the long-running server, which imports `env.py`, which calls `fileConfig`. The existing `disable_existing_loggers=False` preserves logger *objects* but `fileConfig` still rewrites the **root** logger from `alembic.ini`'s `[logger_root]` (`level=WARN`, `handlers=console`). Since `server.*` loggers propagate to root, the app lost both `RotatingFileHandler`s and every INFO one line into boot — measured in the running pod: `INFO/[Stream,RotatingFile,RotatingFile]` -> `WARNING/[Stream]`, `logger.info visible? False`. That is why `server.log` stops dead at "running `alembic upgrade head`" and only ERROR noise reaches stdout afterwards: no request logs, no lifecycle lines, nothing to debug with. It also made the RFC-0011 intake poller appear never to start — neither its enabled *nor* its disabled log line could be emitted. Now `fileConfig` is only called when nothing else has configured logging (root has no handlers), so standalone `alembic upgrade` is unchanged while the in-process path inherits the app's handlers.


## 3.6.31 - 2026-07-15

Hotfix for a gate-lane regression that 3.6.30 shipped, plus CI cleanup.

### Fixed

- **The gate lane could not run at all: `runAsNonRoot` on a root nix image (#840).** 3.6.30 shipped #812's Job-pod hardening, which set `runAsNonRoot` on the premise that "task images declare a non-root USER". True of the build image (`aifactory:*-nix` is `USER nonroot`), false of the gate image: `AIFACTORY_SANDBOX_IMAGE` is `tfactory-runner-nix`, `USER 0:0`, because nix builds run as root and nix must write `/nix/var`. The kubelet refused the container outright (`container has runAsNonRoot and image will run as root`, `CreateContainerConfigError`), so every gate Job died before running a single command — with no gate log to point at. #812 also dropped ALL capabilities, which breaks nix a second way: the image ships `build-users-group = nixbld`, so any local build setuids to a build user (`setting uid: Operation not permitted`). Now matches TFactory#651, which met the same Factory#274 checklist on the same image and declined `runAsNonRoot` for exactly this reason. The hardening otherwise stands: seccomp `RuntimeDefault`, no privilege escalation, `privileged: false`, all capabilities dropped except the six proven necessary on a live gate Job (`CHOWN`, `DAC_OVERRIDE`, `FOWNER`, `SETUID`, `SETGID`, `KILL`). The build path is untouched.
- **CVE-2026-11940 cleared on `dev` too (#839).** #836 bumped the pinned `chainguard/python` base on `main` only, so every PR (which targets `dev`) kept failing the Trivy gate on `python-3.14.6-r2`.

### Changed

- **Removed the advisory whole-repo `python (mypy)` CI job (#837).** 974 errors across 185 files, never green in its life (0/30 runs), already `continue-on-error: true` — unread annotations plus a permanent red X that taught everyone a failing check is normal. Changed-file coverage is unaffected and stricter: `cq-ratchet.yml` runs mypy `--strict` per changed file and fails on an error-count increase.


## 3.6.30 - 2026-07-15

The July 2026 cycle: the first external benchmark, the reliability fixes it exposed, and cost-aware model routing measured at a 55 percent reduction.

### Added

- **Per-stage cost-aware model router, RFC-0014 v1 (#803, #811, #822).** Each stage now routes to an appropriately sized model tier (`small`/`mid`/`frontier`) instead of every stage paying frontier prices. The router consumes the contract's `routing.requested`/`overrides` tiers and applies the RFC-0011 difficulty tier as a **capability floor**, so a hard task can never be routed below the model it needs. Every worker in the completion event is stamped with the tier it ran at, so the routing decision is visible in the cockpit rather than taken on faith. Measured on three identical tasks: **6.48 USD -> 2.91 USD, a 55 percent reduction at essentially the same token volume** (13.285M vs 13.291M) — the saving is the model mix, not less work.
- **Graphify code-graph cache in MinIO, keyed by repo+commit (#804, #809).** The Tree-sitter graph was rebuilt per task and lost with the Job. It is now cached on the existing artifact_store/MinIO seam (`graphify/{repo_slug}/{head_commit_sha}/graph.json`): an exact hit skips the build, a miss builds then uploads best-effort. Cache errors are always swallowed and never fail a build. Still default OFF behind `AIFACTORY_GRAPHIFY_ENABLED`.

### Fixed

- **Empty patches: the coding session could stall on connect and burn to the Job deadline (#816, #818, #823).** The external SWE-bench Verified baseline showed 22 of 50 runs produced **no patch at all** — nearly half of all failures were silent no-ops, not wrong answers. Root cause: entering the agent client spawns the CLI and its MCP stdio servers, two of which were fetched over the network at connect time; on a cold or network-restricted runner that fetch hung, no first model call ever happened, and with no timeout on the path the session burned silently to the Kubernetes deadline. Fixed in depth: (1) a connect/first-token watchdog (`run_session_guarded`, `AIFACTORY_FIRST_TOKEN_TIMEOUT`, default 120s) fails fast into the existing retry path instead of hanging for an hour; (2) the MCP servers are pre-baked into the runner image so the fetch does not happen at run time at all; (3) the rate-limit wait is bounded below the build deadline so no single wait can consume the whole build.
- **Plans with subtasks missing a `status` field silently no-opped (#817, #820).** A one-line divergence between two loaders meant such plans selected nothing and the coder exited reporting there was nothing to do — writing zero code on real plans.
- **A build with 0/N subtasks completed reported success (#779, #810).** The run now fails instead of exiting 0.
- **Codex exited quietly on an empty response (#779, #827).** The discarded stderr tail is now surfaced, exposing the cause of the no-op rather than hiding it.
- **Routing was completely inert: the RFC-0011 difficulty tier's static `metadata.model` outranked the router (#825, #826, #828).** Found because the first cost measurement showed routing on and off costing exactly the same. Routing is now consulted **before** the static tier model, and the capability floor is applied on the env policy path too.
- **Gate Jobs mounted a node-stranded RWO Nix-store PVC and could not schedule (#253, #830).** `local-path` is `WaitForFirstConsumer`, so each PV lands on whichever node first consumed it; on the factory cluster `aifactory-data` and `aifactory-nix-store` stranded on **different** nodes, and a pod mounting both satisfies no node's affinity. #258 had fixed this for the build path only — the flip landed on one path and silently missed the other. The nix-source predicate now lives in one shared place (`core.nix_env.nix_in_image`) that both Job paths read. Also removes the RWO mutex that serialised concurrent Jobs (TFactory#623).
- **`from-issue` intake did not write `spec.md`, so `run.py` could not find the spec (#806, #807).**
- **`cq_ratchet` wrote base-version temp files under a mangled basename (#815).**
- **Vendored `factory_common` restored and excluded from ruff (#802).**

### Security

- **Pre-coder untrusted-content scan gate (#805, #813, Factory#273).** Spec/issue-derived text originates from untrusted sources (GitHub issue bodies, brownfield repos); prompts that point the agent at that content now carry an explicit "data, not instructions" boundary, and inline interpolations are wrapped by the fleet's delimiter wrapper.
- **`chainguard/python` digest bumped to clear libexpat1 HIGH CVEs (#808).**
- **Per-task Job pods hardened: pinned securityContext + NetworkPolicy coverage (#812, Factory#274 checklist).** Both per-task Job builders (`core/job_dispatch.py` build Jobs and `core/kube_sandbox.py` gate Jobs) now pin `runAsNonRoot` + `seccompProfile: RuntimeDefault` at pod level and `allowPrivilegeEscalation: false` + `capabilities: drop ALL` on every container (the non-root guarantee previously came only from the image; no seccomp profile was pinned). The `install-clis`/`seed-creds` initContainers pin explicit non-root uids so the kubelet accepts them under `runAsNonRoot`. Job pods now also carry the `factory.io/kind: task` label and the chart gained a second NetworkPolicy (`networkPolicy.tasks`, default on) selecting it — Job pods previously matched no policy at all — with default-deny ingress and egress limited to DNS, public 443 (nix binary caches, git remotes, LLM APIs) and the chart's own pods (control-plane API + bundled Postgres); in-cluster MinIO/external Postgres are opted in via `networkPolicy.tasks.egress.extraRules`. Also adds the missing `guides/security/gvisor.md` that `values.yaml` references (gVisor caveats: no bwrap `strict` mode, no Nix local builds). No `readOnlyRootFilesystem` — nix writes `/nix/var` and the task writes `$HOME` on the rootfs.


## 3.6.29 - 2026-07-10

### Changed

- **Repo-wide `ruff format` sweep (#799).** Formatted the whole tree with the pinned ruff 0.14.10 (`standards/ruff.toml`). The `cq-ratchet` gate only enforced `ruff format --check apps/backend`, so `apps/web-server`, `tests`, and `scripts` had drifted unformatted despite the "formatter-clean repo-wide" intent; `ruff format --check .` is now clean. Formatting-only — no logic changes.


## 3.6.28 - 2026-07-10

### Fixed

- **Release pipeline can pull the private `tfactory-runner-nix` base image.** `release.yml` logged into GHCR with `GITHUB_TOKEN`, which can't read the private, repo-unlinked `ghcr.io/olafkfreund/tfactory-runner-nix` package the image build `COPY`s from (`Dockerfile:255`) — so the first version-bumped release (`v3.6.27`) 403'd on the baked-Nix-store image step. Now uses `GHCR_PAT || GITHUB_TOKEN`, mirroring `deploy.yml`. This release also regenerates the full release artifacts (image, SBOM, cosign signature) that `v3.6.27` could not produce.


## 3.6.27 - 2026-07-10

### Removed

- **Repo-wide over-engineering cleanup (ponytail-audit) — ~10.5k lines, 7 deps (#797).** Deleted verified-dead code: backend `runners/github/` review-intelligence modules (trust, learning, confidence, duplicates, multi_repo, cleanup, onboarding, memory_integration), the `bmad/` subagent framework + context_shard/agent_adapter/session_spawner, and 18 unraised exception classes; web-server dead `verify_token`/`bearer_scheme`; frontend dead components/shims (DevTools\*, DisplaySettings, TerminalDropdown, AddWorkspaceModal, release-store, shell-escape, `components/` barrel). Removed unused dependencies `gitpython`, `aiofiles`, `python-dotenv`, `zod`, `react-resizable-panels`, `uuid`, `@types/uuid`. Test-covered modules (qa/providers, gemini shims, output_validator, build_cached_system_blocks) and live CLI shims were kept; the required backend gate (ruff + pytest) is green.

### Changed

- **Behavior-preserving refactors to stdlib/native (#797).** Frontend `use-toast` hand-rolled reducer → zustand, `uuid` → `crypto.randomUUID()`, `hookProxyFactory` → native `Proxy`, inlined single-consumer wrappers; web-server lazy singletons → `@functools.cache`, extracted a `_json_store` helper, and deduped `_slugify` (→ `server/utils/slug.py`) and profiles-path resolution.

## 3.6.29 - 2026-07-10

### Changed

- **Repo-wide `ruff format` sweep (#799).** Formatted the whole tree with the pinned ruff 0.14.10 (`standards/ruff.toml`). The `cq-ratchet` gate only enforced `ruff format --check apps/backend`, so `apps/web-server`, `tests`, and `scripts` had drifted unformatted despite the "formatter-clean repo-wide" intent; `ruff format --check .` is now clean. Formatting-only — no logic changes.


## 3.6.28 - 2026-07-10

### Fixed

- **Release pipeline can pull the private `tfactory-runner-nix` base image.** `release.yml` logged into GHCR with `GITHUB_TOKEN`, which can't read the private, repo-unlinked `ghcr.io/olafkfreund/tfactory-runner-nix` package the image build `COPY`s from (`Dockerfile:255`) — so the first version-bumped release (`v3.6.27`) 403'd on the baked-Nix-store image step. Now uses `GHCR_PAT || GITHUB_TOKEN`, mirroring `deploy.yml`. This release also regenerates the full release artifacts (image, SBOM, cosign signature) that `v3.6.27` could not produce.


## 3.6.27 - 2026-07-10

### Removed

- **Repo-wide over-engineering cleanup (ponytail-audit) — ~10.5k lines, 7 deps (#797).** Deleted verified-dead code: backend `runners/github/` review-intelligence modules (trust, learning, confidence, duplicates, multi_repo, cleanup, onboarding, memory_integration), the `bmad/` subagent framework + context_shard/agent_adapter/session_spawner, and 18 unraised exception classes; web-server dead `verify_token`/`bearer_scheme`; frontend dead components/shims (DevTools\*, DisplaySettings, TerminalDropdown, AddWorkspaceModal, release-store, shell-escape, `components/` barrel). Removed unused dependencies `gitpython`, `aiofiles`, `python-dotenv`, `zod`, `react-resizable-panels`, `uuid`, `@types/uuid`. Test-covered modules (qa/providers, gemini shims, output_validator, build_cached_system_blocks) and live CLI shims were kept; the required backend gate (ruff + pytest) is green.

### Changed

- **Behavior-preserving refactors to stdlib/native (#797).** Frontend `use-toast` hand-rolled reducer → zustand, `uuid` → `crypto.randomUUID()`, `hookProxyFactory` → native `Proxy`, inlined single-consumer wrappers; web-server lazy singletons → `@functools.cache`, extracted a `_json_store` helper, and deduped `_slugify` (→ `server/utils/slug.py`) and profiles-path resolution.

### Added

- **Safety-net commit so agent work is never lost (#611 g, RFC-0008 §3.2).** The coding agent commits its own work, but if it finished with files written and uncommitted, a later post-session bookkeeping step that aborts (e.g. LLM insight extraction) — or a worktree teardown — could lose them (the demo nearly lost `app/main.py`). New defensive `agents/utils.commit_uncommitted_changes()` stages + commits any leftover changes in the worktree; `agents/session.post_session_processing` calls it right after computing the agent's own commit count and **before** the abortable bookkeeping. It only preserves files (does not count toward `new_commits`/completion, so an unconfirmed subtask is still retried with its work safely committed) and never raises. 3 unit tests over a real temp repo; session/agent suites green.

- **qa_fixer auto-repairs mechanical defects instead of escalating (#611 e, RFC-0008 §3.2).** The taskboard demo escalated to human review on deterministic, fixable problems. `prompts/qa_fixer.md` (CRITICAL ACTIONS + a PHASE 3 repair table) now directs the fixer to repair mechanical/structural defects itself — create a missing runnable entrypoint, add a used-but-undeclared dependency to the manifest (`httpx`, `pytest`, …), create a missing config/asset, fix a wrong import path / missing `__init__.py` — and to escalate only for genuine product/human-judgement calls.
- **Provider bounded-retry + failover in the QA loop (#611 c, RFC-0008 §3.2).** The taskboard demo escalated to human review after a hung gemini CLI timed out 300s×3 on the *same* provider — there was no failover and no overall time budget. New pure `core/provider_failover.py`: `failover_chain()` (primary first, then a default `claude→codex→antigravity` chain, overridable via `AIFACTORY_PROVIDER_FAILOVER`), `next_provider()`, `should_failover()` (the danger-zone guard — returns False for auth/model-not-found/quota faults a different provider can't fix, so those still escalate immediately), and `DeadlineBudget` (monotonic, `AIFACTORY_PROVIDER_DEADLINE_S`, default 900s). Wired into `qa/loop.py`: when a provider stalls (`MAX_CONSECUTIVE_ERRORS` without progress) the loop now rotates to the next provider in the chain and resets the counter instead of escalating — bounded by the deadline and short-circuited on config-fault errors. 22 unit tests on the decision core; existing QA-loop suites green. Wiring the same failover into the coder/build loop is a follow-up.

- **QA smoke-boot the artifact, not just pytest (#611 d, RFC-0008 §3.2).** The taskboard demo passed pytest against an app assembled only in `conftest` while there was no runnable entrypoint, and escalated to human review. `prompts/qa_reviewer.md` gains a mandatory **PHASE 2.5: SMOKE-BOOT** (plus a CRITICAL ACTIONS rule): start the artifact from its real entrypoint, probe `/health` (2xx) on the running process, and exercise at least one acceptance criterion over HTTP — not via in-process `TestClient`/`conftest`. No runnable entrypoint / failed boot / `/health` never green ⇒ **REJECT**, not approve. A green pytest run over an unbootable artifact is a FAIL.
- **Coder prompts must declare test dependencies (#611 f, RFC-0008 §3.2).** The taskboard demo shipped an unrunnable artifact because the generated `requirements.txt` omitted `httpx` — which FastAPI's `TestClient` needs but `fastapi` does not pull in. `prompts/coder.md` (CRITICAL ACTIONS) and `prompts/coder_story_enhanced.md` (STEP 6) now require every imported package — runtime **and** test (`httpx`, `pytest`, …) — to be declared in the project's dependency manifest so the artifact installs and the suite runs on a clean machine, calling out the `httpx`/`TestClient` trap by name. Prevention half of the missing-dep failure (the qa_fixer mechanical cure is the (e) follow-up).
- **Build-time auth pre-flight + opt-in headless API-key preference (#611 a+b, RFC-0008 §3.2).** The 2026-06-18 taskboard demo built nothing because the `CLAUDE_CODE_OAUTH_TOKEN` was *present but expired* — the build ran empty and escalated to human review. New `core/auth_preflight.py` runs a live, generation-free credential probe (`GET /v1/models`) just before a build and classifies it `ok` / `auth_failed` / `inconclusive`; wired into `cli/build_commands.handle_build_command` after `validate_environment`. Three modes via `AIFACTORY_AUTH_PREFLIGHT` — `off`, `warn` (default: probe + log, never blocks), `enforce` (abort with a named error on a definitive 401/403). Default `warn` so enabling it can never false-abort a valid build; `inconclusive` (network/5xx/SSL) never blocks in any mode. Prefers `ANTHROPIC_API_KEY` (verified `x-api-key` probe) and otherwise probes the OAuth token via `authorization: Bearer` + the oauth beta header. (b) adds an opt-in `AIFACTORY_HEADLESS_PREFER_API_KEY` so headless/benchmark runs can prefer the non-expiring `ANTHROPIC_API_KEY` over the interactive OAuth token — effective only when `AIFACTORY_ALLOW_API_KEY` is already set, so the anti-silent-billing default holds. Slice 1 of #611 (probes anthropic, the demo cause + pinned planner; gemini/openai probes are a follow-up).
- **Real OS sandbox around agent bash, enforced on-cluster (#363, security epic #318 — last open child).** The agent runs under `bypassPermissions` with a soft command allowlist; this adds the missing OS boundary (AC1). `server/services/sandbox.py`'s `fs` mode now runs **unprivileged in-pod** (k3d included): the privilege-requiring `--unshare-pid` + fresh `/proc` (which silently disabled bwrap on k3d — "can't mount /proc") is now **opt-in** via `AIFACTORY_AGENT_SANDBOX_PIDNS`, and the default keeps the host PID namespace with a read-only `/proc` while still binding the worktree read-write and everything else read-only. Enabled by default in the chart (`sandbox.agent.mode: "fs"` → `AIFACTORY_AGENT_SANDBOX`); pure passthrough if bwrap is absent. The two previously-skipped sandbox-escape corpus tests (write-outside-worktree, read-host-secret) are now live assertions — proven rejecting both inside the live k3d pod and in CI (CI installs `bubblewrap` and relaxes Ubuntu 24.04's unprivileged-userns AppArmor restriction so the tests exercise a real boundary). The command hook + env-scrub + egress policy remain as defense-in-depth, not the perimeter. Closes the `bypassPermissions`-as-sole-control finding (H1).
- **Rewrite mode for language migrations (RFC-0010, Factory#105).** When the signed contract carries `change_mode == "migration"`, AIFactory generates in the **target** language against the legacy source as a read-only reference oracle instead of editing it in place. `core/migration_mapper.py`: `resolve_generation_language()` (target wins over repo detection), `mount_oracle()` (copies the legacy source read-only under `.aifactory/oracle/`, excludes `.git`/`.aifactory`), `scaffold_target()` (coexisting target crate/dir + per-module stubs + a protocol-conformant `parity_harness` stub TFactory's equivalence lane invokes), `module_briefs()` (per-module source→target briefs carrying the legacy source), and `prepare_migration_workspace()` which also drops a `MIGRATION_BRIEF.md` at the worktree root (rewrite rules + source→target map) so the coder generates the new language and never edits the oracle. Wired into `cli/build_commands.py` after worktree setup; no-op + never fatal for non-migration builds.
- **In-cluster ephemeral verification sandbox with worktree co-mount (#591, #592, #594; RFC-0005/0006).** Trailing build gates (lint/test/build) can now run in a per-task **ephemeral container** instead of the host. `agents/gate_runner.py` routes gates via `_select_runner()` to one of three backends — host subprocess (default), a vendored podman/docker `factory-sandbox` (`core/factory_sandbox.py`), or an in-cluster **Kubernetes Job** (`core/kube_sandbox.py`) — selected by `AIFACTORY_SANDBOX_GATES` (default off), `AIFACTORY_SANDBOX_BACKEND` (`docker`|`kubejob`), and `AIFACTORY_SANDBOX_IMAGE`. The kubejob backend exists because the AIFactory pod has no container runtime: each gate runs as a one-shot Job (`backoffLimit: 0`, `ttlSecondsAfterFinished: 120`, `restartPolicy: Never`, `automountServiceAccountToken: false`, `ghcr-pull`, CPU/mem limits) under a least-privilege `aifactory-sandbox` ServiceAccount + Role (create/get/list/watch/delete jobs; read pod logs). The Job **co-mounts the task worktree** at `/work` via the `aifactory-data` PVC `subPath`, derived by stripping the data root (`AIFACTORY_DATA_ROOT`, default `/home/nonroot/.aifactory`; PVC override `AIFACTORY_SANDBOX_REPO_PVC`, default `aifactory-data`) from the gate cwd — so code-reading gates run against real files, not just toolchain checks; a cwd outside the data root falls back to a toolchain-only Job rather than mounting the wrong path. Validated live: a gate Job ran `go test -v ./...` green against a real co-mounted worktree, then self-GC'd. **Opt-in/default-off** — no behavior change unless the flags are set. Honest caveats: the kubejob backend takes **one** toolchain image per call (no per-language multiplexing yet), reports a synthetic 0/1 rather than the container's real exit code, and the PVC co-mount relies on a single-node / `local-path` cluster.
- **Multi-language build toolchains in the coder sandbox (#586, #587).** The coder runs in the AIFactory image but it shipped only `g++`/Python/Node, so specs in Rust/Go/Java/CMake could be written but not built or tested (`cannot execute cargo`). The `Dockerfile` now `apk add`s `go-1.25`, `rust-1.90`, `maven-3.9`, `openjdk-21-default-jdk` (the JDK with `javac`, not the runtime-only `-default-jvm`), `cmake`, and `build-base`, sets `JAVA_HOME`/`PATH`, and runs a fail-fast build-time verification (`go version && cargo --version && mvn -v && javac -version && cmake --version && g++ --version`) so a bad PATH fails the build instead of the agent at runtime. Image grows ~1.5 GB.
- **Planner honors the spec's language over the repo's (#585).** A new `PHASE 0.0` rule in `prompts/planner.md` derives the target language/stack from the spec (acceptance-criteria build/test commands like `cargo test` / `mvn test` / `ctest` are authoritative); it matches the repo's conventions but never its language. On a language mismatch it scaffolds a self-contained sub-project in the spec's language (own manifest + explicit `files_to_create`) or HALTs with a `LANGUAGE CONFLICT` blocker — closing the silent failure where a Rust/Java/C++ spec dropped into a Go repo produced Go and was marked complete. The coder prompt (`prompts/coder_story_enhanced.md`) mirrors the guard.
- **Per-worker billing mode on the usage block (#96).** Each worker's provider is classified into a billing mode — `api` / `cloud` (metered, real dollars) or `subscription` / `local` (no dollar spend; `cost_usd` is notional/zero) — inferred zero-config from how the run is authenticated (provider + API-key env presence + Ollama endpoint). Carried on `usage.workers[].billing_mode` and `usage.by_provider{}.billing_mode` (with a `duration_ms` rollup). This lets CFactory show real cost only for metered work and tokens + time for subscription/local, instead of a misleading notional dollar figure. New `services/billing.py` is pure and unit-tested; additive — `additionalProperties: true` validates the field.
- **Subtask graph + timing fields on the task-detail API (#577).** The subtasks in `GET /api/tasks/{id}` now expose `depends_on` (dependency edges), `service`, `started_at`, and `completed_at`. These were already tracked on the internal `implementation_plan` subtask but were dropped at the API boundary; they are now serialized so CFactory can render the live code-stage execution diagram. Additive and optional — plans without them serialize as `[]` / `null` and the diagram degrades gracefully.
- **RFC-0001a evidence gate on the completion event (#575).** A build may only claim a success status (`completed`/`passed`/`verified`/`succeeded`) if it carries proof it ran. A build event with `usage.total_tokens` at 0 is downgraded to `failed` with `halt_reason: "no_evidence: build emitted 0 tokens (did not run)"`, and the event gains an `evidence{proof_kind, total_tokens, cost_usd}` block. This closes the silent-failure mode where an expired provider credential produced a stub plan that finished in seconds and was historically reported green. Scoped to build events that carry usage; never touches the legitimate `failed` path or non-build events.
- **Evidence / red-flags block in the coder and qa_fixer prompts (#576).** Both agent prompts gained a "Red flags — STOP, do not claim success" section calling out the silent-failure modes that have shipped dead builds as green: reporting a phase complete with no real change, a failed tool/credential (e.g. `401`), every generated test failing identically, or skipping a step because it "probably works". The closing rule — "Evidence ends the task" — requires the diff plus passing checks over it before the work is considered done.
- **Per-worker observability for parallel builds (#45 P1).** Parallel multi-provider builds already existed; this adds the instrumentation. `token_usage.json` now carries a per-worker `workers` map (input/output tokens, cost, duration per worker) with the scalar aggregate preserved unchanged, and the completion event grows to **v1.3** with an additive `usage.workers[]` / `usage.by_provider` / `usage.by_model` block (#566). The web-server emits OpenTelemetry metrics — `gen_ai.input_tokens`, `gen_ai.output_tokens`, `gen_ai.cost_usd`, `worker.duration_ms` — tagged `{provider, model, phase}` with bounded cardinality (never `task_id`), a no-op when OTel is disabled; the completion-event `traceparent` was fixed to link to the real active span (#567). Live `phase:"worker"` sub-events fire as each worker finishes (#568) and throttled (~10s) `phase:"worker_progress"` heartbeats keep long workers visibly ticking (#570). A soft, **observe-only** budget alert adds `usage.budget{limit,spent,exceeded}` and a `budget.exceeded` OTel counter — it reports but **never aborts a build** (#569). Emitted from the web-server because agent subprocesses deliberately don't export.
- **Auth hardening (#558).** Startup CORS guard refuses a wildcard origin combined with credentials; the WebSocket terminal token is now accepted via the `Authorization` header (query-param still works but logs a deprecation warning); the legacy wildcard `API_TOKEN` now emits a loud deprecation warning (scoped `acw_` keys are the replacement).
- **Actions security pass + CI gates (#557, for #553/#554).** Fixed a GitHub Actions script-injection — an untrusted issue title is now bound through `env:` instead of interpolated into a shell step — and hardened `copilot-pr-review.yml`: the spoofable `[bot]`-suffix actor trust (the CVE-2025-66032 pattern) is replaced with an `author_association` membership gate, and `--allow-all-tools` is removed from the path that runs over untrusted PR content. Added non-blocking frontend `vitest` and `mypy` jobs with broadened triggers (report first, promote to required once the signal is clean).
- **`routes/tasks.py` decomposed (#556).** Reduced from 5,346 LOC to ~4,000 by extracting cohesive sub-routers — worktree tools (#559), plan-approval (#560), PR-creation (#563), inbox (#565) — with backward-compatible re-exports and byte-identical routes (no behavior change).
- Mission Control — a full-page three-pane task workspace (plan & subtasks · live activity + embedded Live Console · output tabs for preview / files / review), opened from the task-detail header (⤢). Reuses the existing task-detail data layer; collapses back to the modal; pane sizes persist (#311).
- Live app **Preview** pane in Mission Control — iframe preview with an address bar and one-click dev-server port presets (#311).
- Portal UX pass: skeleton loaders on the Kanban board and logs, a live progress timeline with elapsed timer + animated working state, a theme-aware terminal that follows light/dark + Gruvbox/shadcn, a "waiting for you" beacon on tasks in human review, and animated streaming log entries (#311).
- `APP_RMUX_ENABLED` web-server setting to enable the rmux Live Agent Console for local dev (honored alongside the `AIFACTORY_RMUX_ENABLED` process env var) (#311).
- Multi-agent **Live Console grid** at `/console/:projectId` — every active agent's console for a project streamed at once in a responsive grid (live "N active" count, per-tile fullscreen link), the multi-agent counterpart to the single `/console/:projectId/:specId` page. Reachable via "All consoles" on the single console header and an "All consoles ↗" badge in the task detail (#314).

### Fixed

- **Successful parallel builds no longer falsely reported `failed` (#588).** After each subtask merged, `mark_complete` loaded the plan from the worktree `spec_dir/implementation_plan.json` and swallowed any exception — so when that worktree path held no plan, completion was silently lost, the canonical plan stayed at 0 completed (observed: 7 subtasks / 0 done with passing `go test`/`cargo test`), the finalize step saw an empty plan ("No implementation subtasks yet"), and the coding agent exited non-zero → `final_status=failed`. Extracted `record_subtask_completion()` (`agents/utils.py`) which falls back to the canonical source plan and returns False (logged, not swallowed) when no plan is found. 4 new unit tests; 24 existing parallel tests green.
- **Pin `fastapi==0.136.3` / `starlette==1.3.1` (#584).** An image rebuild pulled `fastapi 0.137.0` (unpinned at `>=0.109.0`), which broke route introspection — `prometheus-fastapi-instrumentator.get_route_name()` hit an `_IncludedRouter` with no `.path` and 500'd every `/api/*` route (only `/api/health` survived), taking down the cockpit's polling and the PARR conductor. Same regression + pin TFactory shipped.
- **`blocked` subtask status no longer 500s the task list (#583).** A coder can mark a subtask `blocked`; the `Subtask.status` Literal only allowed `pending/in_progress/completed/failed`, so one blocked subtask raised a `ValidationError` in `load_spec_metadata` and 500'd the entire `GET /api/projects/{pid}/tasks` list — blinding the cockpit for every task. Added `blocked` to the Literal.
- Defined several portal CSS classes (`task-running-pulse`, `column-*` accents, `column-count-badge`, `drop-zone-highlight`, `progress-working`) that were referenced by components but never defined, so the intended card pulses, column accents, and progress animation now render (#311).
- Terminal and scrollbars no longer hardcode a dark palette; both follow the active theme (#311).
- rmux Live Agent Console now actually streams. Two bugs blocked it: (1) the pane FIFO defaulted to `/var/run/aifactory/panes`, which isn't writable on non-container hosts — it now resolves a writable default (`AIFACTORY_RMUX_PANES_DIR` → data dir `panes/`); (2) the agent already runs under agent_service's PTY, so rmux re-spawning it would double-run the agent — the integration now registers a FIFO-only "passive" session and tees the agent's existing stdout/stderr into it (`feed_if_enabled`), which the WS bridge streams read-only. Attach/send-keys remains for true rmux sessions.
- Create New Task dialog used a hardcoded blue (`bg-[hsl(204,80%,16%)]`) that clashed with the active theme; switched to the `bg-card` token (#312).
- Shared `/console/...` deep links bounced to the board on a cold load: routing fired before the async auth check resolved (`isAuthenticated=false` → `/login` → `/`). Routing now waits for the first auth check, so single and grid console links survive a cold load. The "Copy console URL" badge's hardcoded slate colors were also moved to the `info` theme token (#314).

### Documentation

- New concept page for the Mission Control workspace; rmux Live Console docs updated with the `APP_RMUX_ENABLED` setting; roadmap "Recently shipped" updated (#311).

## 3.6.26 - 2026-06-11

### Added

- **Opt-in direct-API-key auth via `AIFACTORY_ALLOW_API_KEY`.** AIFactory is OAuth-only by default (Claude subscription): any `ANTHROPIC_API_KEY` in the environment is scrubbed from agents so it can never silently bill the Anthropic API. Operators whose intended billing model *is* a direct API key (no subscription) now set `AIFACTORY_ALLOW_API_KEY=1` — then `ANTHROPIC_API_KEY` is accepted as an auth token (after OAuth), passed through to agents, and no longer scrubbed. Default off preserves the billing-safe behavior; the flag is the single switch (`core.auth.api_key_auth_enabled()`) honored by token resolution, the agent env scrub, and the SDK passthrough.

## 3.6.25 - 2026-06-11

### Fixed

- Trusted-plan tasks now carry their signed Task Contract to TFactory so it tests the **declared** ACs instead of inferring (#71 Phase 3). `ingest_trusted_plan` installed the contract as `implementation_plan.json`, but the executor rewrites that file into AIFactory's runtime format during the build (adding `planStatus`/`status`/`reviewReason`, dropping the contract's `tfactory`/`contract_version`/`approval` blocks) — so by the time the AIFactory→TFactory handoff fires on completion, the RFC-0002 metadata (incl. the `tfactory` test profile: lanes/frameworks/`ac_to_code_map`) was gone and `load_task_contract` returned `{}`. Fix: ingest now stashes the full signed contract in the build-safe `context/task_contract.json`, and `tfactory_client.load_task_contract` reads that first (falling back to `implementation_plan.json` for older specs). Verified end-to-end: a contract-carrying handoff makes TFactory persist the contract and the planner emit a test plan matching the declared profile (e.g. a `browser`/`playwright` lane that inference would never produce for an API service).

## 3.6.24 - 2026-06-10

### Fixed

- Sequential auto-merges no longer dead-end on a stale branch (#71): when an earlier auto-merge advances `main`, a later PR is "behind" and `gh pr merge` fails. `merge_pr` now runs `gh pr update-branch` once and retries — resolving the common case where tasks touch different files. A true line-level conflict (update-branch fails) is still left for a human; never force-merged.

## 3.6.23 - 2026-06-10

### Fixed

- Auto-feedback loop race (#71 Phase B): the fix loop ran the QA-fixer fire-and-forget (`apply_correction` → `_default_fixer` schedules a background task and returns), so it pushed + re-reviewed the **un-fixed** code and re-read the stale `changes_requested` verdict. `_fix_fn` now runs the fixer **to completion** (awaits `_run_fixer_bg` via a `fixer_fn`) before pushing, and waits for the re-review's `reviewedAt` to advance before returning so the loop reads the fresh verdict. Push failure fails the cycle.

## 3.6.22 - 2026-06-10

### Added

- PR-endgame **auto-feedback loop** (#71 Phase B): when the pre-merge reviewer requests changes, the findings are routed to the QA-fixer, the fix is pushed to the PR branch, and the PR is re-reviewed — bounded (≤2 cycles), merging only once it passes; after the budget it hands to a human (`needs_human_after_fixes`). Also verified the `aifactory` reviewer **live** (no Copilot credits — engine verdict `ready_to_merge`) and aligned `verdict_from_review_result` to the engine's `MergeVerdict` vocabulary (`ready_to_merge`⇒approve; `merge_with_changes`/`needs_revision`/`blocked`⇒changes; non-empty `blockers`⇒changes). 25 tests.

## 3.6.21 - 2026-06-10

### Added

- The pre-merge reviewer is now **configurable** (`AIFACTORY_PR_REVIEWER` = `aifactory` | `copilot` | `any`, project setting + env, default `aifactory`) so the merge gate no longer depends on GitHub Copilot **code review** credits (#71 Phase A). With `aifactory`, AIFactory's own review engine reviews the PR with the project's provider (Claude/Ollama) and the merge is gated on **its verdict** (read from `review_{pr}.json`) — GitHub forbids self-approving the PR AIFactory opened, so the engine verdict is the gate, not a GitHub review event. A "Pre-merge reviewer" selector is in Project Settings → General. `copilot`/`any` modes keep gating on GitHub review state. On changes-requested the PR is human-stopped (the auto-feedback fix loop is the next increment).

## 3.6.20 - 2026-06-10

### Added

- PR endgame is now toggleable **per project from the Settings UI** (Project Settings → General → *Auto-open a PR* / *Auto-merge after Copilot approves*) — persisted to the project's `.aifactory/.env` as `AIFACTORY_AUTO_PR`/`AIFACTORY_AUTO_MERGE`; the per-project setting wins over the global env default (#71). `pr_endgame` resolves the flags per-project (the completion hook runs in the web-server process, so it reads the project's `.env`, not just `os.environ`).

### Changed

- Auto-merge now **requires GitHub Copilot's review**: it merges only after Copilot posts an `APPROVED` review (`require_copilot` default). Copilot `CHANGES_REQUESTED`, any reviewer's changes-requested, or no-Copilot-review-yet → human-stop (PR left open); a human-only approval does not satisfy the gate. `read_review_verdict` is now Copilot-aware (`ReviewState`). Copilot's findings are never bypassed.

## 3.6.19 - 2026-06-10

### Documentation

- Added `guides/pr-endgame.md` documenting the PR-endgame feature (#71 Phase 4): the `AIFACTORY_AUTO_PR` / `AIFACTORY_AUTO_MERGE` opt-in flags (default OFF), the create-PR → Copilot-review → merge → re-test flow, the human-stop safety properties, prerequisites, the known limitation (GitHub Copilot *code review* must be enabled on the repo for the review→auto-merge leg to run), and the single-replica deploy-downtime note.

## 3.6.18 - 2026-06-10

### Fixed

- Completion side-effects (TFactory auto-handoff #496, PR endgame #71 Phase 4) now fire on `COMPLETED` regardless of `emit_events`. They were gated on `if emit_events and phase_enum == COMPLETED`, but the real terminal path (`_monitor_process`) calls `_update_plan_status(emit_events=False)` (Issue #14 suppresses WS double-emission, not side-effects) — so **neither ever fired on a real completion** (no task had ever written `tfactory_handoff.json` or a PR-endgame marker). Now gated on `COMPLETED` only, wrapped in a fire-once `.terminal_side_effects_done` marker so the two completion call paths can't double-fire (no duplicate PRs/handoffs).

## 3.6.17 - 2026-06-10

### Fixed

- PR endgame: `create_pr` now runs `gh auth setup-git` before pushing (#71 Phase 4). In the deployed pod a raw `git push` failed with "could not read Username for https://github.com" despite gh being authenticated via `GITHUB_TOKEN`, so an auto-PR never opened. Configuring gh as git's credential helper (idempotent, best-effort) fixes the push.

## 3.6.16 - 2026-06-10

### Fixed

- `copy_spec_to_worktree` is now idempotent — a resume/concurrent `setup_workspace` no longer crashes the build with `FileExistsError` right after worktree creation (#71 follow-up). It guarded with `exists()`+`rmtree` but then called `shutil.copytree` without `dirs_exist_ok`, so when the target spec dir reappeared between the check and the copy, `copytree`'s `makedirs` raised and the trusted-plan build exited 1 before any code was written. The Phase 0 `spec.md` fix unmasked this (trusted tasks now reach `setup_workspace` instead of dying at `find_spec`). Fixed with `dirs_exist_ok=True`.

## 3.6.15 - 2026-06-10

### Added

- PR endgame: on a clean build, auto-open a PR → request a Copilot review → merge on approval → re-test (#71 Phase 4). The new `server/services/pr_endgame.py` orchestrates the finish of the closed PARR loop: when `AIFACTORY_AUTO_PR` is set, a `COMPLETED` build opens a PR from the worktree branch, requests a GitHub Copilot review, and watches (bounded) for the verdict; on `APPROVED` and only when `AIFACTORY_AUTO_MERGE` is set, it merges and re-runs TFactory against the result. `CHANGES_REQUESTED`, a review timeout, or a merge conflict is a **human-stop** — the PR is left open, nothing is force-merged. Both flags default OFF (inert until enabled). Every git/gh call is behind an injectable runner (16 unit tests, no network). Wired into the agent_service completion hook (best-effort, never blocks completion).

## 3.6.14 - 2026-06-10

### Changed

- AIFactory→TFactory handoff now carries the signed Task Contract so TFactory tests the DECLARED acceptance criteria instead of inferring (#71 Phase 3). The auto-handoff sent only `{project_id, spec_id, spec_text}` to `/api/specs/ingest`, discarding PFactory's `tfactory` block (lanes/frameworks/`ac_to_code_map`). `build_ingest_payload` now attaches the full contract (the installed `implementation_plan.json`) as `contract` when it carries RFC-0002 markers; TFactory persists it to `context/task_contract.json` and uses it as the authoritative test profile. Create-and-run plans (no markers) attach nothing → TFactory still infers (backward compatible). Requires the paired TFactory change (≥ v0.9.2).

## 3.6.13 - 2026-06-10

### Fixed

- Trusted-plan ingest now synthesizes `spec.md` so the build can actually code (#483). A signed plan ingested via `/api/tasks/from-plan` installed `implementation_plan.json` and marked the review approved, but never wrote `spec.md` — and the executor's spec resolution (`cli.utils.find_spec`) plus `validate_environment` both require it. So `run.py` couldn't find the spec, dumped the AVAILABLE SPECS banner, marked planning "failed", and coding never started (the plan installed but never coded — observed on PARR task 009). `ingest_trusted_plan` now renders a minimal `spec.md` from the contract (feature, acceptance criteria, phase/subtask outline); `implementation_plan.json` remains authoritative. This completes the trusted-plan keystone end-to-end.

## 3.6.12 - 2026-06-10

### Fixed

- Trusted-plan handoff: per-subtask file footprints are now OPTIONAL (#517). AIFactory's `from-plan` completeness check hard-required `files_to_create`/`files_to_modify`, which PFactory can't know pre-code — so every signed PFactory contract was rejected and silently fell back to full re-planning, discarding the contract (incl. the TFactory test plan). Footprints present → parallel waves; absent → serial. This is what lets PFactory actually save AIFactory planning time.

## 3.6.11 - 2026-06-10

### Fixed

- AIFactory→TFactory auto-handoff now works end-to-end (#517). Beyond the endpoint/auth/project-resolution fixes, `build_ingest_payload` now normalizes acceptance criteria into a parseable `## Acceptance Criteria` section (from requirements / the spec's Success-Criteria bullets), so TFactory's spec parser no longer 400s. With the paired TFactory fix (ingest resolves the project by id-or-name), a completed AIFactory task hands off to TFactory and creates a test task.

## 3.6.10 - 2026-06-10

### Added

- The kanban board now **auto-surfaces newly-started tasks** without a manual browser reload. A task created outside the tab — via the API or a PFactory→AIFactory handoff — previously didn't appear until you reloaded (the WS `task:*` handler only updated existing cards). The `/ws/events` handler now refetches the selected project's tasks when a `task:*` event references a task not yet in the store (scoped to the selected project; fires once per new task) (#516).

### Fixed

- API Tokens settings: revoke now uses an in-app confirm dialog instead of the native `window.confirm`, and the token list shows last-used (#479).

## 3.6.9 - 2026-06-09

### Fixed

- Agent bash no longer breaks under the OS sandbox on k3d/Kind. v3.6.8 installed `bubblewrap`, but the SDK's bwrap sandbox **cannot mount `/proc`** when the node is itself a container (k3d/Kind) — even with `CAP_SYS_ADMIN` / `procMount=Unmasked` — so every agent `Bash` command failed (`bwrap: Can't mount proc … Operation not permitted`). The bash sandbox is now gated behind **`AIFACTORY_BASH_SANDBOX`** (default `true`, preserving behaviour where bwrap works). Set it `false` on runtimes that can't host bwrap: bash works and the "WITHOUT sandboxing" warning is gone — isolation rests on the K8s pod boundary (non-root, zero-caps, workspace-restricted FS) + the command allowlist until a gVisor-capable runtime lands. Tracked as the real syscall-sandbox fix on #363.

## 3.6.8 - 2026-06-09

### Security

- Agent command sandbox now actually engages. The Chainguard runtime image omitted `bubblewrap` (`bwrap`) and `socat`, so the Claude Agent SDK logged *"Sandbox disabled: … bubblewrap (bwrap) not installed"* and ran agent bash commands with **no** filesystem/network enforcement — unacceptable for enterprise deployments. Both are now installed in the runtime `apk` layer. Verified on the cluster: the node allows unprivileged user namespaces, so `bwrap` creates a real sandbox (not just silencing the warning) (#363).

## 3.6.7 - 2026-06-09

### Added

- **"Send to TFactory for testing when done"** toggle in the New Task wizard — the UI last-mile for #496. Ticking it sets `auto_handover_tfactory`, which bridges through `projects.py` → `task_metadata.json` so the backend hands the finished build to TFactory on success. Best-effort; no-op unless `TFACTORY_BASE_URL` is set (#503).

### Fixed

- Complexity assessor no longer under-classifies multi-file features. A multi-endpoint / multi-layer feature (models + routes + wiring + tests) was collapsing to BMad Level 1 / Quick Flow — so the BMad story-planner never engaged — because a low-level keyword like "add" matched first. An *additive* structural floor now raises the level (never lowers it) on strong breadth: ≥2 HTTP endpoints, ≥4 architectural layers (or ≥3 with an endpoint), or ≥5 requirement deliverables / ≥2 services → Standard; ≥3 services / very broad surface → Complex. Requirements (acceptance criteria, services) are threaded into BMad detection, and a calibration test set guards against trivial-task regressions (#504).

### Changed

- Pre-commit pytest gate no longer requires `--no-verify`: `gvisor_live` live-cluster smoke tests are skipped unless explicitly selected (`-m gvisor_live` / `GVISOR_LIVE=1`), the suite defaults `APP_DISABLE_AUTH=true` to match CI (route tests no longer 401), and the worktree tests that shell out to `git worktree` are excluded from the fast gate (they run in full CI) (#508).

## 3.6.6 - 2026-06-09

### Added

- Opt-in **auto-handover to TFactory** for testing: a task created with `auto_handover_tfactory` hands its finished build (spec + requirements + PFactory/Task-Contract meta + mutation-ledger evidence) to TFactory's `/api/handoff` on successful completion. Best-effort, never blocks completion; no-op unless opted in and `TFACTORY_BASE_URL` is set. `StartTaskRequest.auto_handover_tfactory` flag + completion hook (#496, #501).

## 3.6.5 - 2026-06-09

### Fixed

- Spec creation now surfaces a provider **authentication failure** (e.g. an expired Claude OAuth token → 401) with an actionable "re-provision the credential (`claude setup-token`)" error, instead of `MAX_RETRIES` silent retries that collapsed into a generic "Agent did not create spec.md" (#483).
- `--merge` no longer aborts with a bogus "Merge conflict" when the build touched `.gitignore`: `merge_worktree` stashes uncommitted base-tree changes (the worktree's artifact `.gitignore`) before checkout+merge — dropped on success, restored on failure (#485).

### Added

- The main REST API now authenticates per-user **`acw_` API keys** (minted in Settings → API Keys), not just JWT + the legacy token — so a personal token works for direct programmatic access as well as the MCP proxy path (#479).

## 3.6.4 - 2026-06-09

### Fixed

- stdio-MCP / `/handover` `task_create_and_run` (write-path) no longer 500s: the proxy built a `StartTaskRequest`, but the handler takes `CreateAndRunRequest` (adds `provenance`, #332) and reads `request.provenance` → `AttributeError`. The proxy now passes `CreateAndRunRequest`, completing the handover end-to-end fix (with #488/#490 for the read-path) (#494).
- stdio-MCP `task_get_logs` no longer 500s: the proxy forwarded a `tail=` argument that `get_task_logs` doesn't accept (`TypeError`). `tail` is accepted for client compatibility but no longer forwarded (#494).

## 3.6.3 - 2026-06-09

### Fixed

- stdio-MCP / `/handover` `project_list` now returns the full project list. #488 stopped the 500 but, for the M2M acw/legacy principal, the org-scoped `list_projects` returned an empty list — so handover still found no project. The proxy now returns all registered projects (M2M service-principal behaviour) (#490).
- Antigravity/Gemini tasks no longer fail with `ModelNotFoundError: models/antigravity`: the bare provider-selector `antigravity` was passed literally as `--model antigravity` (not a real Gemini model) → CLI exit 1 → build failed with no completed subtask. Bare selectors now resolve to a real model; an explicit empty model still omits `--model` (#491, #492).

### Changed

- Antigravity/Gemini default model bumped to **`gemini-3.5-flash`** (newest validated on the CLI; `gemini-3.5-pro` not yet available) (#492).

## 3.6.2 - 2026-06-09

### Fixed

- Autonomous tasks no longer hang at 0% in "planning": when a build couldn't find the requested spec, the CLI dropped into an interactive `input()` prompt that blocks forever in a headless run (no TTY, stdin never EOFs). It now detects a non-interactive context and fails fast (#482).
- Default-org seeding is idempotent on the `organizations.slug` UNIQUE constraint — startup no longer crashes with `IntegrityError` when a "default"-slug org already exists under a different id (#484).
- The plan-based allowlist auto-grant now reads the simple/quick-spec plan's `verification.run` command, so a from-scratch build's toolchain (e.g. `go`) is granted and its verification actually runs instead of being blocked (#486).
- stdio-MCP / `/handover` `project_list` no longer returns HTTP 500: the proxy now forwards `request` + `db` to `list_projects` (required since org-scoped visibility), unblocking the handover project-lookup step (#488).

### Added

- Operator override for the command allowlist via `AIFACTORY_EXTRA_ALLOWED_COMMANDS` (comma/whitespace separated), merged into the enforced allowlist — backend hook for a Settings "additional allowed commands" field (#487).

## 3.6.1 - 2026-06-09

### Fixed

- SPA history-fallback so portal deep-links resolve instead of 404. The static mount served `index.html` only for `/`; any client-side route (e.g. `/console/<project_id>/<spec_id>`) returned `{"detail":"Not Found"}` on a deep-link or hard refresh because `StaticFiles` has no file at that path. `SPAStaticFiles.get_response` now catches the 404 and serves `index.html` for genuine SPA navigations (a GET whose final path segment has no file extension); real missing assets (`/assets/*.js`) keep their 404 and API routes are unaffected. This is the backend complement to the #314 cold-load routing fix (#480).

### Changed

- AIFactory MCP server + `/handover` skill now point at the deployment (`https://aifactory.freundcloud.org.uk`) instead of `localhost:3101`; token sourced from `~/.aifactory/.token-deployed`. The handover skill's track URL was corrected from the non-existent `/tasks/<id>` route to the real `/console/<project_id>/<task_id>`, with the board URL as a fallback (#480).

## 3.6.0 - 2026-06-08

### Added

- **Act-loop reliability hardening** (Hermes-inspired, all flag-gated default-off):
  - Anti-loop / no-progress guardrail — a tool-call-signature controller (repeated-exact-failure → block, same-tool-failure → halt, idempotent-no-progress → block) wired via PreToolUse/PostToolUse hooks; the coder and QA loops break/escalate early on halt and the typed reason rides into the RFC-0001 completion event (`halt_reason`). `AIFACTORY_ACT_GUARDRAIL` (#474).
  - Budgeted context summary at the SDK `PreCompact` boundary — a deterministic structured 9-section "active task" summary persisted for post-compaction re-anchor, with token budgeting, an anti-thrash guard, and a deterministic fallback. `AIFACTORY_CONTEXT_SUMMARY` (#475).
  - Checkpoint-before-mutation + per-turn mutation ledger — a cheap git checkpoint before each Write/Edit/Bash, a `.aifactory/mutations.jsonl` ledger, turn-end claimed-vs-actual verification, rollback, and the ledger carried into the TFactory handoff as evidence. `AIFACTORY_MUTATION_LEDGER` (#476).

## 3.5.1 - 2026-06-08

### Added

- **Reliable completion-event delivery** (epic #468): additive RFC-0001/CloudEvents envelope upgrade — per-event `id` (idempotency), CloudEvents-core fields (`specversion`/`source`/`type`/`time`) and W3C `traceparent`; a transactional outbox + retrying relay for at-least-once delivery (behind `AIFACTORY_COMPLETION_OUTBOX`); and typed handback triage validation + an assertion-pinning guard before the QA fixer (#465, #466, #467).
- Running server version shown on the login screen (#470).

### Notes

- Ships as 3.5.1 because the 3.5.0 release build failed its CHANGELOG gate before tagging; 3.5.0 was never published.

## 3.4.3 - 2026-06-07

### Added

- GitHub Agentic Integration (#456): GitHub Models as a first-class provider (`github-models/<publisher>/<model>` model strings, zero-cost inference via `GITHUB_TOKEN`); Copilot cloud agent dispatch (`copilot:delegate` label routes a task to `copilot-swe-agent[bot]`, polls for PR, transitions status to `copilot_running` / `copilot_pr_opened`); AIFactory MCP server (`POST /mcp`, 6 tools, Bearer auth) so the Copilot agent can read specs/plans and write discoveries; three GitHub Actions workflows (`aifactory-task.yml`, `copilot-pr-review.yml`, `pr-review.yml`); frontend GitHub Models picker in the agent profile selector and Copilot dispatch toggle in the task creation wizard.

### Fixed

- Parallel wave subtasks using non-Claude providers (antigravity, copilot, opencode, ollama) now surface the real provider error in the portal instead of a hardcoded `"agent session error"` placeholder, and write an error entry to the canonical task log (child-worktree logs were never synced back, leaving the portal with zero entries) (#455).

## 3.4.2 - 2026-06-02

### Fixed

- Release pipeline now publishes again: the multi-arch container image build failed on the `linux/arm64` leg (the frontend `vite build` dies under QEMU emulation), which blocked image/SBOM publishing for v3.4.0 and v3.4.1. The release image is built `linux/amd64`-only for now; native arm64 builds will be restored via a dedicated runner.

## 3.4.1 - 2026-06-02

### Fixed

- Worktree management now heals a stray `core.bare=true` on the primary checkout (self-heal on `WorktreeManager` init + per-invocation guard), so a bare-marked repo no longer breaks worktree creation, status checks, and host-side git.
- Project-context state reconciled on load: the kanban board, sidebar, and project dropdown no longer diverge when the persisted active tab and last-selected project disagree (the dropdown could previously get stuck on the wrong project).

## 3.4.0 - 2026-06-02

### Added

- Inter-agent inbox messaging with between-turn delivery, plus `#task` / `@agent` mention parsing and inbox routing.
- Solo mode — a single self-directed agent that writes and works its own plan (token-saving for small jobs; default off).
- Per-task observability panels in the task detail (token usage by category, live CPU/RAM, send-to-agent box) and per-category token monitoring with post-compact context recovery.
- OpenCode CLI runtime provider; Antigravity CLI provider (renamed from Gemini) with portal-driven install/update.
- Rate-limit auto-resume after cooldown; ports-and-adapters Feature Architecture Standard enforced by lint.

### Fixed

- Control-plane / task state isolated from agent worktree sync (no longer clobbered by builds).
- Peer-review obligations enforced with delivery proof + strict review cycles.
- Codex builds on ChatGPT-account logins via an account-default model (no forced `--model`).
- openai-compatible Bedrock/Azure/Vertex routing through the LiteLLM gateway (the agentic provider now honors the gateway + auth).
- All-failed builds now surface as failed instead of being masked as `human_review`/"completed".
- Token usage `totalTokens` emitted and the token panel aligned to the API response.

### Security

- `.envrc` untracked and gitignored so local API keys can't be committed.

## 3.3.0 - 2026-05-30

### Documentation

- Themed the documentation site to match the skill_pool terminal aesthetic (phosphor green on black, JetBrains Mono, CRT scanlines).
- Repositioned the docs site on the open-source, self-hostable, auditable message — new tagline, hero, feature cards, intro, and a new "Why AIFactory" page; roadmap "Direction" preamble; GTM strategy memo under `docs/plans/`.
- Enabled the built-in Docusaurus blog at `/blog` (RSS/Atom feeds, tags, reading time) with an authors file and the first post, "Why we can't use Cursor at a bank".
- Added an additive retro CRT layer (a sweeping refresh beam + scanline flicker) on the terminal theme; both disabled under `prefers-reduced-motion`.

### Added — GCP MCP catalog entry (#168, Epic #100)

- **GCP catalog entry (`transport="http"`)** — closes the last gap in the default MCP server catalog (Epic #100). Google Cloud AI Companion MCP went GA in March 2026 and uses a remote-first HTTP transport rather than a local subprocess. The entry is auto-enabled when a project has GCP markers (`gcp/`, `app.yaml`, `cloudbuild.yaml`) and `GOOGLE_APPLICATION_CREDENTIALS` is set. See `apps/backend/agents/tools_pkg/mcp_catalog.py`.
- **HTTP transport in `MCPCatalogEntry`** — the dataclass now supports `transport="http"` with `http_endpoint`. `build_server_config()` routes to `_build_http_config()` for HTTP entries, producing `{"type": "http", "url": "..."}` (the shape the Claude Agent SDK's HTTP MCP client expects). V1/V1.5 stdio entries are byte-for-byte unchanged.
- **`GCP_MCP_ENDPOINT` env override** — the default GA endpoint (`https://cloudaicompanion.googleapis.com/v1/extensions/default/mcp`) is overrideable at call time via `GCP_MCP_ENDPOINT`. Useful for VPC Service Controls perimeters, staging projects, and future GCP MCP servers (BigQuery, Cloud Run, etc.).
- **Helm slot `mcpCredentials.gcp`** — new sub-block under `mcpCredentials` with `secretName` (GCP-dedicated Secret, overrides the shared `secretName` for the SA JSON mount) and `endpointOverride` (wires `GCP_MCP_ENDPOINT` into the pod). The existing `mcpCredentials.providers.gcp` file mount + env var is unchanged; the new block is additive.
- **Docs** — GCP section added to `docs/docs/concepts/mcp-credentials.md` covering Workload Identity (preferred on GKE), service-account JSON setup, endpoint override, and troubleshooting.
- **Tests** — `tests/test_mcp_catalog_gcp.py` (25 unit tests for catalog shape, marker detection, endpoint override, HTTP config shape, backward-compat) and `tests/helm/test_mcp_credentials_gcp.py` (8 Helm acceptance tests for secret mount, secretName override, and endpointOverride rendering).

### Added — v1.2 per-tenant audit-chain anchor (#208)

- **Per-tenant HMAC-SHA256 signing keys** — the tenant reconciler issues one 32-byte KMS-wrapped key per isolated org (Option A: one chain + one key per tenant, ISO 27001 A.12.4.2/A.12.4.3 compliant). Keys are stored in `audit_signing_keys` with `org_id` set and mirrored to the tenant's Vault path for auditor handover.
- **Per-tenant chain genesis** — each isolated tenant's first `audit_logs` row uses `prev_hash='GENESIS-T-<org-uuid>'`, separating the per-tenant chain from the shared chain. `tenant_audit_state` table tracks the cutover boundary, current chain head, and lifecycle ('active'|'sealed').
- **Per-tenant daily anchor** — the cron iterates over isolated orgs (in id order, batch-committed) and emits one `audit_anchors` row per org per day, signed with the org's key. One tenant's KMS failure does NOT block others (failure-safe per-tenant loop).
- **Per-tenant verifier** — `verify_tenant_anchored_export(ndjson, signing_keys, org_id)` validates a per-tenant export's chain. Asserts cross-tenant replay is rejected (design finding #6). `compute_tenant_hash` and `verify_tenant_chain` in `audit_chain.py` provide the domain-separated chain helpers.
- **Helm opt-in** — `audit.anchor.perTenant: false` (default). `perTenantOptions.keyCacheSize`, `batchSize`, `retentionDays`, `metrics.perOrgLabels` operator-tunable. Validator rejects `perTenant=true` without `tenant.isolationEnabled=true`.
- **Export endpoint change (v1.2 behavior change)**: `?org_id=...&include_anchors=true` now accepted for isolated tenants when `perTenant=true` (was 400 in v1.1 — the per-tenant chain CAN verify a per-tenant export). Shared-chain deployments unchanged.
- **ISO 27001 evidence** — A.12.4.2, A.12.4.3, A.18.1.3, A.18.2.2 entries updated with per-tenant chain contribution (v1.2+; v1.1 entries preserved). Closes the v1.1 gap where "protection of log information" was evidenced at deployment granularity only.
- **Schema migration** (`c3d7e8f1a2b4`): `audit_anchors.org_id` (nullable FK, ON DELETE SET NULL), `audit_signing_keys.org_id` (nullable FK, ON DELETE CASCADE), `tenant_audit_state` table, composite index `audit_logs(org_id, created_at)`.
- Refs: #208 / Epic #204. Design doc: `docs/plans/2026-05-29-per-tenant-audit-anchor-design.md`.

---

## 3.2.0 - 2026-05-29

- Interim release on the Enterprise v1.1 line. See the [v3.2.0 release](https://github.com/olafkfreund/AIFactory/releases/tag/v3.2.0) and git history for the full commit list.

---

## 3.1.0 - 2026-05-29

**Enterprise v1.1: Multi-tenant isolation, observability, audit hardening, and legacy-IdP federation**

AIFactory ships 7 major features for regulated deployments (banks, healthcare, fintech). Epic #35 closed all 9 child issues. All features opt-in via Helm values.

### Added — Epic #35 (Enterprise v1.1)

#### Identity & Access (SAML 2.0 + SCIM 2.0) — #41
- **PR #177 (PR-1a)**: SAML security foundation — OneLogin SDK wrapper (`strict=True`, `wantAssertionsSigned=True`, RSA-SHA256), HMAC-signed RelayState (CSRF defence), SCIM Pydantic schemas (RFC 7643), min-viable filter parser (eq-only on `userName`/`externalId`/`active`), Bearer-token middleware with constant-time compare. 48 unit tests.
- **PR #178 (PR-1b1)**: `external_identities` table (kind + subject + FK CASCADE) for multi-IdP linkage; auto-backfill of `users.oidc_sub` as `kind='oidc:legacy'`. 4 Postgres tests.
- **PR #195 (PR-1b2)**: SAML SP routes (/login, /acs, /metadata) with HMAC-bound RelayState, per-assertion-TTL replay cache, XSW defence. Cross-IdP collision guard (same-email-different-IdP → 409).
- **PR #198 (PR-1b3)**: SCIM 2.0 CRUD on Users + Groups with array-append PATCH (Azure AD compat), soft-delete + 404-on-GET.
- **PR #199 (PR-2)**: Helm `saml:` + `scim:` blocks with required-when-enabled validators. E2E tests. Concept doc: [saml-scim](docs/docs/concepts/saml-scim.md).

#### Tenant Isolation Mode — #36
- **PR #192 (PR-1)**: Per-tenant K8s Namespace + ServiceAccount + NetworkPolicy + IAM (IRSA) + Vault path schema skeleton.
- **PR #200 (PR-2)**: Full K8s/IAM/Vault writes. Redis SETNX leader election with Lua check-and-delete release. Agent spawner routing to per-tenant pods.
- **PR #201 (PR-2 continued)**: Tenant dry-run reconciler. OPA Gatekeeper sample policies (namespace-prefix + RoleBinding-tenant-scope). Daily teardown CronJob with 24-hour dry-run window.
- **PR #206 (PR-3)**: Helm pre-install CNI probe (Calico/Cilium hard-fail for FQDN policy support). Helm `tenant.isolationEnabled` block. Concept doc: [tenant-isolation](docs/docs/concepts/tenant-isolation.md).

#### LiteLLM Gateway — #38
- **PR #193 (PR-1)**: LiteLLM gateway env redirect for HTTP providers (OpenAI-compatible routing).
- **PR #194 (PR-2a)**: `organizations.allowed_models` JSON column for per-org LLM allowlist.
- **PR #202 (PR-3)**: LiteLLM sub-chart deployment. Per-org budget + rate-limit + PII-redacted audit hooks. Grafana dashboards (7 panels). Concept doc: [litellm-gateway](docs/docs/concepts/litellm-gateway.md).
- **PR #203 (PR-2b)**: Audit hook + PII redactor (mask CC#, API keys). Per-org virtual-key lifecycle.
- **Scope caveat:** Claude calls (via Agent SDK) bypass gateway in v1.1 — SDK speaks Anthropic-format `/v1/messages`, wire-incompatible with LiteLLM's OpenAI endpoint. Closes v3.0 limitation #6; v1.2 adds Claude enforcement wrapper.

#### Cloud LLM Routing (Bedrock + Vertex) — #39
- **PR #197**: Bedrock + Vertex AI routing via LiteLLM gateway. Concept doc: [cloud-llm-routing](docs/docs/concepts/cloud-llm-routing.md).

#### OpenTelemetry Distributed Tracing — #42
- **PR #175**: In-process tracer + auto-instrumentation (FastAPI, SQLAlchemy, asyncpg, httpx, Redis). Per-phase manual `task:phase:*` spans. W3C `traceparent` injected into Redis envelopes + subprocess env. CorrelationIdMiddleware sources `request_id` from active `trace_id`. 14 unit tests.
- **PR #176**: Helm `otel:` block (samplingRatio, headersSecretName for vendor auth). Agent-subprocess `tracing_bootstrap.py`. 23 tests (12 helm + 8 bootstrap + 3 e2e). Concept doc: [observability-tracing](docs/docs/concepts/observability-tracing.md).
- Closes v3.0 limitation #4.

#### ISO 27001 Evidence + Signed Audit-Chain Anchor — #43
- **PR #180**: Design doc with 8 brainstorm decisions + reviewer findings baked in.
- **PR #181**: Schema migration adding `audit_anchors`, `audit_signing_keys`, `audit_logs.classification`, `users.last_login_at`. UTC-day unique index. 5 Postgres tests.
- **PR #182**: `audit_anchor.py` signer/verifier. `_SigningKey` newtype, leak-safe `__repr__`, HMAC sign/verify, KMS-wrapped key versioning. 15 unit tests.
- **PR #183**: `audit_anchor_cron.py` — daily 00:00 UTC tick, startup backfill, first-anchor semantics, idempotency. Classification-window hashing closes "flip confidential→public to leak" attack. 8 unit tests.
- **PR #184**: `audit_export.py` interleaves anchors into NDJSON. `verify_anchored_export()` offline verifier for auditors. Fixed chain-head semantic bug. 7 unit tests.
- **PR #185**: `GET /api/admin/access-review` endpoint (SOC2 CC6.2 + ISO A.9.2.5 quarterly reviews). 6 unit tests.
- **PR #186**: Helm `audit.anchor:` block (Kubernetes CronJob or in-process scheduler). ISO 27001 Annex A evidence map at `guides/compliance/iso27001-evidence.md` (30 controls directly evidenced). Concept doc: [audit-anchor](docs/docs/concepts/audit-anchor.md). 10 helm tests.
- Closes v3.0 limitation #1.

#### gVisor RuntimeClass — #37
- **PR #169**: Agent pods opt-in to `runtimeClassName: gvisor` for kernel-level isolation.

#### Multi-Replica Support (S3 + Redis) — #40, #154
- **PR #171**: Cross-replica event bus via Redis pub/sub.
- **PR #172**: Helm Redis pub/sub chart wiring + multi-replica docs.
- **PR #173**: WorkspaceStore module + fsspec-based S3 snapshots (AWS / MinIO / GCS / Azure).
- **PR #174**: Helm storage block + agent snapshot hook + MinIO CI.
- Closes v3.0 limitation #5.

### Migration & Upgrade

**All v1.1 features are off by default.** Enable in your Helm values:
```yaml
saml:
  enabled: true
scim:
  enabled: true
tenant:
  isolationEnabled: true
litellm:
  enabled: true
otel:
  enabled: true
audit:
  anchor:
    enabled: true
workspaces:
  storage:
    enabled: true
redis:
  enabled: true
```

**Backwards-compatible:** No schema-breaking migrations. Operators upgrade by bumping chart version + applying `helm upgrade`. The `alembic upgrade head` migration runs automatically on web-pod start (auto-apply default).

### Out of scope (v1.2 tracking issue #204)
- Claude-on-LiteLLM enforcement wrapper (scope caveat above)
- Per-tenant audit-chain anchor
- SAML Single Logout
- PII bundle: Luhn-checked CC pattern + scrubBeforeSend mode

### Contributors

Shipped across 32 merged PRs (#169–#199, #200–#206) in a single coordinated session. Epic #35 closed all 9 child issues.

### ⚖️ Licensing

- **Relicensed from AGPL-3.0 → dual MIT OR GPL-3.0.** AIFactory is now
  available under the recipient's choice of either license. See
  `LICENSE`, `LICENSE-MIT`, and `LICENSE-GPL`. SPDX identifier:
  `MIT OR GPL-3.0-only`. The `dataseek.team` enterprise-licensing
  contact line (which referenced a non-existent email) was removed.

### 🏷️ Branding

- **Rebrand `dataseeek` → `olafkfreund`.** The `dataseeek` GitHub org
  doesn't exist; every reference in non-archive files was rewritten to
  point at the actual repo location (`olafkfreund/AIFactory`) and the
  actual GitHub Pages URL (`olafkfreund.github.io/AIFactory`). Affects
  README badges, docusaurus config, package.json URLs, demo repo path,
  cosign verify identity in image-mirroring drills, and ghcr.io image
  paths in the Helm chart docs.

### 📚 Documentation

- **Full docs rewrite + GitHub Pages site.** The `guides/` directory was
  archived to `docs-archive/2026-05-26/guides/` (git history preserved).
  A fresh Docusaurus site at `docs/` is published to
  <https://olafkfreund.github.io/AIFactory/> via a new
  `.github/workflows/docs.yml` workflow. Includes 18 reorganized pages:
  Getting Started, Demo, Concepts (3), Architecture (3 with Mermaid
  diagrams), Wiki (FAQ/Troubleshooting/Glossary), Showcase, Compliance
  (SOC2/GDPR), Contributing, Roadmap. The legacy `guides/` content is
  unchanged in archive form and still searchable via `git log --follow`.

- **README.md slimmed from 557 to 115 lines.** Hero + tagline + 60-second
  quickstart + demo callout + screenshot grid + prominent docs links.
  Everything operational moved to the docs site.

### CI / Testing

- **Added live-cluster gVisor CI smoke test (closes #170).** New workflow
  `.github/workflows/gvisor-smoke.yml` brings up a Kind cluster on a
  GitHub-hosted runner, installs `runsc` via the official gVisor apt repo,
  registers a `gvisor` RuntimeClass, deploys AIFactory with
  `sandbox.gvisor.enabled=true`, and runs the new
  `tests/helm/test_live_gvisor.py` live-cluster suite. The suite validates
  every "works" row in the gVisor compatibility table
  (`docs/docs/concepts/gvisor-sandbox.md`): RuntimeClass on live pods,
  `git clone`, `curl` HTTPS egress, workspace PVC read/write, and the bash
  allowlist command set. Jobs are gated on `push: [dev, main]` and
  `pull_request: [dev]`. Runs Option 2 (gVisor-with-kind on GitHub-hosted
  runners) — no self-hosted runner required.

### 🏛️ Enterprise v1.1 (Epic #35)

- **#42 — OpenTelemetry distributed tracing** ✅ (closed)
  - PR #175: in-process tracer + auto-instrumentation (FastAPI, SQLAlchemy,
    asyncpg, httpx, Redis), per-phase manual `task:phase:*` spans for the
    agent lifecycle, W3C `traceparent` injected into Redis envelopes for
    cross-replica trace continuity, `TRACEPARENT` env injected into
    subprocess for cross-process continuity, `CorrelationIdMiddleware`
    sources `request_id` from active `trace_id` (client header still wins
    for back-compat), full failure-safe contract (broken collector never
    crashes the app), 14 unit tests with `InMemorySpanExporter`.
  - PR #176: Helm `otel:` block (typed config, `samplingRatio ∈ [0.0, 1.0]`,
    `headersSecretName` for vendor-auth), two operator-misconfig validators
    that fail `helm template` loud, agent-subprocess `tracing_bootstrap.py`
    that re-attaches the parent context from `TRACEPARENT`, concept doc
    at [`/concepts/observability-tracing`](https://olafkfreund.github.io/AIFactory/concepts/observability-tracing),
    23 new tests (12 helm + 8 bootstrap + 3 e2e).
  - Closes v3.0 limitation #4 ("No built-in OpenTelemetry distributed tracing").
- **#43 — ISO 27001 evidence + signed audit-chain anchor** ✅ (closed)
  - PR #180: design doc with 8 brainstorm decisions + 5 critical
    reviewer findings baked in.
  - PR #181: schema migration adding `audit_anchors`, `audit_signing_keys`,
    `audit_logs.classification`, `users.last_login_at`. Postgres
    UTC-day unique index makes daily anchoring idempotent. 5 Postgres
    acceptance tests.
  - PR #182: `audit_anchor.py` signer/verifier service. `_SigningKey`
    newtype with leak-safe `__repr__`, HMAC sign/verify, versioned
    KMS-wrapped key storage so root-key rotation doesn't invalidate
    prior anchors. KMS-decrypt contract enforced (raises on wrong
    type or wrong length so cloud backends can't silently produce
    wrong HMACs). 15 unit tests including log-safety verification.
  - PR #183: `audit_anchor_cron.py` — daily 00:00 UTC tick, startup
    backfill of missed days, zero-row-day handling, first-anchor
    semantics, idempotency. Classification-window hashing closes the
    "flip confidential→public to leak past export filter" attack
    surface — design decision #5 honest revision (the original
    `_canonical()` extension was mathematically incompatible with
    pre-#43 chain re-verification, so classification protection moved
    to the anchor layer). 8 unit tests.
  - PR #184: `audit_export.py` interleaves anchors deterministically
    into NDJSON. `verify_anchored_export()` is the offline verifier
    helper auditors use. Caught + fixed a real semantic bug in #183
    where the cron stored raw `prev_hash` instead of the outgoing
    chain head. 7 unit tests.
  - PR #185: `GET /api/admin/access-review` endpoint for SOC2 CC6.2 +
    ISO 27001 A.9.2.5 quarterly access reviews. `users.last_login_at`
    stamped on every successful OIDC login. 6 unit tests.
  - PR #186: Helm `audit.anchor:` block with Kubernetes CronJob OR
    in-process scheduler. ISO 27001 Annex A evidence map at
    `guides/compliance/iso27001-evidence.md` (~30 controls directly
    evidenced; remainder marked as operator responsibility). Concept
    doc at [/concepts/audit-anchor](https://olafkfreund.github.io/AIFactory/concepts/audit-anchor).
    10 helm acceptance tests covering toggle, scheduler enum,
    cron-knob flow-through, security-context match with web pod.
  - Closes v3.0 limitation #1 ("Audit chain has no signed external
    anchor").
- **#41 — SAML 2.0 + SCIM 2.0 for legacy-IdP banks** ✅ (closed)
  - PR #177 (PR-1a): Security-foundation modules. SAML replay cache with
    per-assertion TTL (not blanket-LRU — the reviewer-flagged trap), OneLogin
    SDK wrapper with `strict=True` + `wantAssertionsSigned=True` + RSA-SHA256
    hard-coded, HMAC-signed RelayState (CSRF defence with constant-time
    verify), SCIM Pydantic schemas per RFC 7643, minimum-viable filter
    parser (eq-only on `userName`/`externalId`/`active`), Bearer-token
    middleware with 503-loud-on-misconfig + constant-time compare. 48 unit
    tests, all the security-critical surface where bugs become security holes.
  - PR #178 (PR-1b1): `external_identities` table (kind + subject + FK
    CASCADE) for multi-IdP linkage; backfills existing `users.oidc_sub`
    rows as `kind='oidc:legacy'`. 4 Postgres-marked tests.
  - PR #195 (PR-1b2): SAML SP routes `/login` + `/acs` + `/metadata` with
    HMAC RelayState verification, per-assertion-TTL replay defence, and
    the cross-IdP collision guard (decision #4 — auto-link only when no
    other-kind identity exists; otherwise 409).
  - PR #198 (PR-1b3): full SCIM CRUD on `/api/scim/v2/Users` + `/Groups`
    per RFC 7644: array-append PATCH semantics (the Azure-AD-relies-on-it
    bug), soft-delete + 404-on-GET (the Azure-AD-resync-loop trap), `If-Match`
    accepted as advisory only.
  - PR #196 (PR-1b4): merged identity-provider discovery for the login
    page (`GET /api/auth/identity-providers`); SAML + OIDC routers
    auto-mount on enable. SAML session extended into `auth.py`'s
    `current_user_dependency` (cookie shape matches OIDC).
  - PR-2 (this PR): Helm `saml:` + `scim:` blocks with 4 schema validators
    (operator misconfigs fail at `helm install`, not first pod start), env
    + Secret-mount wiring, SP cert rotation via projected-volume optional
    source. Concept doc at [/concepts/saml-scim](https://olafkfreund.github.io/AIFactory/concepts/saml-scim)
    with Okta / Azure AD / Keycloak IdP preset recipes + SP cert rotation
    runbook + decision-#11 local-logout note. 30 helm-toggle tests
    covering all 4 validators + env wiring + coexistence with v1.1 toggles.
    New `saml-scim (P8 acceptance)` CI job.
  - Closes v3.0 limitation #2 ("SSO is OIDC-only").
- **#37 — gVisor RuntimeClass** ✅ (closed previously this cycle): agent
  pods can opt in to `runtimeClassName: gvisor` for kernel-level isolation.
- **#40 — S3 workspace storage + Redis pub/sub** ✅ (closed previously this
  cycle): workspaces snapshot to fsspec-backed S3 (AWS / MinIO / GCS /
  Azure); Redis pub/sub fans out WebSocket events across replicas.
  Closes v3.0 limitation #5 ("Single-replica only").
- **#154 — Scoped MCP API keys** ✅ (closed previously this cycle):
  per-developer `acw_` keys with scope-gated mutating routes.

### ✨ Added

- **`scripts/demo.sh`** — end-to-end demo runner (Bash + jq + gh).
  Seeds `olafkfreund/aifactory-demo` with 3 issues, registers the repo
  with your portal, imports the issues as backlog tasks, prompts you
  to drive Claude Code from the terminal, then kicks off an autonomous
  build. Flags: `--yolo`, `--no-reset`, `--portal=URL`.

- **`scripts/capture-screenshots.ts`** — Playwright headless Chromium
  driver that captures 14 named PNGs of the marquee portal views to
  `docs/static/img/screenshots/`. Reproducible — anyone can refresh
  the gallery with `npm -w apps/frontend-web run capture-screenshots`.

- **`Justfile`** — canonical command index. `just --list` shows
  `install`, `backend`, `frontend`, `docs-dev`, `demo`, `screenshots`,
  `test-backend`, `test-frontend`, `test-postgres`, `test-all`.

- **Root `package.json` scripts**: `docs:install`, `docs:dev`,
  `docs:build`, `demo`, `screenshots`.

---

## 3.0.2 - 2026-05-26

Patch release fixing two leftover wiring + branding bugs from v3.0.0.

### 🛠️ Fixed

- **P6 observability never wired into `main.py`**. The
  `server/observability/` package shipped in v3.0.0 (Epic #26 P6)
  but `main.create_app()` never called `install_metrics(app)`,
  `configure_structlog()`, or `app.add_middleware(CorrelationIdMiddleware)`.
  As a result the production portal exposed neither `/metrics` nor
  structured JSON logs nor correlation IDs — despite all P6 unit
  tests passing (they built their own minimal FastAPI app and called
  the functions directly, bypassing main.py). v3.0.2 wires the three
  calls in the correct order:
  - `configure_structlog()` at the top of `create_app()` so
    boot-time logs are already JSON.
  - `CorrelationIdMiddleware` added LAST so it's the outermost
    layer (sets X-Request-ID before TokenAuth runs; 401 responses
    still carry the ID — auditors rely on this).
  - `install_metrics(app)` after all routers are mounted so the
    Prometheus instrumentator can derive cardinality-capped
    `handler` labels from the route table.

  Regression test added at `tests/obs/test_p6_main_wiring.py`:
  imports `main.create_app()` and asserts `/metrics` returns 200 +
  CorrelationIdMiddleware echoes back `X-Request-ID` + the FastAPI
  app title is AIFactory + `app.version` matches the package version.
  Gates every PR forward.

- **Leftover Magestic branding in `main.py`**. The v3.0.0 rebrand
  missed three string constants:
  - `title="Magestic AI Web API"` → `"AIFactory Web API"`
  - `description="Web API for Magestic AI autonomous coding framework"`
    → `"Web API for AIFactory — self-hosted AI task management +
    agent orchestration"`
  - Root-route message `"Magestic AI Web Server"` →
    `"AIFactory Web Server"`

  Plus the hardcoded `version="1.0.0"` on the FastAPI app + on
  `/api/health` was a drift hazard. v3.0.2 reads the canonical
  version from `apps/backend/__init__.py` at startup (the file
  `bump-version.js` already updates on every release), via a tiny
  `_read_app_version()` helper. No more silent version-skew.

### Upgrade notes

- Backwards-compatible patch: `helm upgrade aifactory --version 3.0.2`
  picks up both fixes with no schema or config changes.
- Operators who deployed v3.0.1 had a non-functional `/metrics`
  endpoint. After upgrading, configure your Prometheus scrape job
  against the now-live endpoint (see `docs-archive/2026-05-26/guides/operations/observability.md`).

## 3.0.1 - 2026-05-26

Patch release with two operator-visible fixes.

### 🛠️ Fixed

- **SQLite migration crash on fresh install**. The P2.3
  `encrypt_credentials` migration (`c6e3b2d4a8f0`) used a direct
  `op.alter_column(nullable=False)` to re-apply the NOT NULL
  constraint on `email_accounts.access_token` after the encrypted-
  column swap. SQLite doesn't support `ALTER TABLE ... ALTER
  COLUMN ... SET NOT NULL` — backends booting against a fresh
  SQLite (`autoApply=true` in the Helm chart's POC path; default
  local-dev path) crashed during `alembic upgrade head`. Wrapped
  the step in `op.batch_alter_table`, mirroring P3.3's
  `d8f1a3c5e7b9` migration. Postgres deployments are unaffected
  (their behavior was correct via the same native ALTER).
  Regression test added at `tests/secrets/test_p2_sqlite_migration.py`
  that runs `alembic upgrade head` against a temp SQLite file —
  gates every PR going forward.

- **AIFactory logo not displaying in the sidebar/loading screen/
  onboarding**. The new logo + favicon assets were stashed before
  P1 work began and never restored to the main release. Bundle
  contains the updated `logo.png` (547 KB, full-res AIFactory
  brand), `favicon.ico` (15 KB), `apple-touch-icon.png` (43 KB),
  and 16/32 px favicon variants. The sidebar `<img src="/logo.png">`
  reference is unchanged — the new files just slot in.

### Upgrade notes

- **Operators on v3.0.0**: this is a backwards-compatible patch.
  `helm upgrade` to v3.0.1 picks up both fixes.
- **Operators who already migrated** (the SQLite migration crash
  blocked them from getting that far on v3.0.0): no special
  handling needed — fresh install + `helm install aifactory --version 3.0.1`
  works end-to-end.

## 3.0.0 - 2026-05-26

The AIFactory **enterprise GA** release (Epic #26). Self-hosted Helm
chart with PSS-restricted defaults, encrypted-at-rest secrets backed
by 5 KMS backends, OIDC SSO, tamper-evident audit chain, GDPR
right-to-erasure, structured-JSON observability + Prometheus
metrics, and a full SOC 2 / GDPR / STRIDE evidence pack with three
ship-readiness drill scripts.

### ⚠ Breaking changes

- **Forward-only schema migration** `c6e3b2d4a8f0_encrypt_credentials`:
  `email_accounts.access_token`, `email_accounts.refresh_token`, and
  `llm_endpoints.api_key` columns convert from plaintext `Text` to
  encrypted `LargeBinary`. The migration is **forward-only** — there
  is no downgrade path. Operators MUST take a `pg_dump` backup before
  upgrading from any v2.x install.
- **Required Postgres backend for production**: SQLite remains
  supported for dev/POC, but `kms_data_keys` + the audit chain
  expect Postgres semantics for indexed lookups.
- **Container runs as non-root uid 65532** with read-only root
  filesystem and dropped capabilities. Operators with custom
  init-containers writing to `/` must mount tmpfs/emptyDir.

### ✨ Added — Epic #26 phases

- **P0 — Container hygiene**: Chainguard distroless base
  (digest-pinned), Trivy CVE scan, Syft SBOM, cosign keyless
  signing via GitHub OIDC, multi-arch (amd64+arm64) manifest
  inspection.
- **P1 — Postgres backend**: `asyncpg` driver, Alembic migrations,
  optional `APP_MIGRATIONS_AUTO_APPLY=false` for Helm Job mode,
  bank-grade privilege model (no SUPERUSER, no CREATE EXTENSION).
- **P2 — Encrypted secrets at rest**: `EncryptedString`
  `TypeDecorator` over `LargeBinary`, per-org `kms_data_keys` with
  LRU cache, 5 KMS backends (`fernet` for dev, `aws_kms`,
  `vault_transit`, `azure_kv`, `gcp_kms`), root-key rotation CLI
  (`python -m server.crypto rotate-root`), forward-only column
  migration with KMS-aware backfill.
- **P3 — OIDC SSO**: `authlib`-based Authorization Code + PKCE +
  state + nonce, JIT user/`OrganizationMember` provisioning with
  claim-mapped roles (`APP_OIDC_GROUP_TO_ROLE`), 15-minute access
  TTL + 8-hour refresh, IdP-validated refresh path with userinfo
  caching, logout redirect to IdP `end_session_endpoint`. Presets
  for Keycloak, Okta, Azure AD.
- **P4 — Helm chart**: `charts/aifactory/` with PSS-restricted
  security contexts, default-deny NetworkPolicy + 443 egress
  allowlist, ExternalSecret templates for 4 backends, optional
  bundled Postgres `StatefulSet` for POC mode, `customCABundle`
  for TLS-intercepting corporate proxies, schema-validated
  `values.yaml`.
- **P5 — Audit hardening**: SHA-256 hash chain on every audit-log
  write, NDJSON + CSV streaming export at `/api/audit/export`,
  air-gappable external verifier (`python -m server.audit
  verify-chain`), GDPR Art. 17 erasure that re-hashes the chain so
  `verify-chain` continues to pass, daily retention job (default
  13 months = SOC 2 12 + buffer).
- **P6 — Observability**: `structlog` JSON-to-stdout with
  ISO-8601 timestamps + `request_id` binding, correlation-ID
  middleware (`X-Request-ID`) with `httpx` propagation, Prometheus
  `/metrics` with cardinality-capped `handler` labels (route
  templates, not raw paths), optional `METRICS_SCRAPE_TOKEN`
  bearer gate, Helm `ServiceMonitor` template, pre-built Grafana
  dashboard JSON (7 panels).
- **P7 — Evidence + ship-readiness drills**: SOC 2 evidence pack
  (CC1-CC9 + A1 + C1), GDPR DPIA + data-flow diagram, STRIDE
  threat model, 4-cloud-path deployment runbook (EKS+RDS / AKS+
  Azure Postgres / GKE+Cloud SQL / vanilla K8s+Vault), v0.x → v3.0
  upgrade guide, three executable drill scripts
  (`backup-restore.sh`, `upgrade-in-place.sh`, `image-mirroring.sh`)
  with `--dry-run` modes.

### 📚 Documentation

New operator runbooks under `guides/`:
- `guides/operations/audit-trail.md`
- `guides/operations/encrypted-secrets-dr.md`
- `guides/operations/image-mirroring.md`
- `guides/operations/kms-rotation-runbook.md`
- `guides/operations/observability.md`
- `guides/operations/oidc-setup.md`
- `guides/deployment/helm-install.md`
- `guides/deployment/runbook.md`
- `guides/deployment/upgrade.md`
- `guides/compliance/soc2-evidence.md`
- `guides/compliance/dpia-data-flow.md`
- `guides/security/threat-model.md`
- `guides/observability/grafana-aifactory.json`

### 🧪 CI

11 acceptance jobs gate every PR (≈2000 tests total):
`backend (ruff + pytest)`, `docker (P0)`, `postgres (P1) × {15, 16}`,
`secrets (P2)`, `oidc (P3)`, `helm (P4)`, `audit (P5)`, `obs (P6)`,
`evidence (P7)`, `frontend (typecheck)`.

### ⚠ Documented v3.0 limitations (v3.1 follow-ups)

Tracked in `guides/compliance/soc2-evidence.md § Documented
limitations`. Each maps to a v3.1 Epic #35 issue:

1. ~~Audit chain has no signed external anchor.~~ ✅ **Closed by
   Epic #35 #43** — daily HMAC-signed anchor + KMS-wrapped key
   rotation + offline verifier helper. See
   [audit-anchor concept doc](https://olafkfreund.github.io/AIFactory/concepts/audit-anchor)
   and `guides/compliance/iso27001-evidence.md` for ISO 27001 Annex A mapping.
2. Revocation latency bounded by 15-minute access-token TTL (back-
   channel logout deferred).
3. FIPS 140-2/3 modules not validated.
4. ~~No built-in OpenTelemetry distributed tracing.~~ ✅ **Closed by
   Epic #35 #42** — see `## Unreleased § Enterprise v1.1`.
5. ~~Single-replica only (multi-replica via Redis pub/sub deferred).~~
   ✅ **Closed by Epic #35 #40** — multi-replica works with
   `redis.enabled=true` + `workspaces.storage.enabled=true`.
6. ~~LLM-call audit deferred to v3.1 LiteLLM gateway.~~ ✅ **Closed by
   Epic #35 #38** — operator opts in via `litellm.enabled=true`; the
   sub-chart deploys a per-tenant budget / rate-limit / allowlist
   gateway with PII-redacted `audit_logs` rows + Grafana dashboards.
   **Scope caveat:** Claude calls (via the Claude Agent SDK) bypass
   the gateway in v1.1 — the SDK speaks Anthropic-format `/v1/messages`
   which is wire-incompatible with LiteLLM's OpenAI endpoint.
   Claude retains its existing chain-audit coverage (`claude.session.*`
   events signed by the daily anchor from #43); v1.2 closes the
   enforcement gap via an in-process SDK wrapper. See the
   [LiteLLM gateway concept doc](https://olafkfreund.github.io/AIFactory/concepts/litellm-gateway)
   for the full operator walkthrough.

### ✨ Added
- **GitHub PR Review Integration**: End-to-end support for PR reviews including listing, fetching, posting reviews, checking new commits, and viewing logs via dedicated API endpoints.
- **PR Review WebSocket Events**: Real-time progress, completion, and error events via WebSocket for live feedback during PR reviews.
- **PR Action Endpoints**: Support for posting reviews, commenting, merging, assigning, and canceling PRs through backend API.
- **AI-Powered Conflict Resolution**: Enhanced "Fix Conflicts with AI" functionality with real git merge and AI resolution of conflict markers.
- **Task from Chat Feature**: Button in Insights chat to convert conversation into a structured task (title + PRD description) with editable preview.
- **Open in Browser**: New "Open in Browser" button in EditorPage that serves files with correct MIME types and asset URL rewriting.
- **QA Fixer Phase**: Added separate `qa_fixer` phase in phase configuration, allowing independent model and thinking settings.
- **Phase-Scaled Progress**: Monotonically increasing progress percentages across phases (planning 0–20%, coding 20–80%, QA 80–95%, complete 95–100%).
- **Terminal Persistence**: TerminalGrid now remains mounted across view switches to prevent stuck terminals and lost PTY connections.
- **Model & Token Metrics**: Display assistant model name on chat messages and show tokens/sec metrics after each response across all providers.
- **Dark Theme & UI Improvements**: Enhanced folder navigation, keyboard support (Enter/Backspace), HTML preview, progress labels, and overall dark theme consistency.

### 🛠️ Fixed
- **GitHub PR Connection Detection**: Fixed incorrect endpoint call (`window.API.github.checkGitHubConnection` → `window.API.checkGitHubConnection`).
- **AI Merge Conflict Resolution**: Fixed syntax error in `github.py` caused by AI-generated extra closing brace.
- **requireReviewBeforeCoding Sync**: Ensured field is written to `task_metadata.json` when editing tasks.
- **Email Notifications**: Fixed silent failure under legacy token auth by populating default user context.
- **Build Progress & Subtask Status**: Added fallback in `post_session_processing` to detect new commits and force-update status.
- **File Serving 404s**: Resolved `404` errors for `/api/files/serve` by properly staging the endpoint and enabling public access with path-traversal protection.
- **Model Config Loss**: Fixed `UpdateModelConfigRequest` to preserve all fields (provider, profileId, model, thinkingLevel, temperature).
- **Issue-to-Task Creation**: Fixed backend `TaskMetadata` model to include `githubIssueNumber`, `affectedFiles`, and `acceptanceCriteria`.
- **Sidebar Layout**: Restored proper layout and spacing in sidebar components.

### 🔧 Changed
- **Project Renaming**: Renamed from "Claude Code Manager Web" to **AIFactory** across UI, navigation, and documentation.
- **MCP Template Filtering**: Removed redundant and duplicate quick templates (filesystem, fetch, github, gitlab) that conflict with native tools.
- **Hardcoded Model Values**: Replaced inline model/thinking defaults with shared constants to ensure user-configured settings take effect.
- **Git Ignore Safety**: Added `.aifactory-security.json` and `.aifactory-status` to `.gitignore` during project init and unstage during merges.
- **CLI Detection Optimization**: Improved speed using `shutil.which` and `npm package.json` parsing instead of slow Node.js startup (~4s → <50ms).

### 📦 Updated
- **README.md**: Updated project documentation with fixed GitHub URL, removed non-existent files, and added Docker deployment guide.
- **Phase Progress Logic**: Refactored progress logic to prevent backward jumps between phases using defined phase ranges.
