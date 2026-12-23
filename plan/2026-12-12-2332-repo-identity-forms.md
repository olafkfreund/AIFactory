---
status: approved
issue: 2332
spec: spec/2026-12-12-2332-repo-identity-forms.md
tiers:
  1: "heavy — changes which URLs count as a credential and which repositories count as the same claim"
  2: "standard — one condition in the store, with a new regression test"
  3: "heavy — rewrites stored rows at start (data migration), with claim conflicts"
reviewers:
  - claude (plan) # the manager's plan review before approval; steps 1 and 3 are heavy
  - claude (diff) # the manager reviews the diff before the merge; this batch's implementer is the Fable team lead
files:
  - apps/web-server/server/repo_ref.py
  - apps/web-server/server/project_store.py
  - apps/web-server/server/database/engine.py
  - apps/web-server/tests/test_repo_ref.py
  - apps/web-server/tests/test_project_repositories_api.py
  - apps/web-server/tests/test_project_repositories_store.py
  - plan/2026-12-12-2332-repo-identity-forms.md
dependencies: []
---

# Plan: one repository has one identity in the project registry

AIFactory, branch `fix/2332-repo-identity-normalize` off `dev`. The PR says `Closes #2332`. All three steps are done by the team lead in one session, in order; no step is handed off.

## Decisions carried from the spec

Parser, `apps/web-server/server/repo_ref.py` (`RepoRef` and the signature of `parse_repo_ref` do not change):

- P1. `www.github.com` is `github.com` (next to the `api.github.com` rule, line 94).
- P2. Host `github.com` only: keep the first two path segments, drop the rest. Not for other hosts, even with provider `github` (a self-hosted server can sit under a path prefix).
- P3. Provider `gitlab` or `unresolved`: drop the first segment that is exactly `-` and everything after it.
- P4. Strip `.git` from the last segment in any letter case, after P2 and P3, in a loop (`repo.git.git` gives `repo`), so a second parse of a result changes nothing.
- P5. `<org>.visualstudio.com` becomes instance `dev.azure.com` with `<org>` as the first namespace segment; a leading `DefaultCollection` segment is dropped. `vs-ssh.visualstudio.com` is handled like `ssh.dev.azure.com` (line 100): instance `dev.azure.com`, leading `v3` dropped, no org added. A host with a non-default port is not mapped.
- P6. In `_split` (line 54), userinfo is also accepted when there is no password, the host is `dev.azure.com` or `<org>.visualstudio.com`, and the name before `@` equals the organization (first path segment on `dev.azure.com`, the subdomain on `visualstudio.com`), ignoring letter case. Everything else stays refused: `user:password`, a name that is not the organization, any name before `@` on another host.
- P7. The scp form `<user>@<host>:<path>` (`_split`, line 41) is accepted for any user name, not only `git`. It cannot carry a password: `user:pw@host:path` does not match `_SCP_RE` and is refused by the URL rules. The `ssh://` URL form is not changed (only `git`). The user name never reaches the result. A `?query` or `#fragment` after the path is dropped in this form (one line in the scp branch).
- Known limit, unchanged: `dev.azure.com/<org>/_git/<repo>` keeps the identity `<org>/<repo>`.

Store, `apps/web-server/server/project_store.py`:

