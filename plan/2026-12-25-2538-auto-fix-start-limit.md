---
status: draft
issue: 2538
spec: spec/2026-12-25-2538-auto-fix-start-limit.md
author: olafkfreund
tiers:
  1: "heavy - money and concurrency: how many paid runs one poll starts, and the lock"
  2: "heavy - money: removes a second start request for runs already started"
  3: "light - changelog, guide and env example"
reviewers:
  - agy  # plan review; the cap and what it does not cover, before approval
  - agy  # diff review; provider other than the implementer
files:
  - intent/2026-12-25-2538-auto-fix-start-limit.md
  - spec/2026-12-25-2538-auto-fix-start-limit.md
  - plan/2026-12-25-2538-auto-fix-start-limit.md
  - apps/web-server/server/config.py
  - apps/web-server/server/services/auto_fix_service.py
  - apps/web-server/server/routes/auto_fix.py
  - apps/web-server/openapi.yaml
  - apps/frontend-web/src/components/github-issues/hooks/useAutoFix.ts
  - apps/frontend-web/src/components/github-issues/hooks/useAutoFix.test.ts
  - apps/frontend-web/src/lib/api-adapter.ts
  - tests/test_auto_fix_round_limit.py
  - apps/web-server/.env.example
  - docs/docs/concepts/portal-clones.md
  - docs/docs/environment-reference.md
  - CHANGELOG.md
dependencies: []
---

# Plan: Auto-Fix starts a limited number of runs per poll (#2538)

Decided by the manager on the owner's pre-approval of 2026-12-23. The claim
holds on current `dev`: `check_new_and_start_all` loops over every new issue.
A test on the old code also showed overlapping polls starting one issue twice.

- At most `AUTO_FIX_MAX_STARTS_PER_ROUND` (default 3, `ge=0`, 0 starts none)
  new issues per poll, lowest number first. Attempts count, not successes.
- Waiting issues get no spec, so later polls find them. The answer gains
  `waiting` and one log line gives it. Polls happen only while the GitHub
  Issues page is open, on Refresh or on a direct call.
- A poll lists up to 1000 open issues on GitHub (was 100), else older waiting
  issues drop out of view. GitLab and Azure DevOps stay at 100. So a GitHub
  backlog older than the newest 100 now starts too: more paid runs over time.
- One poll per project at a time: `inbox_service._InboxLock` on
  `<project>/.aifactory/auto_fix.lock`, no waiting; a busy poll returns empty
  with `busy: true`. Where `flock` fails, no round runs.
- The page calls `check-new` only.
- Not covered: polls that do not overlap each get the limit; replicas without
  a shared volume; the single-issue start route and the intake poller do not
  take the lock; oldest first holds only within the listed window.
- After the upgrade, reload open tabs: an old page still sends the second
  start. A server guard on the start route is a follow-up.
- from-issue and intake-label specs have no `-gh<N>-` marker. A poll now also
  reads `requirements.json` `provenance.issue_number`, or the wider window and
  oldest first would pay for those issues a second time. Any repo's number
  counts, so the doubtful case is not auto-started.
- Not covered: if the oldest issues up to the limit keep failing before a spec
  is written, they take every place in every poll and nothing newer starts.
