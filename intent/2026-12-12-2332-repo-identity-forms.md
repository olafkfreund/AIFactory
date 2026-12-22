---
status: approved
issue: 2332
author: olafkfreund
---

# Intent: one repository has one identity in the project registry

## Problem

The project registry (#2194, released in v3.24.0) lets one project per organization claim a repository. The claim is keyed by an identity that `parse_repo_ref` (`apps/web-server/server/repo_ref.py`) derives from the URL. Several URL forms of the same repository give different identities, so the uniqueness check passes when it should refuse:

- `https://github.com/Owner/One/tree/main` (the URL a browser shows) is stored as the repository `Owner/One/tree/main`, which does not exist, and a second project can claim it while another holds `Owner/One`.
- `Repo.GIT` keeps its suffix, because the strip is case-sensitive.
- `www.github.com` is an unknown host with provider `unresolved`.
- A GitLab browser URL keeps its `/-/tree/main` tail.
- `org.visualstudio.com/proj/_git/repo` and `dev.azure.com/org/proj/_git/repo` are one Azure DevOps repository with two identities.

Two related faults:

- Azure DevOps' own HTTPS clone URL, `https://org@dev.azure.com/org/proj/_git/repo`, is refused with 422 "Unrecognized repository URL", because any text before `@` is treated as a credential.
- An SSH clone address with a user other than `git`, such as `org-123@github.com:org/repo.git` (GitHub Enterprise Managed Users), is refused the same way. An SSH user name is not a credential.
- Removing a project's primary repository while its other rows are in conflict leaves `repoIdentity` naming the removed repository (`_remove_repository` in `apps/web-server/server/project_store.py`).

Rows written since the release may already hold an identity of the old form.

## Proposed outcome

- **O1.** Every GitHub URL form of one repository gives the identity `github.com/<owner>/<repo>`: extra path segments, `.git` in any letter case and `www.github.com` no longer give a second identity, and a second project of the organization that adds such a form gets 409.
- **O2.** A GitLab URL with a `/-/` tail gives the identity of the repository before the `/-/`.
- **O3.** A `<org>.visualstudio.com` URL gives the same identity as the `dev.azure.com/<org>/...` form of that repository.
- **O4.** `https://<org>@dev.azure.com/<org>/<project>/_git/<repo>` is accepted and gives the same identity as the URL without `<org>@`; a URL with `user:password`, and an `https://` URL with a single name before `@` on any other host, are still refused.
- **O5.** After a project's primary repository is removed, the project's `repoIdentity` no longer names it.
- **O6.** A repository row stored before this change gets its identity in the new form at the next server start; where that makes two projects of one organization name the same repository, the project that already held the new identity keeps it and the other row is marked `conflict`.
- **O7.** An SSH clone address of the form `<user>@<host>:<path>` is accepted for any user name and gives the same identity as the `git@` form; the user name is not part of the stored identity.

## Affected users and systems

- AIFactory web server: `POST /api/projects/{id}/repositories`, project creation from a git URL, the registry read service keys use (`GET /api/orgs/{id}/registry`), and the startup repository backfill.
- CFactory and other readers of the registry: an Azure DevOps repository stored under `<org>.visualstudio.com` is reported under `dev.azure.com` after the change.
- Project admins who add repositories in Project Settings → Repositories.

## Constraints

- A credential typed into the repository field must still never be stored or logged: `user:password` stays refused, and so does a lone name before `@` in an `https://` URL on GitHub and GitLab, where it can be a token.
- The stored-row change must be safe to run on every start and with several server replicas.
- No schema change.
- The legacy `projects.repo_identity` format (`project_identity.normalize_repo_identity`) is not changed.

## Open questions

None.
