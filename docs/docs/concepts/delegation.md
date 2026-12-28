---
title: Delegation
sidebar_position: 5
---

# Delegation — let your provider's agent do the coding, keep AIFactory's planning + governance

> *AIFactory drafts the spec and the implementation plan. GitHub Copilot Coding Agent (GitHub projects) or GitLab Duo Workflow (GitLab projects) writes the code.*

Delegation hands the coder + QA phases off to the project's autonomous coding agent — **GitHub Copilot Coding Agent** on GitHub projects, **GitLab Duo Workflow** on GitLab projects. Uses your Copilot/Duo seat instead of spending Claude tokens on the build. AIFactory's value (spec authoring, plan structuring, governance) still runs on every task; only the implementation phase moves.

It is **hybrid only** — AIFactory always runs the planner first and posts the enriched plan as a structured comment on the issue. Copilot sees both the original issue and AIFactory's `## ✨ AIFactory enrichment` comment before it starts.

## When to use it

- Your team has unused Copilot Coding Agent credits and wants to put them to work.
- The task is a good fit for Copilot's strengths (CRUD endpoints, small refactors, well-scoped bug fixes).
- You want AIFactory's planning rigor + tracked status without spending Claude tokens on coding.

When **not** to use it:

- Highly architectural changes — Copilot still does best on smaller, well-defined work. Run those on AIFactory's local agent.
- Anything that needs to land before Copilot's polling cadence resolves — delegated tasks update every 5 minutes, not in real time.
- Anything sensitive enough that you don't want a third-party agent touching it.

## How to enable

### Per-task

In the Task Creation Wizard's Advanced section, tick **"Delegate coding to the project's autonomous agent"**. The checkbox is disabled with a tooltip on Azure DevOps projects (no equivalent agent exists). On GitHub projects it delegates to Copilot; on GitLab projects it triggers Duo Workflow.

### Per-project

In **Project Settings → General**, toggle **"Delegate coding to Copilot for new tasks by default"**. Every new task in that project starts with delegation enabled. The per-task wizard toggle still wins on a case-by-case basis.

The "Delegated to Copilot ↗" badge appears on the task detail panel once a task is delegated. It links to Copilot's resulting PR once one is opened (within ~5 minutes); until then it links to the originating issue.

### When a ticked task cannot be handed over

A hand-over needs a linked issue and a project on GitHub or GitLab. A ticked task without them is not built locally: **Start**, **Approve** and **Recover** (with restart) answer `409` with the reason, and nothing is written. `POST /api/tasks/from-issue` answers the same `409` instead of starting such a spec (an imported card may already have been rewritten). **Auto-Fix** always has an issue number, so it refuses only a project with no coding agent: its queue item becomes `failed` with the reason. An automatic step (after spec creation, after a planner Job, after an answer) writes the reason on the task log and leaves the task in `backlog`. The task wizard does not link an issue. To build the task here, set `metadata.enableDelegation` to `false` with `PUT /api/tasks/{task_id}`; the portal has no control for this yet.

### With review before coding

A delegated task that requires plan review is delegated when the plan is approved, the same way **Start** does it. Nothing is built locally, also not by **Recover** or right after spec creation. A delegation that was declined or is finished is not handed over again: Approve, Start and Recover run it on the local agent. A delegated task's spec creation stops before the build. If delegation is turned on only after spec creation has started, the task is built locally, and the task log says so. An existing plan is posted to the issue as it is; no planner runs. This holds for the **Approve** button and for the approve-plan API and MCP tools. Approve checks the git provider before it saves anything. If delegation fails later, the approval is kept, the task goes to **Backlog** and **Start** tries again.

