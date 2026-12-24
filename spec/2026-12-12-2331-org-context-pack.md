---
status: approved
issue: 2331
intent: intent/2026-12-12-2331-org-context-pack.md
---

# Spec: the coder prompt can carry the repository's org context pack

## Design

### Re-vendor `factory_common`

- Copy `shared/factory-common/factory_common/org_context.py` from the hub into `apps/backend/factory_common/` and `apps/web-server/factory_common/`, byte for byte.
- Set both `.hub-sha` files to one hub `main` commit that holds the module (today `46b35a7f1f8c76a60fc3d0ef20aa70b1775b5df5`; the old pin is `b3844b8b224d1ec198afd7a77221eb67b45fe217`).
- Between the old pin and hub `main` the only change under `shared/factory-common/factory_common/` is the new file (`git diff --stat` in the hub, checked 2026-12-12), so no other vendored module changes. The hub's `__init__.py` does not import the module, and neither do the copies.
- The web-server copy gets the file only because the drift gate (`.github/workflows/cq-factory-common-drift.yml`) requires the same module set at one pin in every copy. Nothing in `apps/web-server` calls it.

### Flag and wiring in `apps/backend/core/client.py`

- `should_use_org_context()` next to `should_use_claude_md()`: true only when `AIFACTORY_ORG_CONTEXT` is `true` (case-insensitive), the same rule as `USE_CLAUDE_MD`.
- A new module-level helper `_system_prompt(base_instructions, project_dir, model) -> str` takes over the block that `create_client` runs today from "Include CLAUDE.md if enabled" to the `build_cached_system_str` call (about lines 1067-1088), prints included. `create_client` calls it. The move is what makes the prompt testable without building a client.
- In the helper:
  - flag off: today's code path, unchanged (`CLAUDE.md` only when `USE_CLAUDE_MD` is on);
  - flag on: `CLAUDE.md` is not loaded separately, whatever `USE_CLAUDE_MD` says. `build_org_context(project_dir)` is called with no `branch_rules`; its `.text` (or nothing, when it returns `None`) is passed to `build_cached_system_str` as `project_context`. One status line is printed: the number of sources included, or "no org files found".
- `apps/backend/core/cache.py` is not changed. `project_context` is an existing parameter that `create_client` does not use today; it renders the text under a `# Project Context` heading in the static prefix, before the base instructions. The existing prefix hash and cache-floor warnings then cover the pack. The pack text is deterministic for a given repository state, so the prefix stays stable between sessions; that is the "cache by digest" the hub plan asks for, with no second cache.
- The import is `from factory_common.org_context import build_org_context`, inside the helper's flag-on branch, so a flag-off run never loads the module.

### Docs

One row for `AIFACTORY_ORG_CONTEXT` in `docs/docs/environment-reference.md`, under `USE_CLAUDE_MD`, saying that it replaces the `CLAUDE.md` injection while on.

## Alternatives rejected

- **Both injections on together.** `CLAUDE.md` would be in the prompt twice, once as instructions and once as reference material.
- **A new `org_context` parameter on `build_cached_system_str`.** More code and a second function to change (`build_cached_system_blocks`) for a different heading only.
- **Passing the pack as `claude_md_content`.** The heading would read "Project Instructions (from CLAUDE.md)" over text that says it is not instructions.
- **Branch rules now.** `create_client` holds no provider client; fetching protection there adds a network call and a failure path to every agent start. A follow-up can pass rules the PR endgame already builds.
- **A per-project settings toggle** (`project_env.py` allowlist, settings route, UI). Not needed to prove the wiring; the flag is read from the agent's environment like `AIFACTORY_GRAPHIFY_ENABLED`.
- **A pip dependency on the hub package.** The repo vendors hub layers behind a drift gate.

## Risks

- **`CLAUDE.md` changes role while the flag is on.** The pack presents it as reference material, capped at 16,000 bytes, where today it is injected whole as "Project Instructions". An operator who turns the flag on for a repository that relies on a long `CLAUDE.md` gets less of it. The docs row says so; the flag is off by default.
- **Prompt size.** The pack is bounded at 64,000 bytes of file bodies. It sits in the cached static prefix.
- **Untrusted repository text.** Confinement to the checkout, the byte limits, redaction and tag escaping are the hub module's, tested in the hub. This task adds no reader of its own.
- **Ratchet on the vendored file.** `scripts/cq_ratchet.py` runs ruff and `mypy --strict` on changed Python. The file passes the hub's checks; if AIFactory's stricter config flags it, the fix belongs in the hub, not in the copy.
- **The helper move.** A slip changes the default prompt for every agent. O1's test pins the flag-off output for both `USE_CLAUDE_MD` values.

## Verification

- O1: unit test of `_system_prompt` with the flag unset: with `USE_CLAUDE_MD` unset the result equals the base instructions; with `USE_CLAUDE_MD=true` and a `CLAUDE.md` in a temp repo it equals `"# Project Instructions (from CLAUDE.md)\n\n<text>\n\n<base>"`.
- O2: unit test with the flag on and a temp repo holding `CONTRIBUTING.md` and `CODEOWNERS`: the result contains `<org-context>` and both files' text, before the base instructions.
- O3: unit test with the flag on, `USE_CLAUDE_MD=true` and a `CLAUDE.md` holding a marker string: the marker occurs once and the "Project Instructions (from CLAUDE.md)" heading is absent.
- O4: unit test with the flag on and an empty temp repo: the result equals the base instructions.
- O5: `cmp` of each vendored `org_context.py` against the hub file at the pinned commit, both `.hub-sha` files equal, and the `factory_common drift` check green on the PR.
