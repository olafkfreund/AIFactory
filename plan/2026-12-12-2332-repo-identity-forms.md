---
status: draft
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
- P4. Strip `.git` from the last segment in any letter case, after P2 and P3.
- P5. `<org>.visualstudio.com` becomes instance `dev.azure.com` with `<org>` as the first namespace segment; a leading `DefaultCollection` segment is dropped. `vs-ssh.visualstudio.com` is handled like `ssh.dev.azure.com` (line 100): instance `dev.azure.com`, leading `v3` dropped, no org added. A host with a non-default port is not mapped.
- P6. In `_split` (line 54), userinfo is also accepted when there is no password, the host is `dev.azure.com` or `<org>.visualstudio.com`, and the name before `@` equals the organization (first path segment on `dev.azure.com`, the subdomain on `visualstudio.com`), ignoring letter case. Everything else stays refused: `user:password`, a name that is not the organization, any name before `@` on another host.
- P7. The scp form `<user>@<host>:<path>` (`_split`, line 41) is accepted for any user name, not only `git`. It cannot carry a password: `user:pw@host:path` does not match `_SCP_RE` and is refused by the URL rules. The `ssh://` URL form is not changed (only `git`). The user name never reaches the result.
- Known limit, unchanged: `dev.azure.com/<org>/_git/<repo>` keeps the identity `<org>/<repo>`.

Store, `apps/web-server/server/project_store.py`:

- S1. `_remove_repository` (line 1190): clear `project.repo_identity` when the removed row was the primary, as well as when no row is left.
- S2. New `_rekey_repositories()` and public `arekey_repositories()`, called once per start directly after `abackfill_repositories()` in `apps/web-server/server/database/engine.py` (line 433), with its counts logged.
  - Each row is parsed again from `https://<instance>/<namespace>` with the row's provider as the hint. Same instance, namespace and match key, or no longer parseable: the row is left alone.
  - Projects with a changed row are handled one at a time, active before archived and older before newer (the backfill's `order_by`), each in its own savepoint; a failure is logged and the next project continues.
  - Changed rows get the new instance, namespace and match key. Provider `unresolved` with a now-known host gets that provider and status `ok`; any other provider is kept.
  - The project's claims are then retaken with the existing `_reclaim(s, project, "rekey")` (line 601): a row whose new identity another project holds becomes `conflict`, loses primary and is audited; the next usable row becomes primary. If the project has a primary afterwards, `project.repo_identity = _identity_of(primary)`.
  - A project whose rows did not change is never touched, so it keeps a contested repository. Nothing is deleted.
  - Same locks as the backfill: `_repo_lock()`, `_bulk_lock(s)`, `_open_transaction(s)`. A second run changes nothing.
- Rejected, do not build: an Alembic data migration, a lazy re-key on read or write, deleting a collapsed row, accepting any name before `@`.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 Every GitHub URL form of one repository gives github.com/owner/repo, and a second project adding such a form gets 409 | new cases in test_repo_ref.py and a new test in test_project_repositories_api.py | pre-merge |
| O2 A GitLab URL with a /-/ tail gives the identity of the repository before it | new cases in test_repo_ref.py | pre-merge |
| O3 A visualstudio.com URL gives the same identity as the dev.azure.com form | changed and new cases in test_repo_ref.py | pre-merge |
| O4 The Azure clone URL with the organization before @ is accepted; user:password and a lone name on other hosts are still refused | new accepted and rejected cases in test_repo_ref.py and a 201 in test_project_repositories_api.py | pre-merge |
| O5 After the primary repository is removed the project's repoIdentity no longer names it | new test in test_project_repositories_store.py | pre-merge |
| O6 A stored row of the old form is re-keyed at the next start, and a row that then collides with another project's claim is marked conflict while the holder keeps it | new tests in test_project_repositories_store.py | pre-merge |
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
     - A separate test for `parse_repo_ref("org@vs-ssh.visualstudio.com:v3/org/proj/repo", allow_userinfo=True)` → `dev.azure.com`, `org/proj/repo`.
     - A test that a self-hosted host marked github is not cut: `parse_repo_ref("https://git.example.com/pre/org/repo", provider_hint="github").namespace == "pre/org/repo"`.
     - Add accepted cases for P7: `org-123@github.com:org/repo.git` → `github`, `github.com`, `org/repo`; `deploy@github.com:acme/widgets` → `github`, `github.com`, `acme/widgets`. Move `deploy@github.com:acme/widgets` out of `test_rejected`. A separate test asserts that `org-123` appears in no field of `parse_repo_ref("org-123@github.com:org/repo.git")` and that the result equals the `git@github.com:org/repo.git` result.
     - Add to `test_rejected` (lines 95-120): `https://org:pw@dev.azure.com/org/proj/_git/repo`, `https://other@dev.azure.com/org/proj/_git/repo`, `https://org@github.com/org/repo`, `org-123:pw@github.com:org/repo.git`. Keep `https://token@github.com/acme/widgets`, `ssh://deploy@github.com/acme/widgets` and `user:secret@github.com/acme/widgets` in the list.
   - `apps/web-server/tests/test_project_repositories_api.py`: one new test with the `api` fixture and `_project` helper: project `a` adds `https://github.com/Owner/One` (201); project `b` adds `https://github.com/Owner/One/tree/main` → `(409, TAKEN)`; project `b` adds `https://org@dev.azure.com/org/proj/_git/repo` → 201 with `namespace == "org/proj/repo"`.
   - Red run: run the two files before touching `repo_ref.py`; the new cases fail. Record the failing line for the Evidence `1 red:` entry.
   - Then implement P1 to P7. P7 is the scp branch only: return `(host.lower(), path)` for any user. P6 needs the organization: compute it in `_split` from `parsed.hostname` and `parsed.path` before the `userinfo_ok` line; keep `_split` returning `(instance, path)`.
   → verify by `$T apps/web-server/tests/test_repo_ref.py apps/web-server/tests/test_project_repositories_api.py`
   Deps: none
   Traps:
   - The worktree has no venv: use the main checkout's (`$V`) and unset `PYTHONPATH`.
   - `apps/backend` has a different module also named `repo_ref` (returns a tuple; used by `routes/from_issue.py`, `services/pr_endgame.py`). Do not touch it.
   - `test_rejected` must keep refusing `https://github.com/acme/` + 512 × `w`: apply the length checks after the cuts, as now.
   - The raw URL is never logged or put in an error (it may carry a token); the module is pure, keep it so.
   - New test functions need `-> None` and typed arguments.

2. S1 in `apps/web-server/server/project_store.py`, `_remove_repository` (lines 1190-1206): replace `if not others:` with `if repo.primary_for is not None or not others:`.
   - `apps/web-server/tests/test_project_repositories_store.py`: new test next to `test_reactivation_with_every_repo_taken_leaves_no_primary` (line 220), with the file's helpers: `a = _save("a", R1)`, `_add("a", R2)`, archive `a`, `b = _save("b", R2)`, `_import(tmp_path, {"a": a, "b": b})` (now `a` has One ok and primary, Two in conflict), remove One with `project_store.aremove_repository("a", <id>, scope=_scope("a"))`, then `project_registry.load_projects()["a"]["repo_identity"] is None`.
   - Red run: the new test before the change fails with `'github.com/owner/one' is None`.
   → verify by `$T apps/web-server/tests/test_project_repositories_store.py`
   Deps: none
   Traps:
   - `test_reactivation_with_every_repo_taken_leaves_no_primary` expects a project whose only row is in conflict to keep its `repo_identity`; that case removes nothing and must still pass.

3. S2: the re-key.
   - `apps/web-server/tests/test_project_repositories_store.py`, new tests. Old-form rows are written with the file's `_sql` helper after a normal save, e.g. `UPDATE project_repositories SET namespace = 'Owner/One/tree/main', match_key = 'github.com/owner/one/tree/main', active_claim = 'github.com/owner/one/tree/main' WHERE project_id = 'b'`:
     - a lone old-form row is re-keyed: namespace `Owner/One`, status `ok`, still primary, the claim held (`_claimed(R1)`), project `repo_identity == "github.com/owner/one"`;
     - collision: `a` holds One, `b` has the old-form row; after the run `b`'s row is `("Owner/One", "conflict", primary False)`, `a`'s row is unchanged and still primary, and one audit row has source `rekey`;
     - an `unresolved` row on `www.github.com` (set `provider`, `instance`, `match_key`, `active_claim`, `status` by SQL) becomes provider `github`, instance `github.com`, status `ok`;
     - a second `asyncio.run(project_store.arekey_repositories())` returns all-zero counts and changes no row.
   - Red run: the tests before the code fail (`project_store` has no `arekey_repositories`). After the code, also run the collision test once with the `_reclaim` call commented out and record that it fails on the `conflict` assertion; that second run is the `3 red:` Evidence entry.
   - `project_store.py`: add `_rekey_repositories()` after `_backfill_repositories` (line 1286) following its shape (`_repo_lock()`, `sessions()`, `s.begin()`, `_bulk_lock`, `_open_transaction`, one `s.begin_nested()` per project inside `try/except Exception` with `logger.exception`), and `arekey_repositories()` via `_arun`. Return `{"rekeyed": n, "conflict": m}`: rows changed, and of those the rows that ended in conflict.
   - `apps/web-server/server/database/engine.py` (lines 426-433): import `arekey_repositories` beside `abackfill_repositories` and add `logger.info("Repository re-key: %s", await arekey_repositories())` on the line after the backfill log.
   → verify by `$T apps/web-server/tests/test_project_repositories_store.py apps/web-server/tests/test_project_repositories_api.py apps/web-server/tests/test_service_keys_registry.py apps/web-server/tests/test_project_store.py`
   Deps: 1
   Traps:
   - Read all rows and compute the new identities before changing anything; change a project's rows only inside that project's savepoint, so a failed project is rolled back whole.
   - `_reclaim` releases every claim of the project first, then reclaims in `_repo_order()` (primary first). It does not set `repo_identity` when the primary keeps its place: set it after the call.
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

None yet.

## Evidence

## Review triage