With the `kubejob` build backend the planner runs as a Kubernetes Job. A planning-only Job that succeeds does not complete the task and starts no pull request or TFactory hand-over; the task goes to `backlog` and the planner's usage is reported. A planning-only Job that fails marks the task as failed. A delegated task waits for that Job: **Start** returns `planning`, and the enrichment comment is posted, and the agent assigned, once the Job has ended. A queued planner waits until it has run. A Job that fails, or is still running 15 minutes after it was dispatched (10 to start, 5 to plan; it is then deleted), is handled like a failed local planner: nothing is posted or assigned. Nothing is posted either if the task was stopped, paused for a person, moved by hand, rejected, archived, sent to Copilot by hand, started as a build, or had delegation turned off meanwhile. The pending delegation is kept on disk, so it survives a portal restart. One limit: if the portal dies after the Job's end was recorded and before the comment was posted, nothing is posted and nothing says so; press **Start** again. That gap covers parking the task, starting queued builds, fetching the plan and the GitHub calls. If posting or assigning fails, the task log says so.

A task that the content scan holds (`injection_scan`, see [`AIFACTORY_INJECTION_SCAN`](../environment-reference.md)) is not delegated until a person approves it: no comment is posted, no agent is assigned, and merge, pull request and dispatch requests answer 409. A board move or **Recover** does not lift the hold. The task page lists what the scan found (the pattern and the file name) and approves exactly that warning; if it changed meanwhile, nothing is approved and the page shows the current one. The page approves a task in plan review, one paused for the scan, or one with no review reason; a task in another state, such as one already built, needs **Recover** first (the recover API or the `task_recover` MCP tool; the page has no button for it in that state). With the default backend, a build the scan stops now shows this pause, not completed; an earlier approval does not cover the new warning for merge, pull request or dispatch. An approval releases only a warning a person was shown and approved. An automatic approval (`auto`, `auto-simple`, a trusted plan) releases none, and neither does an approval given before the warning existed: a flagged unattended run waits for a person, at the build's own scan gate too. Approvals stored before this rule stay valid. On the command line, `python -m review.main --spec-dir <spec folder>` (in `apps/backend`) shows the findings and its **Approve** releases them for the build; `--auto-approve` does not. A verdict that cannot be read, or lists nothing readable, cannot be approved on the page. An approval made on the page or with the approve-plan API covers the `spec.md` and the scan result that were there when it was checked; if either changes, approve again. Sending the plan back to review keeps that record: when you approve the new plan, a warning you already approved from its findings is not asked about again while both are unchanged. A build still stops until the new plan is approved. If a run ends before that approval, the task may be held for the content scan and you are then asked once more. A scanner crash is always asked about again, because it records nothing to compare. With the default backend, you can instead remove the flagged content and let the next scan of the task release it (**Start**, for a task with no plan yet). With the `kubejob` build backend the Job's scan stays in its pod, so removing the flagged content releases nothing: approve it on the task page. With either backend, approve-plan without `scan_digest` answers 409 while the task holds a warning that no approval covers. An API caller sends the `scanHold.digest` that `GET /api/tasks/{task_id}` returns as `scan_digest`. The MCP approve tools send none: a person must read the warning and approve it on the task page. A task that was flagged and already built before this check existed needs **Recover** first, then that approval.

## Provider differences

The hybrid model is identical across providers — AIFactory's planner runs locally, posts the enriched comment, then hands off. The wiring differs slightly:

| | GitHub Copilot | GitLab Duo Workflow |
|---|---|---|
| Trigger | Assign `copilot-swe-agent` via GraphQL `replaceActorsForAssignable` | POST `/api/v4/ai/duo_workflows/workflows` with the workflow payload |
| Entitlement | Org-level Copilot Coding Agent permissions on the repo | Duo Pro or Duo Enterprise add-on on the namespace (GitLab Premium 17.4+ floor) |
| Auth | `gh` CLI token (Copilot scope) | Project `gitToken` setting (Bearer header, **not** `PRIVATE-TOKEN`) |
| Result | Bot-authored PR titled with `#<issue-num>` | Bot-authored MR referencing the workflow id |
| AIFactory tracks via | `delegation_tracker.scan_delegated_tasks` polling matching PRs | Same tracker, polling matching MRs |

Both surface in the UI as identical `delegated` → `in_review` transitions. The "Delegated to Copilot ↗" badge text reads "Delegated to Duo ↗" on GitLab projects.

## Status flow

The status machine is provider-agnostic. Replace "Copilot" with "Duo" mentally if your project is on GitLab.