- Not covered: GitLab and Azure DevOps read the newest 100 only, so an older
  waiting issue can stay unstarted. Follow-up: raise the 100 when those
  providers page (Factory#4062).
- Not measured (stand-in providers only): projects without a token list through
  `gh`, with a 30 s timeout. 1000 issues with bodies may not fit; the poll
  would then fail and start nothing. Before merge, time one read-only
  `gh issue list --limit 1000` on a large repo; if near 30 s, lower the window.
- Intake poller (`services/intake_poller.py`, `apps/backend/intake/poller.py`
  `poll_once`): no limit per tick. Reported, not changed.

A tried patch and both test files are in the planning run's scratchpad
(`wave4/aif2538.patch`, `wave4/aif2538-tests/`); the steps below are enough
without them.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 At most 3 per poll by default, oldest first, changeable | tests/test_auto_fix_round_limit.py | pre-merge |
| O2 The rest start later and their number is reported | tests/test_auto_fix_round_limit.py | pre-merge |
| O3 Overlapping polls start no issue twice, one limit in total | tests/test_auto_fix_round_limit.py | pre-merge |
| O4 The page does not start them again | useAutoFix.test.ts | pre-merge |

## Steps

1. `server/config.py` after `MAX_CONCURRENT_TASKS`: add
   `AUTO_FIX_MAX_STARTS_PER_ROUND: int = Field(default=3, ge=0)` with a short
   comment. `services/auto_fix_service.py`, `check_new_and_start_all`: after
   the `get_config` check, take
   `_InboxLock(Path(load_projects()[project_id]["path"]) / ".aifactory" / "auto_fix", timeout=0)`
   and call a new `_run_round(project_id)` holding the rest of the body; on
   `InboxError` log a warning with `e.__context__` and return
   `{"checked": 0, "started": [], "waiting": 0, "errors": [], "delegation": {},
   "busy": True}`. In `check_new_issues` pass
   `limit=100 if provider_type in ("gitlab", "azure_devops") else 1000` to
   `IssueFilters`. In `_existing_issue_numbers` also add
   `int(requirements["provenance"]["issue_number"])` from each spec dir's
   `requirements.json` (ignore a missing or bad file).
   In `_run_round`, start only
   `sorted(new_issues, key=lambda i: i["number"])[:limit]`, log and return
   `waiting`. `routes/auto_fix.py` docstring and the same line in
   `openapi.yaml`: "find new issues + start the oldest few." Add
   `tests/test_auto_fix_round_limit.py`: five issues listed newest first;
   two polls start 1-3 then 4-5; two gathered polls start 1-3 once, the second
   is `busy`, both in under 2 s; limit 1 starts 1 and reports 4 waiting; limit
   0 starts none; a marker-less spec with `provenance.issue_number: 1` makes
   the poll start 2-4; with 150 issues and a fake that honours `filters.limit`, 1-3
   start. Verify with
   `pytest tests/test_auto_fix_round_limit.py` (red first).
   Deps: none
   Traps: tests need a temp HOME; `_InboxLock` is imported inside the function.
   Skills: none
2. `useAutoFix.ts`: in the interval callback and in `checkForNewIssues`, keep
   `await window.API.github.checkNewIssues(projectId)` and the `catch`; delete
   the loop that calls `startAutoFix` and its `console.log` lines. Fix the
   comment above `checkNewIssues` in `api-adapter.ts`. Add
   `useAutoFix.test.ts`: enabled config, fake timers, one timer tick and one
   manual check give two `checkNewIssues` calls and no `startAutoFix`. Verify
   with `npx vitest run` on that file and eslint on the three files.
   Deps: none
   Traps: the lint limit is 2039 warnings; add none.
   Skills: none
3. `CHANGELOG.md` `[Unreleased]` `### Fixed`; `portal-clones.md` after the
   Auto-Fix pull sentence (the limit, the setting, that each poll counts, when
   polls happen, the listed window; changelog also says reload open tabs);
   `docs/docs/environment-reference.md` row under `APP_MAX_CONCURRENT_TASKS`; `.env.example` under `APP_MAX_CONCURRENT_TASKS=5` add
   `APP_AUTO_FIX_MAX_STARTS_PER_ROUND=3`.
   Deps: 1, 2
   Traps: none
   Skills: none

## Tests

- `pytest tests/test_auto_fix_round_limit.py tests/test_auto_fix_review_gate.py
  tests/test_auto_fix_pull_on_poll.py tests/test_backlog_ingestion_e2e.py
  tests/test_queued_second_worker.py tests/test_delegation_v1b.py
  tests/test_delegation_v1_gaps.py apps/web-server/tests/test_delegation_queue.py`
- `cd apps/frontend-web && npx vitest run
  src/components/github-issues/hooks/useAutoFix.test.ts`
- `npm run lint` in `apps/frontend-web` (the whole-page limit, 2039) and
  `tsc --noEmit`; ruff check and format.
- `python scripts/generate-openapi-spec.py`, then `git diff`: no drift in the
  two OpenAPI files (CI checks this; step 1 edits one line by hand).

## Rollback

Revert the commit. No data or schema change; an `auto_fix.lock` file left in
a project is harmless.

## Deviations

None yet.

## Evidence

## Review triage
