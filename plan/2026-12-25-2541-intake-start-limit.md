---
status: approved
issue: 2541
spec: spec/2026-12-25-2541-intake-start-limit.md
author: olafkfreund
tiers:
  1: "heavy - money and concurrency: how many paid runs one intake pass starts, and the lock"
  2: "heavy - money and concurrency: no issue is paid for twice"
  3: "light - changelog, guides and env example"
reviewers:
  - agy  # plan review; the limit and the claim, before approval
  - agy  # diff review; provider other than the implementer
files:
  - intent/2026-12-25-2541-intake-start-limit.md
  - spec/2026-12-25-2541-intake-start-limit.md
  - plan/2026-12-25-2541-intake-start-limit.md
  - apps/backend/intake/poller.py
  - apps/web-server/server/services/intake_poller.py
  - apps/web-server/server/services/auto_fix_service.py
  - apps/web-server/server/routes/from_issue.py
  - apps/web-server/server/routes/auto_fix.py
  - apps/web-server/server/config.py
  - apps/web-server/openapi.yaml
  - apps/web-server/.env.example
  - docs/docs/concepts/portal-clones.md
  - docs/docs/environment-reference.md
  - CHANGELOG.md
  - tests/test_intake_round_limit.py
  - tests/test_auto_fix_round_limit.py
  - tests/test_auto_fix_review_gate.py
  - tests/test_backlog_ingestion_e2e.py
  - tests/test_delegation_v1b.py
  - tests/test_kubejob_delegation.py
  - apps/web-server/tests/test_delegation_queue.py
  - apps/web-server/tests/test_pause_copilot_guard.py
dependencies: []
---

# Plan: the intake poller starts a limited number of runs, none twice (#2541)

Start only after #2538 (`fix/2538-*`) is on `dev`. Line numbers are with it
applied. Decisions below were made by the manager on the owner's pre-approval of
2026-12-23.

Today one intake pass dispatches every listed `factory:<tier>` issue (up to 100
per repo, newest first) and takes no Auto-Fix lock. `from-issue` does not see
Auto-Fix's spec (the number is under `requirements.issue.number`), and
Auto-Fix does not see a hard issue that PFactory is planning, so one issue can
be paid for twice.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 At most 3 per intake pass and project, oldest first, changeable | tests/test_intake_round_limit.py | pre-merge |
| O2 The rest wait for later passes and are counted | tests/test_intake_round_limit.py | pre-merge |
| O3 An intake pass and an Auto-Fix round never run at once | tests/test_intake_round_limit.py | pre-merge |
| O4 No issue is started by both sides | tests/test_intake_round_limit.py | pre-merge |

## Steps

1. Limit and lock.
   `apps/backend/intake/poller.py`: `PollerDeps` (line 84) gains
   `max_starts: int | None = None` and
   `round_lock: Callable[[RepoConfig], AbstractContextManager[object]] = contextlib.nullcontext`.
   `process_issue` (line 125) gains keyword `may_route: bool = True`; after the
   tier-label check and before `mark_processed`, return `"waiting"` when False.
   `poll_once` (line 252): add counts `waiting` and `busy`; keep
   `started: dict[str, int]` per `project_id` for the whole pass; after the
   fetch, run the issue loop inside `with deps.round_lock(cfg):`, and on any
   exception there log a warning and count `busy`. Move the loop to
   `_process_repo`: issues sorted by number; `may_route` is True while
   `started[project_id] < max_starts`; `routed` and `transient` add one.
   `services/auto_fix_service.py`: move #2538's list limit and its comment from
   `check_new_issues` into `open_issue_limit(provider_type) -> int` (100 for
   `gitlab` and `azure_devops`, else 1000). Add
   `round_lock(project_path)` returning
   `_InboxLock(project_path / ".aifactory" / "auto_fix", timeout=0)` and use it
   in `check_new_and_start_all`.
   `services/intake_poller.py`: `_fetch_issues` (line 214) passes
   `limit=open_issue_limit(_declared_ref(cfg).partition(":")[0])`. Add
   `_round_lock(cfg)`: `round_lock(_resolve_project_path(cfg.project_id))`,
   raising `ProjectMissingError` when the path is None. `build_deps` (line 480)
   passes `max_starts=get_settings().AUTO_FIX_MAX_STARTS_PER_ROUND` and
   `round_lock=_round_lock`.
   Tests, new file `tests/test_intake_round_limit.py`: a real `build_deps()`
   with a fake provider and `_post_json`, temp processed store; ten issues
   listed newest first give 1-3 with `waiting` 7, then 4-6; two repos of one
   project share the limit; limit 1 starts one; a post that times out counts
   against the limit; 150 issues with a provider that
   honours `filters.limit` still give 1-3; nothing is posted while the lock is
   held, and the next pass posts.
   Verify: `pytest tests/test_intake_round_limit.py tests/test_intake_poller.py tests/test_intake_poller_service.py`
   (red first).
   Deps: none
   Traps: tests need a temp HOME. Patch `get_settings()` attributes, not env:
   the settings object is cached.
   Skills: none
