---
status: approved
issue: 2546
intent: intent/2026-12-25-2546-one-spec-per-issue.md
---

# Spec: one issue gets one task (#2546)

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23.

New `apps/web-server/server/services/issue_specs.py`:

- `issue_specs(project_path)` returns `{number: [(spec id, repo)]}` in spec id
  order. Numbers come from `provenance.issue_number`,
  `metadata.githubIssueNumber`, `githubIssue.number`, `issue.number` and the
  anchored folder marker `NNN-(gh|mr|wi)<N>(-|end)`. An int or digit string
  counts. A bad file or field is skipped. The folder name counts only when no
  record gives a number (#2541: a title can look like a marker).
  `spec_marker` is the one marker pattern.
- The repo is the first of `provenance.repo`, `githubIssue.repo`,
  `githubIssue.url`, `issue.url`, else empty.
- `specs_of(found, number, repo)` drops specs of a known other repository.
- One comparison for every caller. `repo_form(value)` turns any stored or
  configured repository into `(provider, host, path)`: a plain or prefixed
  name, a URL or SSH address with or without a prefix, an issue URL (also with a
  query or fragment, or a GitHub API one), a nested GitLab group, an Azure
  address. `repo_id` (moved from `from_issue`) does the address part and drops
  an own base URL's subpath where the caller knows it. The provider is the
  prefix, else the cloud host's, else GitHub for a plain name; a self-hosted
  address has none. A work item or `api/v4/projects/<id>` address names no
  repository, so it never excludes.
- `same_repo` then matches: providers agree where both are known, hosts where
  both are given, and the paths are equal. A longer path matches only a bare
  name (one segment), or a plain path behind a self-hosted instance subpath.
  Watch-list checks (#2541) leave a plain name's provider open.
- `qualified_repo(repo, hint)` prefixes a declared or configured reference: its
  own prefix, else its host's provider, else the hint.

Callers: import passes the issue's URL; from-issue and intake pass the declared
repo as today; the Auto-Fix round passes each listed issue's URL.

`_find_existing_spec` takes its matches from this lookup and keeps the #2541
rules: a spec whose Auto-Fix start failed before any build does not count, and
`intake_only` counts from-issue's own record alone (its number an int or digit
string). A declared reference matches `provenance.repo` by `same_repo`. A built
match wins, then a started one.

Auto-Fix takes that spec for the listed repo (qualified with the project's
provider when bare), else a spec folder named for the issue unless it is of
another watched repo (#2541). With no listed repo, a manual start fetches the
issue for its URL, when a spec records a repo, and the marker folder check takes
the repo from that URL: only a watched other repo is left out, so a renamed one
is still reused. A `gitRepo` written as an address is listed by its path, without
its prefix. The round also skips a number
`specs_of` finds for the listed issue's URL.

From-issue, imported card: `_start_was_lost` is also true for a card with
`source: github`, a `githubIssue` record and no build record. The intake poller
so sends it. From-issue then writes its spec into the card's folder: `_write_spec`
keeps the card's title, description and other keys (also its issue URL, labels
and repo when the request has none), and starts it as a new build.

The takeover happens only when `prior_build` says the card never had a job.
With a live or ended job row nothing is rewritten: the request goes the #2496
lost-start way, which answers "existing" for a live build and 409 for an ended
one.

The request's tier sets the model and planning, over a model saved on the card.
`_start_build` no longer forces past plan review when the task asks for it
(`should_pass_force`).

The card's text wins over the issue's current text. It may be the older text.

The intake poller's fallback for a renamed repository stays as #2541 made it
(`intake_only`), and an imported card still counts as built only once it has a
build record.

## Alternatives rejected

- Return the card as a duplicate: the intake label would then do nothing.
- Start the card through the lost-start retry: a card has no `spec.md` and no
  execution profile, so the run fails or ignores the tier.
- Write `provenance` from import and Auto-Fix: older specs stay invisible.
- Put the lookup in `from_issue.py`: services would import a route.

## Risks

- After a repository rename or transfer, older import and Auto-Fix specs record
  the old URL and no longer count. An open issue among them can be built again. The
  Auto-Fix round then makes a new spec; it does not restart the old one.
- A manual start with no listed repository needs the provider to answer.
- A spec folder named for the issue, of a repository intake does not watch, is
  reused by Auto-Fix: it may be a renamed one (#2541).
- A plain path behind a self-hosted URL may be an instance subpath, so
  `team/repo` still matches `https://host/org/team/repo`.
- One self-hosted instance reached under two host names (web and SSH) reads as
  two repositories when both sides are full addresses.
- A self-hosted host names no provider, so its URL can match a reference of
  another provider with the same project path.
- An unbuilt Auto-Fix or `POST /api/tasks` spec counts as existing, so the
  intake label does not build it (before, it built a second spec for Auto-Fix).
  The way out is to press Start on the task.
- `POST /api/tasks`, create-and-run, from-plan and the project create-task
  route do no lookup and can still create a second task.
- A from-issue request with no repo matches any spec with that number, as today.
- A UI Start of a card at the same moment as the intake dispatch: from-issue
  takes a claim, a UI Start does not. The card's records could be rewritten just
  after it started. `_start_build` still starts nothing over a live build.
- A card with any saved status counts as built, so it is not started.
- Each lookup reads every spec of the project, once per imported
  issue, per Auto-Fix round and per started issue.

## Verification

- O1: `tests/test_one_spec_per_issue.py`, record cases and the Auto-Fix case.
- O2: the same file, imported card and intake label cases.
- O3: the same file, bad file case and the string number case.
- O4: the same file, repository and provider table, and the import, Auto-Fix
  round, marker folder, repository form table, repository address and bare GitLab
  repo cases, and
  `tests/test_intake_round_limit.py` for the intake fallback.
- O5: the same file, ended job, live job and plan review cases.
