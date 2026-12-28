---
status: approved
issue: 2546
spec: spec/2026-12-25-2546-one-spec-per-issue.md
tiers:
  1: "heavy - money: which issue counts as already built"
  2: "heavy - money: an imported card becomes a paid build"
  3: "light - changelog, environment reference and API description"
reviewers:
  - agy  # plan review; the repository match and the card takeover, before approval
  - agy  # diff review; provider other than the implementer
files:
  - intent/2026-12-25-2546-one-spec-per-issue.md
  - spec/2026-12-25-2546-one-spec-per-issue.md
  - plan/2026-12-25-2546-one-spec-per-issue.md
  - apps/web-server/server/services/issue_specs.py
  - apps/web-server/server/services/auto_fix_service.py
  - apps/web-server/server/routes/github.py
  - apps/web-server/server/routes/from_issue.py
  - apps/web-server/server/services/intake_poller.py
  - tests/test_one_spec_per_issue.py
  - tests/test_from_issue_repo_binding.py
  - apps/web-server/openapi.yaml
  - docs/docs/environment-reference.md
  - CHANGELOG.md
dependencies: []
---

# Plan: one issue gets one task (#2546)

Decided by the manager on the owner's pre-approval of 2026-12-23.

Import, from-issue, the intake poller and Auto-Fix each look for an issue's spec
in their own way, so one issue can get two tasks and two paid builds. All of
them now read the records through one function.

Builds on #2541, #2542 and #2551, which merge first. Line numbers are of this
change on top of them. Already there, so not repeated here: the start claim and
startFailed handling, `intake_only` for the intake poller's renamed-repository
fallback, the watched-repository
rule of the manual start, and `_has_build_records`.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 No second spec for an issue, however each was made | tests/test_one_spec_per_issue.py | pre-merge |
| O2 An unbuilt imported card is built in place | tests/test_one_spec_per_issue.py | pre-merge |
| O3 Older specs are found and a bad value hides nothing | tests/test_one_spec_per_issue.py | pre-merge |
| O4 Another repository or provider is not a match, however its address is written | tests/test_one_spec_per_issue.py | pre-merge |
| O5 A takeover starts no second build and skips no plan review | tests/test_one_spec_per_issue.py | pre-merge |

## Steps

1. One lookup. Write `tests/test_one_spec_per_issue.py` first.
   New `apps/web-server/server/services/issue_specs.py`:
   `issue_specs(project_path)` returns `{number: [(spec id, repo or "")]}` in
   spec id order; `specs_of(found, number, repo)` returns spec ids, without
   those of a known other repository; `spec_marker(name)` is the one pattern
   `\d+-(gh|mr|wi)(\d+)(?:-|$)`.
   - Numbers: `provenance.issue_number`, `metadata.githubIssueNumber`,
     `githubIssue.number`, `issue.number`; the folder marker only when those
     give none. Take an int or digit string, not a bool. A bad file or field is
     skipped.
   - Repo: first non-empty string of `provenance.repo`, `githubIssue.repo`,
     `githubIssue.url`, `issue.url`.
   - Match, one comparison for every caller, ignoring case:
     `repo_form(value, bare=)` gives `(provider, host, path)` of a name,
     prefixed name, URL or SSH address (prefixed or not), issue URL (query,
     fragment, `api.github.com/repos/`, `/api/v3/repos/`), nested group or Azure
     address. It uses `repo_id`, moved here from `from_issue.py`, which now
     drops a provider prefix, query and fragment too. Work item and
     `api/v4/projects/` addresses name none and exclude nothing.
     `same_repo(one, other, bare=)`: known providers and given hosts agree, paths
     are equal; a longer path only for a one-segment name, or a plain path behind
     a self-hosted subpath. `qualified_repo(repo, hint)`: prefix, else cloud
     host, else hint. `issue_repo(url)` returns an issue page URL without the
     tail, else None.
   Callers:
   - `routes/from_issue.py`: `_find_existing_spec` (line 509) takes its matches
     from `issue_specs`, filters with `specs_of`, keeps the `intake_only` and
     startFailed rules, and prefers a built, then a started match.
     `_poller_spec_counts` and `_same_repo` are deleted; `_url_names_other_repo`
     and `_spec_is_of_another` call `same_repo` with `bare=""`. `_declared_repo`
     is `qualified_repo`. Intake's own record is an int or digit string;
     `_spec_is_of_another` compares numbers the same way.
   - `services/intake_poller.py`: `_declared_ref` is `qualified_repo`;
     `_route_hard` passes it to the lookup whole; `owns_issue` uses `same_repo`.
   - `services/auto_fix_service.py`: `_existing_issue_numbers` is deleted. The
     round (line 390) skips `specs_of(found, number, iss.url)` or `_marker_spec`
     (line 554, the watched-repository loop, now on `spec_marker`).
     `_spec_to_start` (line 578) is async: `_find_existing_spec` with the listed
     repo (qualified when bare and not GitHub), else the fetched issue's URL
     when a spec records a repo; then `_marker_spec`, which without a listed
     repo takes `issue_repo` of that URL (the round: of `iss.url`).
     `_listed_repo` reduces a `gitRepo` address to its path (`repo_id`), without
     a provider prefix. The `only_new` check
     (line 516) asks it too.
   - `routes/github.py`: `_existing_spec_for_issue` (line 1929) takes the
     issue's URL and uses `specs_of`.
   Traps: `_find_existing_spec` is also the intake poller's lookup.
   `issue_specs.py` imports nothing from `apps/backend`.
