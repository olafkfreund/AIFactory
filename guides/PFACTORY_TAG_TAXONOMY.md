# PFactory Tag Taxonomy (v1)

> Status: v1 · Tracking epic [#327](https://github.com/olafkfreund/AIFactory/issues/327)

PFactory (the planning-and-governance layer) emits **governed** GitHub epics and
child issues once dual approval is reached (AI gates pass **and** a human
approves). AIFactory recognises, classifies, and picks these up via a shared
**tag taxonomy** — the "secret language" between the two systems.

The authoritative contract lives in the PFactory repo at `docs/tag-taxonomy.md`.
This note records the AIFactory side: which labels we create vs reuse, and where
the machine-readable metadata is parsed.

## Labels

Create the taxonomy labels in this repo with the idempotent script:

```bash
scripts/create-pfactory-labels.sh                 # current repo
scripts/create-pfactory-labels.sh --repo owner/name
scripts/create-pfactory-labels.sh --dry-run
```

### New — created by `scripts/create-pfactory-labels.sh`

| Label | Colour | Meaning |
|-------|--------|---------|
| `pfactory` | `#5319E7` | **Mandatory marker** — present on every PFactory-emitted issue |
| `handoff:aifactory` | `#1D76DB` | Route to AIFactory for execution |
| `handoff:tfactory` | `#0E8A16` | Route to TFactory for test generation |
| `type:software` `type:feature` `type:infra` `type:hosting` `type:testing` `type:cicd` `type:product` | `#C5DEF5` | Work category |
| `plan-type:software-service` `plan-type:data-pipeline` `plan-type:infra-change` `plan-type:generic-deliverable` | `#BFDADC` | PFactory plan-type descriptor |
| `priority:p0` `priority:p1` `priority:p2` `priority:p3` | `#D93F0B` → `#0E8A16` | Execution priority (p0 = critical path first) |

> `type:feature` already exists in this repo; the script re-creates it with
> `--force` (idempotent) under the shared `#C5DEF5` category colour.

### Reused — already in this repo (NOT created by the script)

| Label | Meaning |
|-------|---------|
| `epic` | Large body of work tracked via sub-issues — a PFactory epic is `epic` + `pfactory` |
| `sev:critical` `sev:high` `sev:medium` `sev:low` | Severity routing (reuse existing handling) |
| `backend` `frontend` `mcp` `security` | Component areas |

> The legacy `priority:high` / `priority:medium` / `priority:low` scheme is
> **distinct** from the PFactory `priority:p0..p3` scheme and is left untouched.

## `pfactory:meta` block

Every PFactory-emitted issue body ends with a machine-readable HTML comment, and
the same object is written to `.aifactory/specs/<plan_id>/requirements.json`
under `metadata`:

```
<!-- pfactory:meta
plan_id: ...
plan_type: ...
category: ...
priority: p1
risk: medium
cost_monthly_usd: 2492.58
effort_points: 39
effort_days: [15.6, 39.0]
access_verified: true
citations:
  - why: "..."
    uri: "..."
    source: "..."
taxonomy: v1
-->
```

`taxonomy: v1` lets AIFactory branch on version and degrade gracefully on
unknown/missing versions.

## Pickup behaviour (downstream issues)

| Issue | Behaviour |
|-------|-----------|
| [#329](https://github.com/olafkfreund/AIFactory/issues/329) | Ingest `pfactory` + `handoff:aifactory` issues as **governed** specs — skip AIFactory's own up-front planning/approval gate; epic children are the executable units. Non-`pfactory` issues are unaffected. |
| [#330](https://github.com/olafkfreund/AIFactory/issues/330) | Parse the `pfactory:meta` block + `requirements.json` metadata (cost, effort, access, citations) into the spec / planner context. |
| [#331](https://github.com/olafkfreund/AIFactory/issues/331) | Map `priority:*` → scheduling, `type:*` → track/agent selection, `sev:*` → severity routing, `type:testing` / `handoff:tfactory` → TFactory; surface `citations[]` in planner context. |
| [#338](https://github.com/olafkfreund/AIFactory/issues/338) | On import, auto-enumerate a PFactory epic's children (`- [ ] #NNN` task-list) and create a spec for each (deduped, idempotent). |

## Outbound TFactory transport (#337)

When a governed child routes to TFactory (`handoff:tfactory` / `type:testing`),
the task-start route POSTs the spec + `pfactory:meta` to TFactory's HTTP API
(symmetric with the inbound correction receiver, #317). Configure via the
web-server environment:

| Var | Meaning |
|-----|---------|
| `TFACTORY_BASE_URL` | TFactory base URL — **required to send**; unset = disabled |
| `TFACTORY_TOKEN` | bearer token (optional) |
| `TFACTORY_HANDOFF_PATH` | endpoint path (default `/api/specs/ingest`) |

Graceful: when unset, the routing decision still records a local
`TFACTORY_HANDOFF.md` marker and the coder is skipped — nothing is sent.

A finished build with auto hand-over on is sent automatically once per build
commit: `tfactory_handoff.json` keeps the commit TFactory took (`source_sha`),
so the re-test after an automatic merge does not send it again. With auto merge
on, that re-test retries a failed send. If the TFactory attempt for that commit
was stopped or deleted, it is not restarted automatically: use "Send to
TFactory", which always sends. In any doubt the re-test sends again: the local
branch left the sent commit's line, or the push of the commit to `origin` could
not be confirmed. A send carries the build Job's recorded commit while the Job's
branch is still on `origin`, so local commits that diverged from it are not sent
(as before).

Start says what happened. When the hand-over was not sent (not configured,
TFactory unreachable, or refused) it answers `409` with the reason in `message`,
the card goes back to where it was (one already In progress goes to Backlog), and
you can start it again. A timeout or a 5xx is no confirmation: the message says
TFactory may or may not have the spec. Start again to check. When it was
sent, the task moves to Human Review as "Sent to TFactory", because no AIFactory
build runs, and a `task.handoff` audit row is written, as "Send to TFactory"
does. If TFactory answers "spec already exists" (an earlier send arrived but its
answer was lost) the task is treated the same way and nothing is sent twice.
AIFactory is not told the test verdict: look it up in TFactory and close the
task yourself: check the verdict there first, then move the card to Done. Its
subtasks may still be open, because AIFactory built nothing; no build is started.
Dragging it to Done also closes the linked GitHub issue. A card handed over
before it showed "Sent to TFactory" is still refused: move it to Backlog, press
Start, then move it to Done. A spec TFactory already has is not sent twice.

Start records the outcome in the spec's `tfactory_handoff.json`, as "Send to
TFactory" does. Once a spec has been sent, the coder is not started for that
request, even if the send or a later write fails. If `requirements.json` cannot
be read, Start is refused with 409: its labels decide where the task runs.

Only Start hands a spec over (the Start button, the MCP start tool, and the
restart after an answered question). Every other way of starting the coder
refuses such a spec, and one with an unreadable `requirements.json`: Recover
with auto-restart, resuming after a plan approval, from-issue, Auto-Fix,
planning for delegation, and the build queue when a queued build's turn comes.
An answer counts as delivered once the hand-over is sent; a failed send is
retried with a growing delay.
Start sends TFactory's ingest what it requires: `project_id`, `spec_id` and
`spec_text` (from `spec.md`, else the task's description or title). On the
default path Start answers `409` and sends nothing when there is no readable
spec text or no project. A custom path gets the same fields as before, plus
these, and is never refused.
Both Start and "Send to TFactory" put the answered questions at the end of the
spec text (`spec_text`), one line per question and answer. TFactory reads that
text; an answer is never used as a label or an acceptance criterion. Some
recognised secret shapes are replaced, but not all (a typed password is not), so
do not type secrets into answers.
TFactory accepts a spec once (it replaces it only when that attempt's planning
was stopped and failed). An answer given after TFactory already took the spec is
not passed on: the hand-over gets `409` "spec already exists", the answer stays
saved and marked `not_passed_on`, the task keeps waiting for input, and the task
page says so. An answer that our last successful hand-over already carried
(`answer_ids` in `tfactory_handoff.json`) counts as delivered instead, and the
pause clears. The retry goes on as before (about every 15 minutes). To give
TFactory the answer, an operator deletes TFactory's task for the spec with
`DELETE /api/tasks/{spec_id}` on TFactory's API (TFactory's page has no button
for a handed-over spec, and the test results are deleted too). The next retry
then passes the answer on and the pause clears.
If the server stops between the send and the write of `tfactory_handoff.json`,
the spec is sent once more.

Auto-Fix imports record the labels under `issue.labels`; they route the spec the
same way. A model or profile retry of a running build is refused too.
