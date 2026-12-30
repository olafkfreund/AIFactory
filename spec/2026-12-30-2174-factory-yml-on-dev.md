---
status: approved
issue: 2174
intent: intent/2026-12-30-2174-factory-yml-on-dev.md
---

# Spec: onboard a repository by `.factory.yml`, on today's dev

## Design

Port the reviewed code of PR #2306 (head `97774e466`, merge base `ab8185669`)
onto dev. Its design holds (spec `2026-12-05-2174-factory-yml-onboarding`, D1
to D4 and D6). It changes in these places only.

- **D1. Schema.** `project` is a new required key: the AIFactory project id,
  matching `^[A-Za-z0-9_-]{1,64}$`. All other keys and rules are as before.
- **D2. Discovery.** One decision per repository. Candidates are the projects
  whose `repo_identity` is that repository and that have a primary repository
  row not in conflict. The file is read once, with the first candidate that can
  read it. The answer replaces anything kept from earlier passes. The
  repository is onboarded for project P only when the file says `project: P`,
  P is a candidate, and the check `/api/tasks/from-issue` uses
  (`_check_declared_repo`) accepts the repository for P. Otherwise it is not
  onboarded, with one warning. When no candidate can read it because of an
  error other than 404, the last pass's entry is kept. The "already seen,
  lowest id wins" rule is removed.
- **D3. The environment variable stays.** No deprecation warning, no
  "deprecated" wording. For a repository in both, the file's project,
  `change_mode` and `base_branch` win and the variable's spelling of the
  repository is kept (claims are keyed by it). An invalid file leaves the
  variable's entry in place. Every warning of discovery is logged once per
  project and reason.
- **D4. Watch state (new on dev).** `_watch_state` (health counts, `is_watched`,
  `watched_repos`, `owns_issue`) follows the polled list. A changed list keeps
  the "missing" mark of entries that are still in it, so "missing project" is
  still logged on change only.
- **D5. Messages.** The missing-project warning and the warning for removing a
  watched project no longer name only the variable.
- **D6. Webhook auth.** Only the exact path `/api/intake/webhook/github` is
  public (`PUBLIC_PATHS`), not a prefix.

Without a `.factory.yml`, the polled list and its order are as today. The only
new log line is one warning per GitHub-bound project that cannot be read.
Discovery runs only when `AIFACTORY_INTAKE_POLLER` is on; it adds provider
reads every 5 minutes for GitHub-bound projects.

## Alternatives rejected

- **Rebase the 26 commits.** Five files conflict and the commits carry the
  deprecation that is now dropped. Porting the end state is smaller.
- **Keep "lowest project id wins"**, or skip repositories bound twice. Neither
  shows that the repository's owners chose the project.
- **Name the project by slug.** A slug is unique only inside one organisation.
- **A separate opt-in variable for discovery.** The file is the opt-in.

## Risks

- After a restart, a repository known only by its file is not watched until the
  first pass ends (seconds). An Auto-Fix round in that window may start its
  labelled issue itself: one build (#2541), but without the file's
  `base_branch`.
- A repository that is in the variable for one project and whose file names
  another is polled for the variable's project until the first pass after a
  restart ends. An issue claimed in that window stays with that project.
- Auto-Fix turned on for a second project bound to the same repository can
  still start its issues, as today. O3 is about label intake only.
- A poll abandoned on timeout keeps the old list and can still dispatch to the
  old project.
- One or two GitHub reads per GitHub-bound project every 5 minutes.
- Multi-installation mode, GitHub Enterprise, GitLab and secondary repositories
  of a project are not discovered. They keep using the variable.
- The webhook is a new public route. It exists only with the secret set and can
  only ask for another discovery pass.

## Verification

- O1: the loop test through the real resolver, and the added-later test.
- O2: env-only loop test (no warning), merge-order test, the existing poller,
  round-limit and one-spec tests unchanged.
- O2 also: a read error through the real reader warns once over two passes.
- O3: discovery tests: only the named project; a file naming an unbound
  project onboards nothing; mixed read results leave one owner.
- O4: parser tests and the one-warning test.
- O5: `tests/test_intake_webhook.py` and the two route-guard tests.
