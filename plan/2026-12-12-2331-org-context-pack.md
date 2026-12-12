---
status: draft
issue: 2331
spec: spec/2026-12-12-2331-org-context-pack.md
tiers:
  1: "standard — mechanical byte copy and pin bump, but four files; checked by cmp and the drift gate"
  2: "standard — local new logic in one function plus a helper move, with a new regression test"
  3: "light — one table row in one docs file, checked by grep"
reviewers:
  - claude (plan) # step 2 is standard, so the plan gets one review (the manager's)
  - claude (diff) # the manager session reviews the diff against this plan
files:
  - apps/backend/factory_common/org_context.py # byte copy from the hub
  - apps/backend/factory_common/.hub-sha
  - apps/web-server/factory_common/org_context.py # byte copy, required by the drift gate
  - apps/web-server/factory_common/.hub-sha
  - apps/backend/core/client.py
  - tests/test_org_context_prompt.py
  - docs/docs/environment-reference.md
  - plan/2026-12-12-2331-org-context-pack.md
dependencies:
  - apps/backend/factory_common/.hub-sha # hub pin moves to a commit that holds org_context.py
  - apps/web-server/factory_common/.hub-sha # same pin; the two must be equal
---

# Plan: the coder prompt can carry the repository's org context pack

AIFactory, branch `feat/2331-org-context-pack` off `dev`. The PR says `Closes #2331`. No step is handed off: the three steps are sequential and stay with the team lead.

## Decisions carried from the spec

- **Vendoring.** `org_context.py` is copied byte for byte from the hub (`shared/factory-common/factory_common/org_context.py`) into `apps/backend/factory_common/` and `apps/web-server/factory_common/`. Both `.hub-sha` files move from `b3844b8b224d1ec198afd7a77221eb67b45fe217` to one hub `main` commit that holds the module (`46b35a7f1f8c76a60fc3d0ef20aa70b1775b5df5` on 2026-12-12). Between those two commits the only change under the hub's `factory_common/` is the new file. Neither `__init__.py` changes. The web-server copy exists only to satisfy the drift gate; nothing there calls it.
- **Flag.** `AIFACTORY_ORG_CONTEXT`, on only when its value is `true` (case-insensitive), read from the agent's environment. Off by default. No project-settings toggle.
- **Wiring.** In `apps/backend/core/client.py`:
  - `should_use_org_context()` sits next to `should_use_claude_md()`.
  - A module-level `_system_prompt(base_instructions: str, project_dir: Path, model: str | None) -> str` takes over the block from "Include CLAUDE.md if enabled and present" to the `build_cached_system_str` call (about lines 1067-1088), prints included. `create_client` calls it and keeps the name `base_prompt`.
  - Flag off: today's path, byte-identical output.
  - Flag on: `CLAUDE.md` is not loaded separately, whatever `USE_CLAUDE_MD` says. `build_org_context(project_dir)` is called with no `branch_rules`. Its `.text`, or `None` when it returns `None`, goes to `build_cached_system_str` as `project_context`; `claude_md_content` is `None`. One line is printed: `   - Org context: <n> source(s) in system prompt` or `   - Org context: no org files found`.
  - `from factory_common.org_context import build_org_context` is imported inside the flag-on branch.