```mermaid
flowchart LR
    A[created] --> B[planning]
    B -->|AIFactory writes plan| C[delegated]
    C -->|agent opens PR/MR| D[in_review]
    D -->|reviewer merges| E[merged]
    C -->|24h with no PR/MR| F[declined]
    F -->|user retries| B
```

| Status | Meaning |
|---|---|
| `created` | Task accepted by Auto-Fix; not yet started. |
| `planning` | AIFactory's planner phase is producing `implementation_plan.json`. |
| `delegated` | Planner is done. Comment posted. Copilot assigned to the issue. AIFactory is now polling for Copilot's PR. |
| `in_review` | Copilot opened a PR referencing the issue. AIFactory has linked `prNumber` + `prUrl` on the task. |
| `merged` | PR was merged. The originating issue closes automatically per Copilot's commit message. |
| `declined` | 24 hours elapsed with no matching PR. AIFactory surfaces a notice; you can re-run with the local agent. |

A delegation that paused (for a question or a plan review) stays at `planning` in the Auto-Fix queue. Once the task is resumed and handed to the agent, the queue item moves to `delegated` and polling starts. A task that was never in the queue is not added to it.

Running Auto-Fix again for a task that waits in the local build queue hands nothing over: the task keeps its place and the answer is `queued`. To give it to Copilot instead, use **dispatch to Copilot**, which takes it out of the queue.

A planner that fails hands nothing over: no comment is posted and no agent is assigned. That covers a planner session that errors, a run that exits with an error or takes longer than 5 minutes (it is stopped with its child processes), a run that writes no plan or an empty one, and a planning Job on Kubernetes that fails. The task log says why. Start, Plan Approval and the Auto-Fix start answer 502, and an Auto-Fix queue item becomes `failed`. Press Start to try again: the failed run's plan is kept as `implementation_plan.failed.json` and a new planner runs.

When no build slot is free, the planner waits in the queue and nothing is posted or assigned. It still runs, and costs, when a slot frees. Press Start after it has run to hand its plan over.

The server checks delegated tasks itself every 5 minutes, with Auto-Fix on or off and with no page open ([`APP_DELEGATION_FOLLOW_INTERVAL_MINUTES`](../environment-reference.md), `0` turns it off). An Auto-Fix poll checks its project too. A webhook-driven receiver is on the roadmap.

## What AIFactory's enrichment comment contains

A single comment posted on the originating issue. Four sections + a footer:

```markdown
## ✨ AIFactory enrichment

### Spec
[body of spec.md, with the H1 stripped to avoid duplicating the issue title]

### Acceptance criteria
- [ ] [each line of the plan's acceptance_criteria]

### Affected files
- `[path/to/file.py]`
- `[path/to/test.py]`

### Implementation plan
**[Phase name]**
- [subtask description]
- [subtask description]

---
_AIFactory drafted this plan. @Copilot — please implement._
```

Format lives in `apps/web-server/server/services/delegation_formatter.py`. If `implementation_plan.json` is missing fields, each section degrades to a single explanatory line rather than failing the post.

## Limitations

- **Org-level Copilot Coding Agent permissions.** If the org admin has disabled Copilot Coding Agent on the repo, `assign_to_user(["Copilot"])` silently no-ops. AIFactory detects this by re-reading the issue's assignees after the call — if `copilot-swe-agent` isn't there, the task surfaces a notice.
- **GitLab Duo entitlement.** GitLab projects need a Duo Pro or Duo Enterprise add-on attached to the namespace (GitLab Premium 17.4+ is the floor). The Duo Workflow API authenticates with `Authorization: Bearer <token>` (not `PRIVATE-TOKEN`) — configure the project's `gitToken` setting accordingly. Calls to `POST /api/v4/ai/duo_workflows/workflows` return 401/403 without an active Duo seat; AIFactory silently no-ops on those and the tracker detects the miss by polling for the resulting MR.
- **Azure DevOps.** Permanently unsupported — ADO has no autonomous coding agent equivalent. The toggle stays disabled.
- **Polling lag.** Up to 5 minutes between Copilot opening a PR and the AIFactory UI reflecting it. Webhook-driven receiver TBD.
- **Decline detection is heuristic.** "24h with no matching PR, open, merged or closed" → declined. If Copilot opened a PR with a title that doesn't reference `#<issue-number>`, the tracker won't link it and the task may incorrectly be marked declined. Title conventions matter.

