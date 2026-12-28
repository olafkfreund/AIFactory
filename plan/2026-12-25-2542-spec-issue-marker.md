---
status: approved
issue: 2542
tiers:
  1: "standard - one match in the issue import route, with a new regression test"
  2: "light - one changelog entry"
reviewers:
  - agy (plan) # another provider reads the plan against the code
  - agy (diff) # another provider checks the diff against the plan
files:
  - apps/web-server/server/routes/github.py
  - tests/test_spec_issue_marker.py
  - CHANGELOG.md
  - plan/2026-12-25-2542-spec-issue-marker.md
dependencies: []
---

# Plan: issue import takes a spec for an issue only by its own marker

Implement only after #2538 is merged into `dev`, on a branch that holds it.

## Why

The issue reports two faults in Auto-Fix. Both are true on `dev` before #2538
(reproduced with tests). #2538 fixes both for Auto-Fix
(`services/auto_fix_service.py`):

- `_existing_issue_numbers` and `start_auto_fix` match the marker only right
  after the spec number (`\d+-(gh|mr|wi)N`).
- `_existing_issue_numbers` also reads `provenance.issue_number`,
  `metadata.githubIssueNumber` and `githubIssue.number` from
  `requirements.json`. A bad value is ignored.
- Its tests are in `tests/test_auto_fix_round_limit.py`.

One place still has the first fault. `_existing_spec_for_issue` in
`routes/github.py` (the `POST .../issues/import` route) tests
`f"-gh{number}-" in d.name`. With a spec `001-gh7-bump-gh2-actions`, importing
issue 2 answers "skipped" and names issue 7's spec. Issue 2 is never imported.

No other code reads an issue number from a spec name.

## Proposed outcome

- **O1.** Importing a GitHub issue is skipped only for a spec whose own marker
  is that issue. A second import of the same issue is still skipped.

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23.

- `_existing_spec_for_issue` uses `re.match(rf"\d+-gh{number}-", d.name)`, the
  same match `start_auto_fix` uses. `re` is already imported.
- Specs made by older versions are all named `NNN-gh{N}-{slug}`, so they are
  still found.
- No shared helper: none exists, and the three places need different matches
  (any prefix and number; one prefix and number; `gh` and number).
- The import route does not start reading `requirements.json`. The issue is
  about Auto-Fix paying twice; import creates a task and starts no run.
- No guide or API description covers this match. The changelog is the only
  documentation.

Follow-up, not in this plan (older than it, not made worse; found by reading
the code, not tested): the other "does a spec exist" checks do not see each
other's records, so a second spec for one issue stays possible outside the
Auto-Fix poll.

- Import looks only at spec names, so it misses a from-issue or `POST /tasks`
  spec named `NNN-slug`.
- `_find_existing_spec` (`routes/from_issue.py`, also used by
  `services/intake_poller.py`) reads only `provenance.issue_number`, so it
  misses an imported spec (`githubIssue.number`).
- `start_auto_fix`, also used by the manual
  `POST .../auto-fix/{issueNumber}/start`, reuses a spec only by its name, so
  it misses a from-issue or `POST /tasks` spec named `NNN-slug`.

One follow-up should cover all three lookups. It could reuse the three
`requirements.json` keys that `_existing_issue_numbers` reads.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 own marker only, repeat import still skipped | `tests/test_spec_issue_marker.py` | pre-merge |

## Steps

1. `tests/test_spec_issue_marker.py` (new): a spec
   `001-gh7-bump-3-gh2-actions` (the `3-gh2-` also catches an unanchored
   `re.search`) and a spec `001-gh23-other` (catches a match that
   drops the hyphen after the number), a stubbed `run_gh_command` for issue 2, and two
   calls of `github.import_github_issues`. Both answer `002-gh2-two`; only the
   second is `skipped`. See it fail. Then, in
   `apps/web-server/server/routes/github.py`, `_existing_spec_for_issue` (about
   line 1930), replace

   ```python
   if d.is_dir() and f"-gh{number}-" in d.name:
   ```

   with

   ```python
   if d.is_dir() and re.match(rf"\d+-gh{number}-", d.name):
   ```

   Trap: the test must put `apps/web-server` on `sys.path` itself, as
   `tests/test_auto_fix_round_limit.py` does.
   Check: the new test passes.
2. `CHANGELOG.md`, `[Unreleased]`, `### Fixed`:

   > Importing a GitHub issue no longer skips it because another task has `gh`
   > and the same number in its title. Only the marker right after the spec
   > number counts, as in Auto-Fix (#2542).

   and a second entry, because the #2538 entry does not mention the first
   fault of this issue:

   > Auto-Fix likewise no longer skips issue 2 because the title of another
   > task holds `gh2` (#2542).

   The PR says that #2538 carries the Auto-Fix code and tests for #2542.

   Check: `git diff CHANGELOG.md`.

## Tests

From the repo root, with a temporary `HOME`:

```
pytest tests/test_spec_issue_marker.py tests/test_auto_fix_round_limit.py \
  tests/test_pfactory_epics.py tests/test_pfactory_import.py \
  tests/test_originator_intake.py tests/test_backlog_ingestion_e2e.py
ruff check apps/web-server/server/routes/github.py tests/test_spec_issue_marker.py
ruff format --check apps/web-server/server/routes/github.py tests/test_spec_issue_marker.py
```

## Rollback

Revert the commit. No data or setting changes.

## Deviations
- The match splits the folder name instead of using a regular expression: CodeQL flags a pattern built from a request value.

## Evidence

- 1 red: `pytest tests/test_spec_issue_marker.py` with the new test on dev's code → 1 failed
- 1: `pytest tests/test_spec_issue_marker.py` → 1 passed
- 1: `pytest` on the tests/ files that name routes.github or import_github → 215 passed
- 1: `pytest` on the apps/web-server/tests files that name github → 1946 passed, 1 skipped
- 2: CHANGELOG.md
- O1: `pytest tests/test_spec_issue_marker.py` → 1 passed

## Review triage

- agy-plan r1: 1 finding
- agy-plan r1 F1 an unused parameter in the test helper => fixed (tests/test_spec_issue_marker.py)
- agy-diff r1: 0 findings
