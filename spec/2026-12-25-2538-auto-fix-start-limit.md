---
status: approved
issue: 2538
intent: intent/2026-12-25-2538-auto-fix-start-limit.md
---

# Spec: Auto-Fix starts a limited number of runs per poll (#2538)

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23.

- Setting `AUTO_FIX_MAX_STARTS_PER_ROUND` in `server/config.py` (env
  `APP_AUTO_FIX_MAX_STARTS_PER_ROUND`), default 3, `ge=0`. 0 starts none.
  There is no "unlimited" value.
- `check_new_and_start_all` sorts the new issues by number and starts the
  first `limit`. The rest get no spec, so the next poll finds them as new.
  The answer gains `waiting`; one log line gives it.
- `check_new_issues` asks for up to 1000 issues on GitHub (the default was
  100). GitLab caps a page at 100 and Azure DevOps fetches each item with its
  own call, so both stay at 100.
- `check_new_issues` returns each issue number once. GitHub lists by offset,
  so an issue opened mid-read repeats one on the next page, which would take
  two of the round's places and start it twice.
- `_existing_issue_numbers` also reads `provenance.issue_number`,
  `metadata.githubIssueNumber` and `githubIssue.number` from each spec's
  `requirements.json`, so from-issue, intake-label and `POST /tasks` specs,
  which have no `-gh<N>-` marker, are not started again. It parses each value
  with `as_issue_int` and skips a missing or non-numeric one.
- The `gh`/`mr`/`wi` marker counts only right after the spec number
  (`NNN-mr5-...`), there and where `start_auto_fix` looks for a spec to reuse.
  A slug holding `-gh2-` hid the real number, and that issue was started again
  on every poll.
- The limit counts attempts, not successes. A broken agent service then
  cannot walk through all 100 issues in one poll.
- The whole poll runs under the existing `inbox_service._InboxLock` on
  `<project>/.aifactory/auto_fix.lock`, without waiting. A poll that finds it
  held returns an empty answer with `busy: true`, because it listed nothing.
  The log line carries the lock error. The lock is a file lock: it works across
  processes on one data volume and is released if a process dies.
- `useAutoFix.ts` calls `check-new` only; it no longer calls `startAutoFix`
  for the returned issues.

### Guaranteed and not guaranteed

Guaranteed, for server processes that share the project's data volume: polls
that overlap start at most one limit's worth, and no issue twice through
`check-new`.

Not guaranteed:

- A cap over time. Each poll that does not overlap another starts up to the
  limit: two tabs on different timers, or repeated Refresh, start more.
- Replicas without a shared data volume.
- A volume where `flock` fails: no round runs there at all. It fails closed;
  only the warning with the error shows it.
- Tabs still running the old page send the second start until reloaded. The
  start route has no guard of its own; adding one is a follow-up.
- The single-issue start route and the label intake poller do not take the
  lock. Either can start an issue at the same moment as a poll.
- Oldest first only within the listed window: the newest 1000 open issues on
  GitHub, 100 on GitLab and Azure DevOps. Imported issues count in it. With a
  label filter the gh-CLI provider filters after that window.
- Issues whose fetch always fails take a place in every poll; as many of them
  as the limit, being the oldest, would block the rest (each shows in
  `errors`).

## Alternatives rejected

- A limit on runs in progress, or a minimum time between polls: stronger cap,
  but needs run accounting or stored state. Can be added later.
- An `asyncio.Lock`: does not cover a second process.
- A per-project field in the Auto-Fix config: needs page code and API changes.
- Full paging for GitLab and Azure DevOps: more than this issue.

## Risks

- A delegation poll can hold the lock while its planner runs; other polls of
  that project then do nothing, including the delegated-PR scan.
- Upgrading changes behaviour: more than 3 new issues now take several polls.
  Polls happen only while the GitHub Issues page is open (every 5 minutes), on
  Refresh or on a direct `check-new` call, so waiting issues do not start
  otherwise.
- More paid runs over time than before on a GitHub repo with over 100 open
  issues: the older ones were never seen, now they start, a few per poll. Up
  to 10 list requests per poll there.
- A batch task made from several issues records none of them (the task model
  drops `githubIssueNumbers`), so a poll can start those issues again. This is
  older behaviour; a follow-up.
- A provenance number from another repository also hides this project's issue
  of that number from polls. It errs towards not paying.
- A large backlog listed through `gh` may exceed its 30 s timeout. Not
  measured; the plan has the check.

## Verification

- O1: `tests/test_auto_fix_round_limit.py` (oldest three; limit changed to 1 and 0;
  oldest issue beyond the newest 100; GitLab and Azure DevOps ask for 100;
  specs without a marker, and a marker inside a slug).
- O2: the same test checks `waiting` over two polls and the log line.
- O3: the overlapping-polls and listed-twice tests in the same file.
- O4: `useAutoFix.test.ts`.