2. Imported card. `routes/from_issue.py`:
   - `_is_imported_card(requirements)`: `source == "github"` and a `githubIssue`
     object. `_read_requirements(spec_dir)`: the dict, or empty.
   - `_start_was_lost` (line 596): true also for such a card with no build
     record. So the intake poller sends it.
   - `_ingest_issue` (line 716): a found, unbuilt card is not answered as a
     duplicate; fall through and use its id instead of `get_next_spec_id`. The claim of `_one_delivery` already covers this. Take a card
     over only when `agent_service.prior_build(task_id)` is None; with "live" or
     "ended" leave it to the existing dedup path, which answers or 409s.
   - `_start_build` (line 877): `force=skip_planning and should_pass_force(spec_dir,
     False)`, so a task that asks for plan review still gets it.
   - `_write_spec` (line 370): over a card, keep its `title`,
     `description` and other keys, its `originator` when the new one is empty,
     and each `githubIssue` value the request leaves empty (URL, labels, repo).
     The request's tier sets the model and planning.
3. Documents. `CHANGELOG.md`: a bullet under Unreleased, Fixed.
   `docs/docs/environment-reference.md`: a paragraph in the `from-issue` section
   on one task per issue. It must say that `POST /api/tasks` and the other
   create routes do not check,
   that the card's saved text is built, and that an unbuilt Auto-Fix or POST
   task needs Start. `apps/web-server/openapi.yaml` and the two docstrings
   it comes from: from-issue and GitHub import.

## Tests

`pytest tests/test_one_spec_per_issue.py`: 82 cases, including one table of
repository forms; the cases added after the second review fail without its
fix (28). Also the root test files that name the changed modules (this covers
`test_intake_round_limit.py`, `test_auto_fix_round_limit.py` and
`test_spec_issue_marker.py`) and the matching `apps/web-server` files.
`ruff format`, `ruff check` with `standards/ruff.toml` and `mypy --strict` on the
changed files: no new finding. CI's ratchet runs after committing, against
`origin/dev`. Run with a temporary `HOME`.

Known limits: `POST /api/tasks`, create-and-run, from-plan and the project
create-task route (`routes/projects.py`) do no lookup. An unbuilt Auto-Fix or
POST task is not built by the intake label. A plain `team/repo` still matches a
self-hosted URL `…/org/team/repo`, which may be an instance subpath. One
self-hosted instance under two host names (web and SSH) reads as two
repositories when both sides are full addresses.

## Rollback

Revert the commit. No schema or data change. A card already taken over stays an
ordinary from-issue spec, which old code reads.

## Deviations
- #2542 merged first and fixed the same lookup in `routes/github.py`; the shared lookup replaces it, its tests still pass.
- `docs/docs/compliance/autonomy-matrix.md` and `docs/static/compliance/autonomy-matrix.json` were generated again: they count one module more.
- The provider prefix is matched without spaces in the pattern (CodeQL: slow on long runs of spaces); the text is stripped before and after instead.

## Evidence

- 1 red: `pytest tests/test_one_spec_per_issue.py` with the new tests on dev's code, a stub for the missing module → 47 failed, 35 passed
- 1: `pytest tests/test_one_spec_per_issue.py` → 82 passed
- 1: `pytest` on the tests/ files that name auto_fix, from_issue, intake, delegation or the GitHub routes → 909 passed
- 2 red: `pytest tests/test_one_spec_per_issue.py` with the new tests on dev's code, a stub for the missing module → 47 failed, 35 passed
- 2: `pytest tests/test_one_spec_per_issue.py` → 82 passed
- 2: `pytest` on apps/web-server/tests → 3025 passed, 1 skipped
- 3: CHANGELOG.md
- 3: docs/docs/environment-reference.md
- 3: apps/web-server/openapi.yaml
- O1: `pytest tests/test_one_spec_per_issue.py` → 82 passed
- O2: `pytest tests/test_one_spec_per_issue.py` → 82 passed
- O3: `pytest tests/test_one_spec_per_issue.py` → 82 passed
- O4: `pytest tests/test_one_spec_per_issue.py` → 82 passed
- O5: `pytest tests/test_one_spec_per_issue.py` → 82 passed

## Review triage

- agy-plan r1: 6 findings
- agy-plan r1 F1 [blocker] repository URL in gitRepo matches every repository's specs => fixed (apps/web-server/server/services/auto_fix_service.py)
- agy-plan r1 F2 [blocker] nested GitLab path matches a shorter reference by suffix => fixed (apps/web-server/server/services/issue_specs.py)
- agy-plan r1 F3 no listed repo lets marker fallback take another repo's folder => fixed (apps/web-server/server/services/auto_fix_service.py)
- agy-plan r1 F4 Auto-Fix round test never matches a real issue URL => fixed (tests/test_one_spec_per_issue.py)
- agy-plan r1 F5 github: prefix compares unequal to the bare reference => fixed (apps/web-server/server/services/issue_specs.py)
- agy-plan r1 F6 digit-string issue number is not intake's own record => fixed (apps/web-server/server/routes/from_issue.py)
- agy-plan r2: 3 findings
- agy-plan r2 F1 [blocker] Intake hard route drops URL host and provider: duplicate or suppressed planning => fixed (apps/web-server/server/services/issue_specs.py)
- agy-plan r2 F2 Non-page or provider-prefixed repository addresses match every repository, or misparse => fixed (apps/web-server/server/services/issue_specs.py)
- agy-plan r2 F3 Nested GitLab group matches a different shorter group by path suffix => fixed (apps/web-server/server/services/issue_specs.py)
- agy-diff r1: 0 findings