2. No issue twice.
   `routes/from_issue.py`: add `_same_repo(one, other)` (compare
   `_repo_id(project_of(ref))[1]`, a bare name also matching the tail),
   `_url_names_other_repo(url, repo_ref)` (False with no ref, no `://`, or an
   Azure work item URL; else `/path/` not in the unquoted, lowercased URL) and
   `_poller_spec_counts(spec_dir, requirements, issue_number, repo_ref)`: the
   record is `issue` (Auto-Fix) or `githubIssue` (import), number equal and not
   a bool, URL not another repo's; Auto-Fix's counts when not `startFailed` or
   `_has_build_records`; an import only with build records.
   `_find_existing_spec` (line 451): the provenance branch compares with
   `_same_repo` and rejects a boolean (`True == 1`, #2538's
   `test_a_bad_provenance_number_hides_no_issue`); else ask
   `_poller_spec_counts`, unless the new keyword `intake_only` is set. No
   folder-name match.
   Add `_spec_is_of_another(spec_dir, issue_number, repo_ref, watched)`: True
   when the spec's `issue`, `githubIssue` or `provenance` record names another
   number, or a repo that is not `repo_ref` and is in `watched`; False when it
   records none or cannot be read. An unwatched other name may be a rename, so
   it is not skipped: a skip there would pay for the issue twice.
   `services/auto_fix_service.py`: rename `start_auto_fix` to
   `_start_auto_fix(project_id, issue_number, claimed: list[str])`; new
   `start_auto_fix(project_id, issue_number, *, only_new=False)` takes
   `async with _one_delivery(project_id, issue_number)` (imported inside, from
   `server.routes.from_issue`); with `only_new`, when the number is in
   `_existing_issue_numbers` return
   `{"specId": None, "taskId": None, "status": "already-started"}`.
   `_set_start_failed(project, number, failed, only) -> bool` writes the
   top-level key `startFailed` of one Auto-Fix spec's `requirements.json` and
   says whether it changed. `_start_auto_fix` puts into `claimed` only the spec
   this call starts for the first time: one it just wrote, or one it took out of
   `startFailed`. When the call raises, only those are marked again, never
   another repo's spec or one started earlier (a delegated spec has no build
   record). `_run_round` passes `only_new=True` and leaves an `already-started`
   result out of `started`.
   Add `_listed_repo(settings, project_path)` (`gitRepo`, else the checkout's)
   and use it in `_provider_for`. `_start_auto_fix` takes
   `_find_existing_spec(path, number, listed or None)` first, and the folder
   marker (#2538's integer compare, no pattern built from the number) only when
   that is None, skipping folders for which `_spec_is_of_another`, with
   `watched` from the new `intake_poller.watched_repos(project_id)` (the repos
   of this project in `_watch_state`; imported inside). Then, when a
   spec was found, `_set_start_failed(..., False, only=spec_id)`; never before
   the lookup, or a never-started Auto-Fix spec wins over intake's build and is
   paid for again.
   `check_new_issues`: skip an issue when
   `owns_issue(project_id, repo, labels)` (imported inside from
   `.intake_poller`), `repo` from `_listed_repo`.
   `services/intake_poller.py`: add `owns_issue`: True for a `factory:queued`
   label (any case); False without a tier label or when the project is not
   watched; else True when the repo is unknown or a watched repo of the project
   is `_same_repo` as it. Import `classify_tier` beside `Tier`.
   `_route_hard` (line 383): first, when the project path exists,
   `_find_existing_spec(path, issue.number, _declared_ref(cfg))` finds a spec
   and it is not `_start_was_lost`, log it and return without posting.
   `_build_exists`: when the repo-scoped lookup finds nothing (renamed repo),
   ask `_find_existing_spec(path, number, intake_only=True)`, and in both cases
   a spec that `_start_was_lost` is not a build. So another repo's Auto-Fix or
   imported spec strands no lost start.
   `routes/auto_fix.py`, start route docstring, add: "503 while the same issue
   is being taken in by ``from-issue`` or another start." Same text in
   `openapi.yaml` (check with
   `APP_DISABLE_AUTH=true python scripts/generate-openapi-spec.py`: no diff).
   #2546 merges after this one. Its `services/issue_specs.py` replaces the
   lookup here: the body of `_find_existing_spec` with `intake_only`,
   `_same_repo`, `_url_names_other_repo`, `_poller_spec_counts`,
   `_spec_is_of_another`, the folder-marker loop and the `_build_exists`
   fallback. #2546 must keep what the tests below pin, `startFailed` and "an
   imported card counts only once built" included. The limit, the lock, the
   claim, `owns_issue` and `watched_repos` stay.
   Tests: add to the new file: `_find_existing_spec` matches Auto-Fix's record,
   not another repo, issue 70 or a title that starts `gh7-`; an unbuilt imported
   card is still routed, a built one is not; another repo's #7 is still routed;
   a failed Auto-Fix start matches nothing and a retry does; a manual start
   ignores another repo's spec and prefers a built one to an imported card; no
   PFactory post for a hard issue already built; a round whose listing is stale
   starts nothing for an issue intake just wrote; a manual start reuses intake's
   spec; a manual start after a failed one keeps the build intake made since; a
   refused claim gives 503 and no start; Auto-Fix skips queued issues always and
   tier-labelled ones only while the listed repo is watched; another repo's
   Auto-Fix or imported spec, and a lost start under an old repo name, are not a
   build; a lost intake start of a hard issue is still sent to PFactory; limit 0
   posts nothing; a manual start never takes another repo's or issue's `gh7-`
   folder; a failed start marks neither another repo's spec nor one started
   earlier; a manual start after a repo rename reuses the built spec.
   Limits kept on purpose (spec, Risks): `from-issue` does not match a spec under
   an old repo name; repo matching ignores the provider; do not pass `repo_ref`
   to the dedup answer's `correlation_key`, the `af-` key is the one that spec's
   events carry.
   The claim is new for these fakes, so give each
   `claim_fixer`: `AsyncMock(return_value=AsyncMock())` in
   `test_auto_fix_round_limit.py`, `test_auto_fix_review_gate.py`,
   `test_delegation_v1b.py` (three places) and, inside
   `test_start_and_auto_fix_answer_what_the_runner_says`,
   `test_kubejob_delegation.py`; a `claim_fixer` method on `_StubAgent` in
   `test_backlog_ingestion_e2e.py`. Under `apps/web-server/tests`: the same in
   `test_delegation_queue.py`, and in `test_pause_copilot_guard.py`
   (`test_auto_fix_records_no_admission_for_a_paused_spec`).
   Verify: the new file and every test file under `tests/` and
   `apps/web-server/tests/` that mentions `auto_fix`, `intake`, `from_issue`,
   `backlog_ingestion` or `delegation`.
   Deps: 1
   Traps: do not import `repo_ref` in `auto_fix_service` (a new strict-mypy
   error). `intake_poller` puts `apps/backend` on `sys.path`, so keep
   `classify_tier` there; importing `pfactory` in `auto_fix_service` adds a
   strict-mypy error, which the ratchet refuses. Route modules are imported
   inside functions.
   Skills: none
3. Documents. `CHANGELOG.md`: a bullet after #2538's: the limit per pass, the
   shared lock, what each side now leaves alone, 1000 issues, the 503, that
   failing oldest issues can hold every place, the GitLab and Azure DevOps 100,
   what a repository rename does, and before upgrading: `0` stops intake, and
   older labelled issues can start.
   `docs/docs/environment-reference.md`: the
   `APP_AUTO_FIX_MAX_STARTS_PER_ROUND` row covers intake; a paragraph under the
   Intake poller table (limit, order, pass interval, busy, watched labels).
   `docs/docs/concepts/portal-clones.md`, the #2538 paragraph: which labelled
   issues a poll leaves to intake, and that a `factory:failed` one needs a
   manual Start or removal of the tier label. In `environment-reference.md`
   also: the limit is per pass in each replica, and a pass reads up to 1000
   issues (about 10 requests) per watched GitHub repo, GitLab and Azure DevOps
   see the newest 100 only, and failing oldest issues hold every place (log
   `intake transient failure`; remove their tier label). `apps/web-server/.env.example` and the
   `config.py` comment: the setting covers both.
   Verify: read the diff; `git diff --stat` lists only the files above.
   Deps: 2
   Skills: none

## Tests

`pytest tests/test_intake_round_limit.py`: 30 cases; on #2538's code
(77342f74) 21 fail, and the 9 that pass guard against skipping too much. The
related files of step 2's Verify pass in the trial: 674 root (new file
included), 526 web-server (`--asyncio-mode=auto` when run from
`apps/web-server`). `ruff check` and `ruff format --check` on changed files.

## Rollback

Revert the commit. No schema change. `startFailed` stays in some
`requirements.json` files and old code ignores it. `waiting` and `busy`
exist only in the in-memory pass counts.

## Deviations
- #2555 merged first. A delegation that fails is never marked `startFailed`: its planner may have run, so intake must not pay for a second one; a person starts it again (`auto_fix_service.py`, `tests/test_intake_round_limit.py`). `tests/test_delegation_planner_failure.py` gets the claim its stand-in lacked.

## Evidence

- 1 red: `pytest tests/test_intake_round_limit.py` with the new test on dev's code → 21 failed, 9 passed
- 1: `pytest tests/test_intake_round_limit.py` → 30 passed
- 1: `pytest` on the tests/ files that name auto_fix, intake, from_issue, backlog_ingestion or delegation → 695 passed
- 1: `python scripts/cq_ratchet.py` with ruff and mypy → 0 regressed
- 2 red: `pytest tests/test_intake_round_limit.py` with the new test on dev's code → 21 failed, 9 passed
- 2: `pytest apps/web-server/tests` → 2994 passed, 1 skipped
- 3: CHANGELOG.md
- 3: docs/docs/environment-reference.md
- O1: `pytest tests/test_intake_round_limit.py` → 30 passed
- O2: `pytest tests/test_intake_round_limit.py` → 30 passed
- O3: `pytest tests/test_intake_round_limit.py` → 30 passed
- O4: `pytest tests/test_intake_round_limit.py` → 30 passed

## Review triage

- agy-plan r1: 4 findings
- agy-plan r1 F1 [blocker] self-heal fallback lets another repo's spec, or a lost renamed-repo spec, strand a lost start => fixed (apps/web-server/server/services/intake_poller.py `_build_exists` and `intake_only` in apps/web-server/server/routes/from_issue.py; tests/test_intake_round_limit.py. Another repo's intake-provenance spec still answers the fallback, as on dev: see open points)
- agy-plan r1 F2 manual start's folder-marker fallback takes another repo's gh7- spec => fixed (`_spec_is_of_another` in apps/web-server/server/routes/from_issue.py, used in apps/web-server/server/services/auto_fix_service.py; another repo is now skipped only when the poller watches it for the project, so a renamed repo's build is reused and not paid for again. An unwatched other repo is taken as this one, as on dev. It also skips a title marker that records another issue)
- agy-plan r1 F3 a failed start marks startFailed on every Auto-Fix spec of the number; key location unspecified => fixed (apps/web-server/server/services/auto_fix_service.py marks only the spec this call starts for the first time; the plan says the key is top-level in requirements.json)
- agy-plan r1 F4 three behaviours lack a named test => fixed (tests/test_intake_round_limit.py adds the lost hard-issue route and limit 0; manual start after a failed one was already covered by test_a_manual_start_after_a_failed_one_keeps_intakes_build)
- agy-diff r1: 3 findings
- agy-diff r1 F1 a spec without a URL hides the repository its provenance names => fixed (apps/web-server/server/routes/from_issue.py)
- agy-diff r1 F2 a failed event marks a running build as not started => fixed (apps/web-server/server/services/auto_fix_service.py)
- agy-diff r1 F3 the skipped round is not checked as busy => fixed (tests/test_intake_round_limit.py)