- S1. `_remove_repository` (line 1190): clear `project.repo_identity` when the removed row was the primary, as well as when no row is left.
- S2. New `_rekey_repositories()` and public `arekey_repositories()`, called once per start directly after `abackfill_repositories()` in `apps/web-server/server/database/engine.py` (line 433), with its counts logged.
  - New identity of a row: parse `https://<instance>/<namespace>` with the row's provider as the hint. Not parseable: the row is left alone. When the stored instance has a port (contains `:`), keep the stored instance and build the match key as `<stored instance>/<new namespace, lower case>`: the `https://` form would drop `:443`.
  - A first scan without locks only picks the project ids that have a row whose identity would change (active before archived, older before newer: the backfill's `order_by`). Nothing is written or decided from it.
  - Per picked project, in its own savepoint (a failure is logged and the next project continues): `_lock_project`, load the rows with `_project_repos` (primary first, then oldest), compute the new identities from these rows, then write, row by row in that order:
    - the new match key equals the row's own: nothing to do;
    - no other row of the project has the new match key: write provider (only when it was `unresolved` and is now known), instance, namespace and match key. Status `unresolved` becomes `ok` when the provider became known; `conflict` stays `conflict`. `active_claim`, `primary_for` and `role` are not touched here;
    - another row of the project already has the new match key (`uq_project_repos_project_match`, `models.py` line 376): the row keeps its stored identity. If it is not already `conflict`: status `conflict`, `active_claim = None`, `primary_for = None`, role `service` when it was primary, and `_audit_conflict(s, project, repo, "rekey")`. If it is already `conflict`: nothing is written.
  - Only when something was written for the project: `_reclaim(s, project, "rekey")` (line 601). A row whose new identity another project holds becomes `conflict`, loses primary and is audited there; the next usable row becomes primary. Then, if the project has a primary, `project.repo_identity = _identity_of(primary)`.
  - A project whose rows did not change is never touched, so it keeps a contested repository. Nothing is deleted.
  - Audit: only rows that end in `conflict`. An ordinary re-key is reported in the returned counts and the start log, not in the audit log.
  - Same locks as the backfill: `_repo_lock()`, `_bulk_lock(s)`, `_open_transaction(s)`. A second run writes nothing and returns zero counts.
- Rejected, do not build: an Alembic data migration, a lazy re-key on read or write, deleting a collapsed row, accepting any name before `@`.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 Every GitHub URL form of one repository gives github.com/owner/repo, and a second project adding such a form gets 409 | new cases in test_repo_ref.py and a new test in test_project_repositories_api.py | pre-merge |
| O2 A GitLab URL with a /-/ tail gives the identity of the repository before it | new cases in test_repo_ref.py | pre-merge |
| O3 A visualstudio.com URL gives the same identity as the dev.azure.com form | changed and new cases in test_repo_ref.py | pre-merge |
| O4 The Azure clone URL with the organization before @ is accepted; user:password and a lone name on other hosts are still refused | new accepted and rejected cases in test_repo_ref.py and a 201 in test_project_repositories_api.py | pre-merge |
| O5 After the primary repository is removed the project's repoIdentity no longer names it | new test in test_project_repositories_store.py | pre-merge |
| O6 A stored row of the old form is re-keyed at the next start, and a row that then collides with another project's claim is marked conflict while the holder keeps it | new tests in test_project_repositories_store.py: lone row, collision between projects, collision inside one project, instance with a port, and a second run that changes nothing | pre-merge |
| O7 An SSH clone address user@host:path is accepted for any user name with the git@ form's identity, and the user name is not stored | new accepted and rejected cases in test_repo_ref.py | pre-merge |

## Steps

Commands run from the worktree root. `V=/mnt/code/Source-home/GitHub/AIFactory/apps/backend/.venv/bin` and `T="env -u PYTHONPATH PYTHONPATH=apps/backend:apps/web-server $V/python -m pytest -q -p no:cacheprovider"`.

1. Parser rules P1 to P7 in `apps/web-server/server/repo_ref.py`, tests first.
   - `apps/web-server/tests/test_repo_ref.py`:
     - In `test_accepted_forms` (parametrize list, lines 12-86) change the `https://org.visualstudio.com/proj/_git/repo` case to expect `("azure_devops", "dev.azure.com", "org/proj/repo")`.
     - Add accepted cases, each as `(url, provider, instance, namespace)`:
       - `https://github.com/Acme/Widgets/tree/main`, `https://github.com/Acme/Widgets/pull/3`, `https://www.github.com/Acme/Widgets`, `https://github.com/Acme/Widgets.GIT` → `github`, `github.com`, `Acme/Widgets`
       - `https://gitlab.com/grp/sub/repo/-/tree/main` → `gitlab`, `gitlab.com`, `grp/sub/repo`
       - `https://git.example.com/grp/repo/-/merge_requests/2` → `unresolved`, `git.example.com`, `grp/repo`
       - `https://org.visualstudio.com/DefaultCollection/proj/_git/repo` and `https://Org@dev.azure.com/org/proj/_git/repo` → `azure_devops`, `dev.azure.com`, `org/proj/repo`
       - `https://org@org.visualstudio.com/proj/_git/repo` → the same
       - `https://github.com/Acme/Widgets.git.git` → `github`, `github.com`, `Acme/Widgets`
       - `git@github.com:acme/widgets.git?ref=main` and `git@github.com:acme/widgets.git#readme` → `github`, `github.com`, `acme/widgets`
     - A test over the accepted cases whose instance has no port: `parse_repo_ref(f"https://{ref.instance}/{ref.namespace}", provider_hint=ref.provider)` equals `ref` (a second parse changes nothing).
     - A separate test for `parse_repo_ref("org@vs-ssh.visualstudio.com:v3/org/proj/repo", allow_userinfo=True)` → `dev.azure.com`, `org/proj/repo`.
     - A test that a self-hosted host marked github is not cut: `parse_repo_ref("https://git.example.com/pre/org/repo", provider_hint="github").namespace == "pre/org/repo"`.
     - Add accepted cases for P7: `org-123@github.com:org/repo.git` → `github`, `github.com`, `org/repo`; `deploy@github.com:acme/widgets` → `github`, `github.com`, `acme/widgets`. Move `deploy@github.com:acme/widgets` out of `test_rejected`. A separate test asserts that `org-123` appears in no field of `parse_repo_ref("org-123@github.com:org/repo.git")` and that the result equals the `git@github.com:org/repo.git` result.
     - Add to `test_rejected` (lines 95-120): `https://org:pw@dev.azure.com/org/proj/_git/repo`, `https://other@dev.azure.com/org/proj/_git/repo`, `https://org@github.com/org/repo`, `org-123:pw@github.com:org/repo.git`. Keep `https://token@github.com/acme/widgets`, `ssh://deploy@github.com/acme/widgets` and `user:secret@github.com/acme/widgets` in the list.
   - `apps/web-server/tests/test_project_repositories_api.py`: one new test with the `api` fixture and `_project` helper: project `a` adds `https://github.com/Owner/One` (201); project `b` adds `https://github.com/Owner/One/tree/main` → `(409, TAKEN)`; project `b` adds `https://org@dev.azure.com/org/proj/_git/repo` → 201 with `namespace == "org/proj/repo"`.
   - Red run: run the two files before touching `repo_ref.py`; the new cases fail. Record the failing line for the Evidence `1 red:` entry.
   - Then implement P1 to P7. P7 is the scp branch only: return `(host.lower(), path)` for any user, with the path cut at the first `?` or `#`. P6 needs the organization: compute it in `_split` from `parsed.hostname` and `parsed.path` before the `userinfo_ok` line; keep `_split` returning `(instance, path)`.
   → verify by `$T apps/web-server/tests/test_repo_ref.py apps/web-server/tests/test_project_repositories_api.py`
   Deps: none
   Traps:
   - The worktree has no venv: use the main checkout's (`$V`) and unset `PYTHONPATH`.
   - `apps/backend` has a different module also named `repo_ref` (returns a tuple; used by `routes/from_issue.py`, `services/pr_endgame.py`). Do not touch it.
   - `test_rejected` must keep refusing `https://github.com/acme/` + 512 × `w`: apply the length checks after the cuts, as now.
   - The raw URL is never logged or put in an error (it may carry a token); the module is pure, keep it so.
   - New test functions need `-> None` and typed arguments.

2. S1 in `apps/web-server/server/project_store.py`, `_remove_repository` (lines 1190-1206): read `was_primary = repo.primary_for is not None` before the `delete(...)` statement, and replace `if not others:` with `if was_primary or not others:`.
   - `apps/web-server/tests/test_project_repositories_store.py`: new test next to `test_reactivation_with_every_repo_taken_leaves_no_primary` (line 220), with the file's helpers: `a = _save("a", R1)`, `_add("a", R2)`, archive `a`, `b = _save("b", R2)`, `_import(tmp_path, {"a": a, "b": b})` (now `a` has One ok and primary, Two in conflict), remove One with `project_store.aremove_repository("a", <id>, scope=_scope("a"))`, then `project_registry.load_projects()["a"]["repo_identity"] is None`.
   - Red run: the new test before the change fails with `'github.com/owner/one' is None`.
   → verify by `$T apps/web-server/tests/test_project_repositories_store.py`
   Deps: none
   Traps:
   - `test_reactivation_with_every_repo_taken_leaves_no_primary` expects a project whose only row is in conflict to keep its `repo_identity`; that case removes nothing and must still pass.

3. S2: the re-key.
   - `apps/web-server/tests/test_project_repositories_store.py`, new tests. Old-form rows are written with the file's `_sql` helper after a normal save, e.g. `UPDATE project_repositories SET namespace = 'Owner/One/tree/main', match_key = 'github.com/owner/one/tree/main', active_claim = 'github.com/owner/one/tree/main' WHERE project_id = 'b'`:
     - a lone old-form row is re-keyed: namespace `Owner/One`, status `ok`, still primary, the claim held (`_claimed(R1)`), project `repo_identity == "github.com/owner/one"`, counts `{"rekeyed": 1, "conflict": 0}`, and no audit row;
     - collision between projects: `a` holds One, `b` has the old-form row; after the run `b`'s row is `("Owner/One", "conflict", primary False)`, `a`'s row is unchanged and still primary, and one audit row has source `rekey`;
     - collision inside one project (review F1): project `a` has One (primary) and Two; by SQL, Two becomes the old form of One (`Owner/One/tree/main`, with that match key and claim). After the run the first row is unchanged, ok and primary; the second still has namespace `Owner/One/tree/main` and its stored match key, status `conflict`, no claim, not primary; one audit row has source `rekey`. A variant with the old-form row as the primary: the other row becomes primary and `repo_identity` is `github.com/owner/one`;
     - instance with a port (review F2): `_save("p", "ssh://git@ssh.github.com:443/Owner/Repo.git")`; the run leaves the row's instance `ssh.github.com:443`, its match key and its claim unchanged and counts it as not re-keyed;
     - an `unresolved` row on `www.github.com` (set `provider`, `instance`, `match_key`, `active_claim`, `status` by SQL) becomes provider `github`, instance `github.com`, status `ok`;
     - a row in `conflict` whose identity is of the old form gets the new identity and stays `conflict` (review F5);
     - second run: after each scenario above, and for a row stored as `Owner/One.git.git`, a second `asyncio.run(project_store.arekey_repositories())` returns `{"rekeyed": 0, "conflict": 0}`, leaves every row as it was and adds no audit row.
   - Red runs: before the code the new tests fail (`project_store` has no `arekey_repositories`). After the code, run the collision-inside-one-project test once with the same-project check disabled (every changed row takes its new key) and record the failure; that run is the `3 red:` Evidence entry, and it is the failure review F1 described (the savepoint rolls back on the unique constraint and nothing is re-keyed).
   - `project_store.py`: add `_rekey_repositories()` after `_backfill_repositories` (line 1286) following its shape (`_repo_lock()`, `sessions()`, `s.begin()`, `_bulk_lock`, `_open_transaction`, one `s.begin_nested()` per project inside `try/except Exception` with `logger.exception`), and `arekey_repositories()` via `_arun`. Return `{"rekeyed": n, "conflict": m}`: rows that got a new identity, and rows that ended in conflict during the run.
   - `apps/web-server/server/database/engine.py` (lines 426-433): import `arekey_repositories` beside `abackfill_repositories` and add `logger.info("Repository re-key: %s", await arekey_repositories())` on the line after the backfill log.
   → verify by `$T apps/web-server/tests/test_project_repositories_store.py apps/web-server/tests/test_project_repositories_api.py apps/web-server/tests/test_service_keys_registry.py apps/web-server/tests/test_project_store.py`
   Deps: 1
   Traps:
   - The unlocked scan only picks project ids (review F3). Inside the project's savepoint: lock with `_lock_project`, load with `_project_repos`, parse, then write. Never write from values computed before the lock.
   - On a re-keyed row change provider, instance, namespace and match key only (review F6). Never set `active_claim` there: `_reclaim` releases and retakes the claims. The one place this step sets `active_claim` is `None` on a row it marks `conflict`.
   - Track the project's match keys in a set while walking the rows: a row may take a key only if no other row has it now, and its old key leaves the set when it does.
   - `_reclaim` releases every claim of the project first, then reclaims in `_repo_order()` (primary first), skipping `conflict` rows, and promotes the first usable row when no primary is left. It does not set `repo_identity` when the primary keeps its place: set it after the call.
   - Call `_reclaim` only when the project had a write, or every start would release and retake claims and a row already in `conflict` would be audited again.
   - After a savepoint rollback the ORM objects are expired; do not reuse them for the next project.
   - `_lock_project(s, pid)` can return `None` (project gone): skip it.
   - Keep an admin-set provider: only `unresolved` is replaced.
   - The hook sits inside `seed_tenant_defaults`' `try/except`: do not add a second handler, and do not let the re-key run before the backfill.
   - `tests/postgres` is not run locally; do not add a Postgres test.

After step 3, the whole change:

```bash
$T apps/web-server/tests/test_repo_ref.py apps/web-server/tests/test_project_repositories_api.py apps/web-server/tests/test_project_repositories_store.py apps/web-server/tests/test_project_repositories_migration.py apps/web-server/tests/test_service_keys_registry.py apps/web-server/tests/test_project_store.py apps/web-server/tests/test_projects_registry_api.py apps/web-server/tests/test_user_grants_read.py
PATH=$V:$PATH env -u PYTHONPATH $V/python scripts/cq_ratchet.py --base origin/dev --ruff $V/ruff --config standards/ruff.toml --paths 'apps/backend/*.py' 'apps/web-server/*.py' 'scripts/*.py'
PATH=$V:$PATH env -u PYTHONPATH $V/python scripts/cq_ratchet.py --tool mypy --base origin/dev --mypy $V/mypy --config standards/mypy.ini --paths 'apps/backend/*.py' 'apps/web-server/*.py' 'scripts/*.py'
$V/ruff format --check apps/web-server/server/repo_ref.py apps/web-server/server/project_store.py apps/web-server/server/database/engine.py apps/web-server/tests/test_repo_ref.py apps/web-server/tests/test_project_repositories_api.py apps/web-server/tests/test_project_repositories_store.py
```

## Post-merge

1. Not an outcome: after the next deploy, read the web server's start log for `Repository re-key: {...}` and the registry conflicts view (`GET /api/orgs/{id}/registry/conflicts`). Production uses GitHub clone URLs, so both counts are expected to be 0.

## Tests

The commands above: every listed pytest file passes, both ratchet runs report no regression, and `ruff format --check` is clean.

## Rollback

Revert the merge commit. Rows the re-key already changed keep their new identity; the old code reads them without error, and they are the correct identities. A row the re-key marked `conflict` stays in conflict until an admin removes it or the other project releases the repository.

## Deviations

- Step 1: `parse_repo_ref` passed ruff's branch limit (PLR0912, 16 > 12) with the new rules, so the host rules moved to `_canonical_host` and the path rules to `_repo_segments` in the same file. No behaviour differs from the plan.
- Steps 2 and 3 are one commit: both change `project_store.py` and `test_project_repositories_store.py`.
- Step 3, instance with a port (review F2): the plan kept the stored instance and rebuilt the match key by hand. The code instead parses such a row with the scheme that keeps its port (`ssh://git@` for `:443`, `https://` otherwise), so the parser sees the instance as stored. Reason: with the plan's way a `<org>.visualstudio.com:443` row would have gained the organization prefix again on every start.
- Step 3 red run: the two collision-inside-one-project tests were run with the same-project check disabled, as planned.
- Verification: `test_service_keys_registry.py` cannot be run with the plan's command. All 18 of its tests fail at setup with `ImportError: cannot import name 'qualify_repo' from 'repo_ref'` (`routes/from_issue.py` line 59 finds `server/repo_ref.py` first), and they fail the same way on an unchanged `origin/dev` checkout. Run in one process after it, `test_user_grants_read.py` fails the same way (20 errors); run alone it passes. The file is left out of the step 3 evidence.
- The import block of `test_repo_ref.py` (step 1) lost one blank line in this commit: the ruff ratchet reported I001 on it.

## Evidence

- 1: `$T apps/web-server/tests/test_repo_ref.py apps/web-server/tests/test_project_repositories_api.py` → 114 passed; after splitting the parser into two helpers `$T apps/web-server/tests/test_repo_ref.py` → 83 passed; ruff check and format --check → clean
- 1 red: `$T apps/web-server/tests/test_repo_ref.py apps/web-server/tests/test_project_repositories_api.py` (before the change) → 20 failed, 94 passed: among them test_accepted_forms[https://github.com/Acme/Widgets/tree/main-github-github.com-Acme/Widgets], test_the_ssh_user_name_is_not_stored and test_url_forms_of_one_repository_are_one_claim
- O1: `$T apps/web-server/tests/test_repo_ref.py apps/web-server/tests/test_project_repositories_api.py -k "accepted_forms or second_parse or one_claim"` → passed
- O2: `$T apps/web-server/tests/test_repo_ref.py -k accepted_forms` → the two /-/ cases pass
- O3: `$T apps/web-server/tests/test_repo_ref.py -k "accepted_forms or legacy_azure"` → passed
- O4: `$T apps/web-server/tests/test_repo_ref.py apps/web-server/tests/test_project_repositories_api.py -k "accepted_forms or rejected or one_claim"` → passed
- 2: `$T apps/web-server/tests/test_project_repositories_store.py` → 28 passed
- 2 red: `$T apps/web-server/tests/test_project_repositories_store.py -k removing_the_primary` (before the change) → 1 failed: AssertionError: assert 'github.com/owner/one' is None
- 3: `$T apps/web-server/tests/test_project_repositories_store.py` → 28 passed; the whole list without test_service_keys_registry.py → 171 passed, and test_user_grants_read.py alone → 20 passed
- 3 red: `$T apps/web-server/tests/test_project_repositories_store.py -k "cannot_share or hands_over"` (same-project check disabled) → 2 failed: sqlite3.IntegrityError: UNIQUE constraint failed: project_repositories.project_id, project_repositories.match_key; assert {'conflict': 0, 'rekeyed': 0} == {'conflict': 1, 'rekeyed': 0}
- O5: `$T apps/web-server/tests/test_project_repositories_store.py -k removing_the_primary` → passed
- O6: `$T apps/web-server/tests/test_project_repositories_store.py -k rekey` → 8 passed
- O7: `$T apps/web-server/tests/test_repo_ref.py -k "accepted_forms or rejected or ssh_user_name"` → passed

## Review triage

- claude-plan r1: 9 findings
- claude-plan r1 F1 [blocker] the unique constraint on project_id and match_key makes the re-key fail on every start when two rows of one project collapse to one key, and _reclaim never runs => fixed (plan)
- claude-plan r1 F2 re-parsing through https drops the 443 port of ssh.github.com:443, so the row is re-keyed on every start and its claim stops matching => fixed (plan)
- claude-plan r1 F3 the new keys are computed before the project is locked => fixed (plan)
- claude-plan r1 F4 a name ending in .git.git is not a fixed point, each parse strips one suffix => fixed (plan)
- claude-plan r1 F5 only unresolved becomes ok, conflict stays conflict => fixed (plan)
- claude-plan r1 F6 a re-keyed row must not have its active_claim written, _reclaim handles claims => fixed (plan)
- claude-plan r1 F7 read was_primary before the bulk delete => fixed (plan)
- claude-plan r1 F8 the scp form keeps a query or fragment after the path => fixed (plan)
- claude-plan r1 F9 the reviewers entries, and the O6 row lacks the second run; the O6 row now names it, the reviewers entries are kept because the owner directed Opus subagent reviews this session (2026-12-12) => fixed (plan)
- claude-diff r1: 3 findings
- claude-diff r1 F1 re-key leaves repo_identity naming a repo the project lost to conflict => deferred: #2340
- claude-diff r1 F2 files: omits the intent and spec files in the diff => rejected: workflow artifacts outside files:
- claude-diff r1 F3 test_service_keys_registry.py cannot run locally on the shared venv (old mcp) => rejected: local environment only, CI installs fresh and passes
