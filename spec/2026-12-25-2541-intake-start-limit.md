---
status: approved
issue: 2541
intent: intent/2026-12-25-2541-intake-start-limit.md
---

# Spec: the intake poller starts a limited number of runs, none twice (#2541)

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23.

Limit and lock:

- `PollerDeps` gains `max_starts` (None: no limit) and `round_lock` (default:
  no lock). The web server passes `AUTO_FIX_MAX_STARTS_PER_ROUND` and #2538's
  lock file `.aifactory/auto_fix.lock` of the project.
- A pass handles each repo's issues oldest first. `routed` and `transient`
  count against the project's limit (a timed-out POST may have started the
  build). Terminal failures and self-heal requeues do not count.
- Past the limit an issue is `waiting`: not claimed, not labelled.
- A repo whose lock is taken is `busy` and waits for the next pass.
- On GitHub the poller lists 1000 open issues, as #2538 does.

No issue twice:

- `start_auto_fix` runs inside `from-issue`'s per-issue claim
  (`_one_delivery`). In a poll round it then re-reads the specs and leaves an
  issue that has one.
- `_find_existing_spec` also matches the issue Auto-Fix records
  (`requirements.issue.number`), old specs too. It never reads the folder name:
  a title can start with `gh7-`.
  - Auto-Fix's spec counts unless its start failed (`startFailed`) and it has no
    build record. A failed start marks only the spec it was starting for the
    first time, never another repo's or one started earlier.
  - An imported card (`githubIssue`) counts only once it has a build record.
  - The record's URL must name the asked repo (not checked for Azure DevOps,
    whose work items belong to the project, or for a record with no URL).
- A manual start asks `_find_existing_spec` first, for the repo Auto-Fix lists,
  and falls back to the folder name, skipping a spec that records another
  issue, or another repo the poller watches for this project. A URL cannot tell
  a renamed repo from a different one, so an unwatched name is taken for this
  repo, as before this change. It clears `startFailed` only afterwards, and only on the spec it
  starts, so a failed Auto-Fix spec never wins over a build intake made since.
- Self-heal: when no spec matches the repo (renamed), only intake's own specs of
  that number count, and none whose start was lost.
- The hard route does not call PFactory for an issue that has a build, and logs
  it. A spec of intake's own that never started is still sent.
- Auto-Fix polls skip `factory:queued` issues, and tier-labelled ones while the
  intake poller watches the repo Auto-Fix lists (or that repo is unknown).

## Alternatives rejected

- A second setting for intake: the manager asked for one.
- Only the shared round lock, no claim: a `from-issue` call slower than the
  poller's 10 s timeout, or one from a webhook, runs outside the lock.
- Matching the folder name: it also matches imported cards (never built), other
  repos' issues and titles that start with `gh7-`.
- Writing `provenance` in Auto-Fix specs: specs written before the change would
  still be built twice.
- Counting an Auto-Fix spec only once it has a build record: a local start
  writes none for a moment, so intake could pay for it again.
- One shared budget for both sides: needs stored state and a time window.

## Risks

- Money: passes are 30 s apart, so 100 waiting issues still all start within
  about 17 minutes. `APP_MAX_CONCURRENT_TASKS` only queues them.
- Intake and Auto-Fix count apart: up to 3 plus 3 near the same time.
- Three oldest issues that keep failing transiently take every place, and
  nothing newer starts. Documented; removing their tier label unblocks.
- On upgrade, older open tier-labelled or `factory:queued` issues past the
  newest 100 become visible and can start. A setting of `0`, set to stop
  Auto-Fix, now stops intake too. Both are in the CHANGELOG.
- A volume without `flock` runs no round at all, now also for intake.
- While intake dispatches, a manual "check now" answers `busy`.
- A manual Start of a queued hard issue builds it while PFactory plans it.
- `from-issue` still does not see unstarted imported cards or `POST /tasks`
  specs.
- As before this change: when a queued issue has no spec under its own repo, a
  started intake spec with the same number from another repo of the project
  still stops self-heal. A manual Start or removing `factory:queued` unblocks.
- After a rename or transfer, `from-issue` and the hard route do not match an
  Auto-Fix or imported spec (its URL has the old name), so intake can build the
  issue again. A manual Start reuses the `gh<n>-` folder, unless the poller
  still watches the old name. Before this change `from-issue` matched none of
  these specs under any name.
- A manual Start after `gitRepo` moved to a different, unwatched repo reuses the
  old repo's `gh<n>-` spec, as before this change.
- Repo matching ignores the provider. `from-issue` refuses a prefix other than
  the project's provider, so this needs a project whose provider changed or
  cannot be derived: there a GitHub spec answers a GitLab or Azure DevOps
  reference of the same path. Comparing providers would need the manual start's
  unqualified `gitRepo` qualified, and a wrong guess there pays twice.
- A `deduplicated` answer with an Auto-Fix spec carries `af-<project>:<spec>`,
  not `<repo>#<n>`: it is the key that spec's own events carry
  (`read_issue_number` finds no number in it).
- #2546 merges after this and replaces the spec lookup, not the limit, lock or
  claim.
- An Auto-Fix start killed before it could set `startFailed`, or one that failed
  before this change, counts as a build. A manual Start runs it.
- An imported card with a saved task status counts as built.
- A listing is now up to 1000 issues every 30 s per watched GitHub repo, against
  the token's rate limit.
- GitLab and Azure DevOps list the newest 100 only.

## Verification

`tests/test_intake_round_limit.py`: 30 cases. On #2538's code 21 fail; the 9
that pass guard against skipping too much. The existing auto-fix, intake,
from-issue and delegation tests pass.
