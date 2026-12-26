---
status: approved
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
- A list paged by offset can repeat an issue (one opened mid-read shifts the
  rest down a page), so `check_new_issues` returns each number once.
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
- from-issue, intake-label and `POST /tasks` specs have no `-gh<N>-` marker. A
  poll now also reads `requirements.json` `provenance.issue_number`,
  `metadata.githubIssueNumber` and `githubIssue.number`, or the wider window
  and oldest first would pay for those issues a second time. Any repo's number
  counts, so the doubtful case is not auto-started.
- The `gh`/`mr`/`wi` marker counts only at the start (`NNN-mr5-...`). Before, a
  slug holding `-gh2-` hid the real number and that issue started every poll.
- Not covered: a batch task made from several issues records none of them (the
  task model drops `githubIssueNumbers`). Older behaviour; a follow-up.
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

A tried patch, both new test files included, is in the planning run's
scratchpad (`wave4/aif2538.patch`); the steps below are enough without it.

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
   `IssueFilters`. Before its log line, keep one entry per number:
   `new = list({i["number"]: i for i in new}.values())`. In
      `_existing_issue_numbers` read each spec dir's `requirements.json` inside
   `contextlib.suppress(OSError, ValueError)`, then add `as_issue_int` of
   `provenance.issue_number`, `metadata.githubIssueNumber` and
   `githubIssue.number`, each in its own
   `contextlib.suppress(ValueError, KeyError, TypeError)`: a missing file or
   key, a non-object or a non-number (also `true` and `Infinity`, which
   `int()` would read as 1 or crash on) is skipped. Replace the `-gh`/`-mr`/`-wi`
   string loop there with `re.match(r"\d+-(?:gh|mr|wi)(\d+)", d.name)`, and in
   `start_auto_fix` find the spec to reuse with
   `re.match(rf"\d+-{prefix}{issue_number}-", d.name)`.
   In `_run_round`, start only
   `sorted(new_issues, key=lambda i: i["number"])[:limit]`, log and return
   `waiting`. `routes/auto_fix.py` docstring and the same line in
   `openapi.yaml`: "find new issues + start the oldest few." Add
   `tests/test_auto_fix_round_limit.py`: five issues listed newest first;
   two polls start 1-3 then 4-5; two gathered polls start 1-3 once, the second
   is `busy`, both in under 2 s; limit 1 starts 1 and reports 4 waiting; limit
   0 starts none; a marker-less spec with `provenance.issue_number: 1`,
   `metadata.githubIssueNumber: 1` or `githubIssue.number: 1` makes the poll
   start 2-4; GitLab specs `001-mr5-gh2-actions` and `002-mr4-like-mr1-crash`
   leave 1-3 to start; with 150 issues and a fake that honours `filters.limit`, 1-3
   start; a list with issue 1 twice starts 1-3, with `checked` 5 and `waiting`
   2; bad `provenance` values hide no issue; the first poll's log (`caplog`)
   says 2 wait; `filters.limit` is 1000 for GitHub and 100 for GitLab and Azure
   DevOps. Verify with
   `pytest tests/test_auto_fix_round_limit.py` (red first).
   Deps: none
   Traps: tests need a temp HOME; `_InboxLock` is imported inside the function.
   Skills: none
2. `useAutoFix.ts`: in the interval callback and in `checkForNewIssues`, keep
   `await window.API.github.checkNewIssues(projectId)` and the `catch`; delete
   the loop that calls `startAutoFix` and its `console.log` lines. Fix the
   comment above `checkNewIssues` in `api-adapter.ts`, and the one in
   `startAutoFix`: only the button calls it now. Add
   `useAutoFix.test.ts`: enabled config, `checkNewIssues` answering
   `[{ number: 1 }]` (an empty list passes on the old code too), fake timers,
   one timer tick and one manual check give two `checkNewIssues` calls and no `startAutoFix`. Verify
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
- `APP_DISABLE_AUTH=true python scripts/generate-openapi-spec.py` with a
  temporary HOME, then `git diff`: only the one `check-new` line in
  `openapi.yaml` (CI checks this; step 1 edits it by hand). The route is not
  opt-in, so `openapi-optin.yaml` does not hold it.

## Rollback

Revert the commit. No data or schema change; an `auto_fix.lock` file left in
a project is harmless.

## Deviations

- The search for an issue's task folder compares the parts of the name instead of building
  a pattern from the number, because the code scanner reports that. Same matches.

## Evidence

- 1 red: `pytest tests/test_auto_fix_round_limit.py` with dev's code → 12 failed, 2 passed (the GitLab and Azure DevOps limit guards)
- 1: `pytest` over the nine auto-fix, delegation and ingestion test files → 95 passed
- 1: `pytest apps/web-server/tests` → 2916 passed, 1 skipped
- 2 red: `npx vitest run useAutoFix.test.ts` with dev's page → 1 failed
- 2: `npm test` → 578 passed, 6 skipped; typecheck, lint (2031 warnings, limit 2039) and build pass
- 3: 24140ccd
- 3: `gates (ruff and mypy ratchet, format, constructs, matrix)` → 0 regressed
- O1: `pytest tests/test_auto_fix_round_limit.py` → passed
- O2: `pytest tests/test_auto_fix_round_limit.py` → passed
- O3: `pytest tests/test_auto_fix_round_limit.py` → passed
- O4: `npx vitest run useAutoFix.test.ts` → 1 passed
- O1: `gh issue list --limit 1000 on two large public repositories` → 11.2 s and 9.9 s, under the 30 s limit

## Review triage

- agy-plan r1: 4 findings
- agy-plan r1 F1 [blocker] an issue repeated across pages is started twice and takes two places => fixed (apps/web-server/server/services/auto_fix_service.py keeps one entry per number; tests/test_auto_fix_round_limit.py::test_an_issue_listed_twice_is_started_once)
- agy-plan r1 F2 provenance parsing can record #1 from true, or raise => fixed (apps/web-server/server/services/auto_fix_service.py uses as_issue_int; tests/test_auto_fix_round_limit.py::test_a_bad_provenance_number_hides_no_issue). Missing keys and non-numbers were already suppressed in the tried patch, but true read as 1 and Infinity raised an uncaught OverflowError
- agy-plan r1 F3 test gaps: non-empty check-new mock, log line, GitLab/ADO limit => fixed (tests/test_auto_fix_round_limit.py asserts the log line and the limit per provider; plan step 2 requires the non-empty mock, which apps/frontend-web/src/components/github-issues/hooks/useAutoFix.test.ts has)
- agy-plan r1 F4 OpenAPI generator command and opt-in file wrong in the plan => fixed (plan/2026-12-25-2538-auto-fix-start-limit.md Tests; running it changes only the one check-new line in apps/web-server/openapi.yaml)
- agy-diff r1: 0 findings
