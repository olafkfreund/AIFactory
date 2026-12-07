---
status: draft
issue: 2194
spec: spec/2026-11-23-2194-project-repositories.md
coders:
  1: codex # owner: cheapest capable coder (gpt-6.2-sol) via handoff; steps 1-3 in one session
  2: codex # same session
  3: codex # same session
tiers:
  1: "standard — typed API calls and types, with tests"
  2: "standard — new settings section with admin actions, with tests"
  3: "standard — service key create/list/revoke UI; shows a secret once"
  4: "light — documentation (manager)"
reviewers:
  - codex (plan) # agent-team default plan reviewer
  - claude (diff) # steps 1-3 are implemented by Codex
files:
  - apps/frontend-web/src/lib/api-adapter.ts
  - apps/frontend-web/src/shared/types/ipc.ts
  - apps/frontend-web/src/shared/types/project.ts
  - apps/frontend-web/src/components/settings/ProjectSettingsContent.tsx
  - apps/frontend-web/src/components/settings/sections/SectionRouter.tsx
  - apps/frontend-web/src/components/settings/AppSettings.tsx
  - apps/frontend-web/src/components/project-settings/RepositoriesSection.tsx # new
  - apps/frontend-web/src/components/project-settings/RepositoriesSection.test.tsx # new
  - apps/frontend-web/src/components/settings/sections/ServiceKeysSettings.tsx # new
  - apps/frontend-web/src/components/settings/sections/ServiceKeysSettings.test.tsx # new
  - apps/frontend-web/src/components/settings/sections/McpApiKeysSettings.tsx # renders ServiceKeysSettings below the MCP list
  - apps/frontend-web/src/lib/__tests__/api-adapter-repositories.test.ts # new: HTTP-boundary tests
  - apps/frontend-web/src/components/settings/AppSettings.test.tsx # Save hidden on the Repositories tab
  - apps/frontend-web/src/**/locales/locale-parity.test.ts # new, if no parity check exists
  - apps/frontend-web/src/**/locales/{en,fr,pt-BR}/settings.json
  - docs/**/*.md # step 4: where project repositories / service keys are documented
  - plan/2026-12-07-2194-project-repositories-frontend.md
dependencies: []
---

# Plan: project repositories and service keys in the frontend (AIF#2194 D8)

The backend (spec D1-D7) is merged (#2305). This plan is the second pull
request, spec D8 with amendments E1-E3. Paths below are under
`apps/frontend-web/src/` unless stated.

Approved decisions:

- **Project settings → Repositories.** New section `repositories` in
  `ProjectSettingsSection` (`components/settings/ProjectSettingsContent.tsx:10`),
  `SectionRouter`'s switch (`components/settings/sections/SectionRouter.tsx:58`)
  and `projectTabsConfig` (`components/settings/AppSettings.tsx:68`).
  `components/project-settings/RepositoriesSection.tsx` lists each repository
  with provider, `instance/namespace`, role, default branch, primary and
  status badges (`ok`, `conflict`, `unresolved`). Actions: add by URL (with
  optional role, branch, provider), set primary, change role or branch,
  resolve the provider of an `unresolved` row, remove (with a confirm step
  inside the component, not a browser `confirm()`).
- **Service keys (E1, E2).** `components/settings/sections/ServiceKeysSettings.tsx`,
  rendered below the MCP key list in `McpApiKeysSettings.tsx`, using the
  same org id (`aifactory.apiKeys.orgId`). Create: name, scopes as
  checkboxes `registry:read` and `grants:read` (at least one), expiry in
  days (1-365, default 90). The raw key from the create response is shown
  once with a copy button, as `McpApiKeysSettings.tsx:207,446-469` does; the
  list shows previews; revoke with a confirm step.
- **Role-unaware (E3).** Controls always shown; `403`/`409`/`422` errors are
  shown inline.
- **API contracts** (from `apps/web-server/server/routes/projects.py:1136-1214`,
  `organizations.py:897-1000`):
  - `GET /api/projects/{id}/repositories` → `ProjectRepository[]`
    (`id, provider, instance, namespace, defaultBranch, role, primary, status`,
    `_repo_response` at `projects.py:414-421`).
  - `POST /api/projects/{id}/repositories` `{url, role?, default_branch?, provider?}`.
  - `PATCH /api/projects/{id}/repositories/{repo_id}` `{role?, default_branch?, provider?}`.
  - `POST /api/projects/{id}/repositories/{repo_id}:primary` (no body).
  - `DELETE /api/projects/{id}/repositories/{repo_id}` → 204.
  - Writable `role` ∈ `service|lib|docs|infra`; writable `provider` ∈
    `github|gitlab|azure_devops`. Rows may also carry role `primary`
    (`project_store.py:542-545,1179`), provider `unresolved` (`repo_ref.py:71`)
    and `defaultBranch: null`: row types include them, mutation inputs do not.
  - Service key summaries use `key_preview`, `created_by` and snake_case
    timestamps; the raw `key` exists only in the create response.
  - `POST /api/orgs/{org}/service-keys` `{name, scopes, expires_in_days}` →
    includes the raw `key` once; `GET` lists; `DELETE .../{key_id}` → 204.

## Steps

1. Plumbing: `shared/types/project.ts` `ProjectRepository` and the role,
   provider and status unions; `shared/types/ipc.ts` service-key types next
   to `ApiKeySummary` (line 161); `lib/api-adapter.ts` calls next to
   `listApiKeys` (line 375) using its `get/post/patch/del` helpers, and the
   methods declared on the `API` interface (`shared/types/ipc.ts:191`). Read
   the real response models in the two route files before typing them; if
   a field differs from this plan, follow the code and record it.
   `lib/__tests__/api-adapter-repositories.test.ts` (pattern:
   `lib/__tests__/api-adapter-version.test.ts`) asserts at the fetch level:
   method, exact path (one `/api`, `:primary` not `/primary`), JSON body,
   204 handling and error wrapping for every new call.
   → verify by `npm -w apps/frontend-web run typecheck` and that test.

2. Repositories section (above). Strings in `settings.json` for en, fr and
   pt-BR (same keys in all three; English text may be reused in fr and pt-BR
   if no translation is available). Test `RepositoriesSection.test.tsx`
   (copy the pattern of `components/project-settings/GeneralSettings.test.tsx`):
   list renders badges; add by URL calls the API with the body; set
   primary; remove asks first; a `403` shows an error; an `unresolved` row
   offers a provider choice.
   → verify by `npm -w apps/frontend-web run test`.

3. Service keys section (above), with `ServiceKeysSettings.test.tsx`:
   create sends the checked scopes and expiry; no scope → create disabled;
   the raw key is shown once and gone after closing; copy writes it to the
   clipboard (mocked); list shows previews; revoke asks first; no org id →
   a prompt to set it, no API call.
   → verify by the frontend tests, typecheck, `npm -w apps/frontend-web run
   lint` and `format:check` (as CI runs them, `.github/workflows/ci.yml:832-905`).

4. Docs (manager): the user doc that covers project repositories or service
   keys (find it; else `docs/docs/concepts/mcp-stdio-keys.md` gets a short
   Service keys paragraph) — where to add repositories, and that CFactory
   needs a key with `registry:read` (registry) and `grants:read` (grants).
   → verify by reading.

## Tests

Frontend typecheck, test, lint and format:check as CI runs them.

## Rollback

Revert the commit; frontend only, no data change.

## Plan review

Pending.

## Deviations

None yet.