- **`apps/backend/core/cache.py` is not changed.** `project_context` already exists and renders under `# Project Context` in the static prefix.
- **Not in this task:** branch rules, a settings toggle, `.factory.yml` overrides (#2174), PFactory and TFactory.
- **Known behaviour while the flag is on:** `CLAUDE.md` is presented as reference material and capped at 16,000 bytes by the pack. The docs row says so.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 With the flag unset the system prompt is byte-identical to today's, with USE_CLAUDE_MD on and off | two flag-off tests in tests/test_org_context_prompt.py comparing against literal expected strings | pre-merge |
| O2 With the flag on and CONTRIBUTING.md plus CODEOWNERS in the repo the prompt holds the pack with both files | flag-on test: org-context tag and both file texts present, before the base instructions | pre-merge |
| O3 With the flag on CLAUDE.md text appears exactly once, also with USE_CLAUDE_MD=true | flag-on test: marker string counted once, Project Instructions heading absent | pre-merge |
| O4 With the flag on and none of the pack's files the prompt is the base instructions alone | flag-on test on an empty temp repo | pre-merge |
| O5 Both vendored copies hold org_context.py byte-identical to the hub at one shared pin on hub main | cmp against the hub file at the pinned commit, equal .hub-sha files, and the factory_common drift check on the PR | pre-merge |

## Steps

Shared setup for every command below:

```bash
cd /tmp/claude-1000/s/923992629301/scratchpad/wt/aif2331 || exit 1
V=/mnt/code/Source-home/GitHub/AIFactory/apps/backend/.venv/bin
HUB=/mnt/code/Source-home/GitHub/Factory
```

1. **Re-vendor.** `git -C $HUB fetch -q origin`, then `PIN=$(git -C $HUB rev-parse origin/main)`. Confirm the hub diff is still one file: `git -C $HUB diff --stat b3844b8b224d1ec198afd7a77221eb67b45fe217 $PIN -- shared/factory-common/factory_common/` must list only `org_context.py`; if it lists more, stop and report. Write `git -C $HUB show $PIN:shared/factory-common/factory_common/org_context.py` to `apps/backend/factory_common/org_context.py` and to `apps/web-server/factory_common/org_context.py`. Write `$PIN` (40 hex characters and a newline) to both `.hub-sha` files.
   → verify by:
   ```bash
   PIN=$(cat apps/backend/factory_common/.hub-sha)
   cmp apps/backend/factory_common/.hub-sha apps/web-server/factory_common/.hub-sha
   for d in apps/backend apps/web-server; do git -C $HUB show $PIN:shared/factory-common/factory_common/org_context.py | cmp - $d/factory_common/org_context.py; done
   git -C $HUB merge-base --is-ancestor $PIN origin/main
   env -u PYTHONPATH PYTHONPATH=apps/backend $V/python -c "from factory_common.org_context import build_org_context"
   ```
   All exit 0 with no output.
   Deps: none
   Traps: never edit or format the vendored file (both directories are excluded from `ruff format`); the pin must be a commit on hub `main` (`.github/scripts/assert-hub-pin-on-main.sh`); both copies move in one commit.

2. **Flag, helper and tests.** Write `tests/test_org_context_prompt.py` first, with the SDK pre-mock and import style of `tests/test_mcp_env_keys.py`. Each test uses `tmp_path` as the repo, `monkeypatch.setenv`/`delenv` for `AIFACTORY_ORG_CONTEXT` and `USE_CLAUDE_MD`, calls `core.client._system_prompt("BASE", tmp_path, None)`, and is typed (`-> None`, typed arguments):
   - flag unset, `USE_CLAUDE_MD` unset → result `== "BASE"`;
   - flag unset, `USE_CLAUDE_MD=true`, `CLAUDE.md` holding `hello` → result `== "# Project Instructions (from CLAUDE.md)\n\nhello\n\nBASE"`;
   - flag on, `CONTRIBUTING.md` and `CODEOWNERS` with distinct marker strings → result contains `<org-context>` and both markers, each at an index below that of `BASE`, and ends with `BASE`;
   - flag on, `USE_CLAUDE_MD=true`, `CLAUDE.md` holding a marker → `result.count(marker) == 1` and `"Project Instructions (from CLAUDE.md)"` not in the result;
   - flag on, empty repo → result `== "BASE"`.

   Run the tests and keep the failing output for the red line (`_system_prompt` does not exist yet). Then change `apps/backend/core/client.py` as the wiring decision says and run again.
   → verify by:
   ```bash
   env -u PYTHONPATH PYTHONPATH=apps/backend:apps/web-server $V/python -m pytest -q -p no:cacheprovider tests/test_org_context_prompt.py tests/test_cache_blocks.py
   $V/python scripts/cq_ratchet.py --base origin/dev --ruff $V/ruff --config standards/ruff.toml --paths 'apps/backend/*.py' 'apps/web-server/*.py' 'scripts/*.py'
   $V/python scripts/cq_ratchet.py --tool mypy --base origin/dev --mypy $V/mypy --config standards/mypy.ini --paths 'apps/backend/*.py' 'apps/web-server/*.py' 'scripts/*.py'
   $V/ruff format --check apps/backend/core/client.py tests/test_org_context_prompt.py
   ```
   Tests pass; both ratchets report no regression; format is clean.
   Red run: the same pytest command before the `client.py` change fails on every test with `AttributeError` for `_system_prompt`.
   Deps: 1
   Traps: the three status prints move with the block, unchanged, so the flag-off console output stays the same; `create_client` passes its existing `model` and `project_dir` values; do not touch `core/cache.py`; the new test file lives in `tests/` (a collected path) and is not a production module.

3. **Docs.** In `docs/docs/environment-reference.md`, directly under the `USE_CLAUDE_MD` row (about line 243), add:
   `| `AIFACTORY_ORG_CONTEXT` | off | no | Inject the repository's org context pack (CONTRIBUTING, CODEOWNERS, AGENTS.md, CLAUDE.md, PR and issue templates, ADRs) into the agent context as reference material (`core/client.py`). While on it replaces the `USE_CLAUDE_MD` injection, and `CLAUDE.md` is capped at 16,000 bytes. |`
   → verify by: `grep -c 'AIFACTORY_ORG_CONTEXT' docs/docs/environment-reference.md` → 1
   Deps: 2
   Traps: none

## Post-merge

None. The flag is off by default; nothing is deployed or configured.

## Tests

The commands under steps 1 to 3, all green, plus the `factory_common drift` check on the PR.

## Rollback

Revert the merge commit. The old pin and module set come back together.

## Deviations

None yet.

## Evidence

## Review triage