## FAQ

### What happens when Copilot declines?

After 24 hours with no matching PR, the task transitions to `declined` and emits a notice. You have two options:

1. **Retry with the local AIFactory agent** — press Start. A task that is `declined` or `in_review` in the Auto-Fix queue runs on the local agent; it is not handed to Copilot again. AIFactory's planner output is preserved, so the local coder starts from a richer context than a fresh task.
2. **Re-assign Copilot manually** — sometimes Copilot just needed a more concrete prompt. Click the issue link, add a comment, and re-assign `@copilot-swe-agent`.

### Where do I see Copilot credit usage?

AIFactory does not track Copilot premium-request usage. Check your **[GitHub Copilot usage dashboard](https://github.com/settings/copilot/usage)** for individual accounts, or your org's billing page for org-level usage.

### What does AIFactory do if Copilot opens a flawed PR?

Nothing in V1. The PR shows up as `in_review` and that's where AIFactory hands off to the human reviewer. Ensemble PR reviews (where AIFactory auto-reviews Copilot's output) are planned for a separate epic — see the roadmap.

### Does delegation cost zero Claude tokens?

No — but close to it. The planner phase still runs on Claude. For a project averaging 50 delegated tasks/month with the default Sonnet planner, expect **roughly \$5/month** in planner-phase Claude spend. This is ~10× cheaper than running the full pipeline locally for the same tasks, where the coder phase dominates the bill.

If even that is too much, switch the planner's model to `claude-haiku-4-5` for the project — drops planning cost ~5×.

### Can I delegate just *some* tasks?

Yes. The per-project default is just a default. The wizard checkbox lets you flip delegation on or off for any individual task at creation time.

### What if Copilot's PR is broken / partial?

It shows up as `in_review` like any other PR. The human reviewer (you) is the merge gate. AIFactory does not auto-merge Copilot's output.

## Architecture

- **Per-task flag**: `task_metadata.json::enableDelegation` (bool). Written by the wizard; honoured by `auto_fix_service.start_auto_fix`.
- **Per-project default**: `ProjectSettings.delegateByDefault` (bool) → `DELEGATE_BY_DEFAULT` env var in `.aifactory/.env`.
- **Planner-only run**: `run.py --stop-after-planning` exits cleanly after `implementation_plan.json` is written. No coder, no QA.
- **Comment format**: `delegation_formatter.render_plan_as_comment(plan_json, spec_md)` → markdown string.
- **Assignment**: `provider.assign_to_user(issue_number, ["Copilot"])` → GraphQL `replaceActorsForAssignable` with the `copilot-swe-agent` bot node ID resolved via `suggestedActors(capabilities: [CAN_BE_ASSIGNED])`.
- **Tracker**: `delegation_tracker.scan_delegated_tasks(project_id)` runs from the server's own loop and from every Auto-Fix poll. For each delegated queue item, fetches PRs in every state, matches Copilot's bot author + `#<N>` in title/body (not one created more than an hour before the hand-over), and promotes to `in_review`, also for a PR that was merged or closed without merging. After 24h with no match: `declined`, unless the provider failed or its list of 200 was cut off. Both transitions emit `task:status` WebSocket events.

Related epic + sub-issues: [#92](https://github.com/olafkfreund/AIFactory/issues/92) (epic) · [#93](https://github.com/olafkfreund/AIFactory/issues/93) (V1-A protocol) · [#94](https://github.com/olafkfreund/AIFactory/issues/94) (V1-B auto-fix wiring) · [#95](https://github.com/olafkfreund/AIFactory/issues/95) (V1-C frontend) · [#98](https://github.com/olafkfreund/AIFactory/issues/98) (V1.5 Duo Workflow).
