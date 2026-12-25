---
status: draft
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
   `_poller_spec_counts`. No folder-name match.
   `services/auto_fix_service.py`: rename `start_auto_fix` to
   `_start_auto_fix`; new `start_auto_fix(project_id, issue_number, *, only_new=False)`
   takes `async with _one_delivery(project_id, issue_number)` (imported inside,
   from `server.routes.from_issue`); with `only_new`, when the number is in
   `_existing_issue_numbers` return
   `{"specId": None, "taskId": None, "status": "already-started"}`. Around the
   call: `_set_start_failed(project, number, True)` (with the projects
   reloaded) when it raises; it rewrites `startFailed` in the Auto-Fix specs of
   that number. It takes `only: str | None`, one spec folder. `_run_round` passes `only_new=True` and leaves
   an `already-started` result out of `started`.
   Add `_listed_repo(settings, project_path)` (`gitRepo`, else the checkout's)
   and use it in `_provider_for`. `_start_auto_fix` takes
   `_find_existing_spec(path, number, listed or None)`
   first, and the folder marker only when that is None. Then, when a spec was
   found, `_set_start_failed(project, number, False, only=spec_id)`; never
   before the lookup, or a never-started Auto-Fix spec wins over intake's build
   and is paid for again.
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
   `routes/auto_fix.py`, start route docstring, add: "503 while the same issue
   is being taken in by ``from-issue`` or another start." Same text in
   `openapi.yaml` (check with
   `APP_DISABLE_AUTH=true python scripts/generate-openapi-spec.py`: no diff).
   Tests: add to the new file: `_find_existing_spec` matches Auto-Fix's record,
   not another repo, issue 70 or a title that starts `gh7-`; an unbuilt imported
   card is still routed, a built one is not; another repo's #7 is still routed;
   a failed Auto-Fix start matches nothing and a retry does; a manual start
   ignores another repo's spec and prefers a built one to an imported card; no
   PFactory post for a hard issue already built; a round whose listing is stale
   starts nothing for an issue intake just wrote; a manual start reuses intake's
   spec; a refused claim gives 503 and no start; Auto-Fix skips queued issues
   always and tier-labelled ones only while the listed repo is watched.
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
   and before upgrading: `0` stops intake, and older labelled issues can start.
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

`pytest tests/test_intake_round_limit.py`: 20 cases, 16 red before (the other
four guard against skipping too much). Related files, new one included, pass
in the trial on `fix/2538-*` at 9cef9d48: 821 root, 808 web-server, 76 backend. `ruff check` and `ruff format --check` on changed
files.

## Rollback

Revert the commit. No schema change. `startFailed` stays in some
`requirements.json` files and old code ignores it. `waiting` and `busy`
exist only in the in-memory pass counts.

## Deviations

## Evidence

## Review triage
