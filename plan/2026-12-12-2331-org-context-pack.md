---
status: approved
issue: 2331
spec: spec/2026-12-12-2331-org-context-pack.md
tiers:
  1: "standard — mechanical byte copy, pin bump and two README bullets, but six files; checked by cmp and the drift gate"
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
  - apps/backend/factory_common/README.md # module list
  - apps/web-server/factory_common/README.md # module list
  - apps/backend/core/client.py
  - tests/test_org_context_prompt.py
  - docs/docs/environment-reference.md
  - docs/docs/compliance/autonomy-matrix.md # regenerated: core.client gains one import
  - docs/static/compliance/autonomy-matrix.json # regenerated with the .md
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
  - Flag on: `CLAUDE.md` is not loaded separately, whatever `USE_CLAUDE_MD` says. `build_org_context(project_dir)` is called with no `branch_rules`. Its `.text`, or `None` when it returns `None`, goes to `build_cached_system_str` as `project_context`; `claude_md_content` is `None`. One status line is printed, `   - Org context: <n> source(s) in system prompt` or `   - Org context: no org files found`, followed by the same blank `print()` that follows the `CLAUDE.md` status line today, so the console block keeps its shape on both paths.
  - `from factory_common.org_context import build_org_context` is imported inside the flag-on branch.
- **`apps/backend/core/cache.py` is not changed.** `project_context` already exists and renders under `# Project Context` in the static prefix.
- **Not in this task:** branch rules, a settings toggle, `.factory.yml` overrides (#2174), PFactory and TFactory.
- **READMEs.** Both `apps/*/factory_common/README.md` module lists name five modules after this change: `secrets`, `http`, `logsafe`, `url_safety`, `org_context`. The backend list gains `org_context`; the web-server list gains `url_safety` (already vendored there, missing from the list) and `org_context`.
- **Known behaviour while the flag is on.** `CLAUDE.md` is handled by the pack, which changes four things. The docs row and the PR body name all four:
  - (a) bytes past 16,000 are dropped, with a `[truncated: CLAUDE.md cut at 16000 bytes]` line;
  - (b) the text is passed through `redact()` and the pack's own tags in it are escaped;
  - (c) it is framed as reference material under `# Project Context`, not as instructions under `# Project Instructions (from CLAUDE.md)`;
  - (d) it is included even when `USE_CLAUDE_MD` is unset.
- **Branch rules** are deferred to a follow-up issue, filed when the PR opens (see Post-merge).

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 With the flag unset the system prompt is byte-identical to today's, with USE_CLAUDE_MD on and off | two flag-off tests in tests/test_org_context_prompt.py comparing against literal expected strings | pre-merge |
| O2 With the flag on and CONTRIBUTING.md plus CODEOWNERS in the repo the prompt holds the pack with both files | flag-on test: org-context tag and both file texts present, before the base instructions | pre-merge |
| O3 With the flag on CLAUDE.md text appears exactly once, also with USE_CLAUDE_MD=true | flag-on test: marker string counted once, Project Instructions heading absent; plus the cap test: a 20 KB CLAUDE.md gives the line [truncated: CLAUDE.md cut at 16000 bytes] | pre-merge |
| O4 With the flag on and none of the pack's files the prompt is the base instructions alone | flag-on test on an empty temp repo | pre-merge |
| O5 Both vendored copies hold org_context.py byte-identical to the hub at one shared pin on hub main | cmp against the hub file at the pinned commit, equal .hub-sha files, and the factory_common drift check on the PR | pre-merge |

## Steps

Shared setup for every command below:

```bash
cd /tmp/claude-1000/s/923992629301/scratchpad/wt/aif2331 || exit 1
V=/mnt/code/Source-home/GitHub/AIFactory/apps/backend/.venv/bin
HUB=/mnt/code/Source-home/GitHub/Factory
```

1. **Re-vendor.** `git -C $HUB fetch -q origin`, then `PIN=$(git -C $HUB rev-parse origin/main)`. Confirm the hub diff is still one file: `git -C $HUB diff --stat b3844b8b224d1ec198afd7a77221eb67b45fe217 $PIN -- shared/factory-common/factory_common/` must list only `org_context.py`; if it lists more, stop and report. Write `git -C $HUB show $PIN:shared/factory-common/factory_common/org_context.py` to `apps/backend/factory_common/org_context.py` and to `apps/web-server/factory_common/org_context.py`. Write `$PIN` (40 hex characters and a newline) to both `.hub-sha` files. In `apps/backend/factory_common/README.md` add a `factory_common.org_context` bullet after `url_safety`: `build_org_context()`, the bounded, redacted org context prompt section with a digest. In `apps/web-server/factory_common/README.md` add a `factory_common.url_safety` bullet (the SSRF guard `assert_safe_outbound_url()`) and the same `org_context` bullet after `logsafe`.
   → verify by:
   ```bash
   PIN=$(cat apps/backend/factory_common/.hub-sha)
   cmp apps/backend/factory_common/.hub-sha apps/web-server/factory_common/.hub-sha
   for d in apps/backend apps/web-server; do git -C $HUB show $PIN:shared/factory-common/factory_common/org_context.py | cmp - $d/factory_common/org_context.py; done
   git -C $HUB merge-base --is-ancestor $PIN origin/main
   env -u PYTHONPATH PYTHONPATH=apps/backend $V/python -c "from factory_common.org_context import build_org_context"
   grep -c '^- `factory_common\.' apps/backend/factory_common/README.md apps/web-server/factory_common/README.md
   ```
   All exit 0; the `grep` prints 5 for each README and nothing else prints.
   Deps: none
   Traps: never edit or format the vendored file (both directories are excluded from `ruff format`); the pin must be a commit on hub `main` (`.github/scripts/assert-hub-pin-on-main.sh`); both copies move in one commit.

2. **Flag, helper and tests.** Write `tests/test_org_context_prompt.py` first, with the SDK pre-mock and import style of `tests/test_mcp_env_keys.py`. Each test uses `tmp_path` as the repo, `monkeypatch.setenv`/`delenv` for `AIFACTORY_ORG_CONTEXT` and `USE_CLAUDE_MD`, calls `core.client._system_prompt("BASE_MARK", tmp_path, None)`, and is typed (`-> None`, typed arguments):
   - flag unset, `USE_CLAUDE_MD` unset → result `== "BASE_MARK"`;
   - flag unset, `USE_CLAUDE_MD=true`, `CLAUDE.md` holding `hello` → result `== "# Project Instructions (from CLAUDE.md)\n\nhello\n\nBASE_MARK"`;
   - flag on, `CONTRIBUTING.md` holding `CONTRIB_MARK` and `CODEOWNERS` holding `OWNERS_MARK` → result contains `<org-context>` and both markers, each at an index below `result.rindex("BASE_MARK")`, and ends with the base instructions; `capsys` shows the status line `   - Org context: 2 source(s) in system prompt` followed by one blank line;
   - flag on, `USE_CLAUDE_MD=true`, `CLAUDE.md` holding `CLAUDE_MARK` → `result.count("CLAUDE_MARK") == 1` and `"Project Instructions (from CLAUDE.md)"` not in the result;
   - flag on, a 20,000-byte `CLAUDE.md` → result contains the line `[truncated: CLAUDE.md cut at 16000 bytes]`;
   - flag on, empty repo → result `== "BASE_MARK"`.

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
   Traps: the three status prints and the blank `print()` move with the block, unchanged, so the flag-off console output stays the same; `create_client` passes its existing `model` and `project_dir` values; do not touch `core/cache.py`; the new test file lives in `tests/` (a collected path) and is not a production module.

3. **Docs.** In `docs/docs/environment-reference.md`, directly under the `USE_CLAUDE_MD` row (about line 243), add:
   `| `AIFACTORY_ORG_CONTEXT` | off | no | Inject the repository's org context pack (CONTRIBUTING, CODEOWNERS, AGENTS.md, CLAUDE.md, PR and issue templates, ADRs) into the agent context as reference material (`core/client.py`). While on it replaces the `USE_CLAUDE_MD` injection: `CLAUDE.md` is included even when `USE_CLAUDE_MD` is unset, is cut at 16,000 bytes, is redacted and tag-escaped, and appears under `# Project Context` instead of `# Project Instructions`. |`
   → verify by: `grep -c 'AIFACTORY_ORG_CONTEXT' docs/docs/environment-reference.md` → 1
   Deps: 2
   Traps: none

## Post-merge

1. No deploy and no configuration: the flag is off by default.
2. Follow-up, filed when the PR opens and linked from the PR body: an AIFactory issue to pass `branch_rules` to `build_org_context` from the protection and required checks the PR endgame already builds.

## Tests

The commands under steps 1 to 3, all green, plus the `factory_common drift` check on the PR.

## Rollback

Revert the merge commit. The old pin and module set come back together.

## Deviations

- **CI: the autonomy matrix is regenerated.** `core.client` now imports `factory_common.org_context`, so the import-reach counts of `server.services.pr_review_service` (401→402) and `server.services.pr_endgame` (467→468) went up by one and `gen_autonomy_matrix.py --check` failed. Regenerated with `scripts/gen_autonomy_matrix.py`; no gate classification changed. Both files added to `files:` and the plan re-approved.
- **Step 2: the `build_org_context` import is at module top,** not inside the flag-on branch. A second in-function import raised the file's `PLC0415` count and failed the ruff ratchet. The module is stdlib-only and `core/auth.py` already imports `factory_common` at module top, so a flag-off run now loads one more small module and nothing else changes.
- **Step 2: one status `print`.** Each branch sets a status string and a single `print(f"   - {status}")` follows, then the blank `print()`. Two extra `print` calls failed the ratchet on `T201`. The console text is the same on every path; the flag-off tests do not capture it, the two flag-on tests do.
- **Step 2: typed local for the return.** `build_cached_system_str` is `Any` to mypy under the shared config, so the result is bound to a `str` local before it is returned; returning it directly added a `no-any-return` error.
- **Step 2: the red run is an `ImportError` at collection,** not an `AttributeError` per test, because the test module imports `_system_prompt` by name like `tests/test_mcp_env_keys.py` does.

## Evidence

- 1: `for d in apps/backend apps/web-server; do git -C $HUB show $PIN:shared/factory-common/factory_common/org_context.py | cmp - $d/factory_common/org_context.py; done` → no output, exit 0 (PIN 46b35a7f1f8c76a60fc3d0ef20aa70b1775b5df5, an ancestor of hub origin/main)
- 1: `cmp apps/backend/factory_common/.hub-sha apps/web-server/factory_common/.hub-sha` → no output, exit 0
- 1: `grep -c '^- .factory_common\.' apps/backend/factory_common/README.md apps/web-server/factory_common/README.md` → 5 and 5
- 2: `env -u PYTHONPATH PYTHONPATH=apps/backend:apps/web-server $V/python -m pytest -q -p no:cacheprovider tests/test_org_context_prompt.py tests/test_cache_blocks.py` → 33 passed
- 2: `$V/python scripts/cq_ratchet.py --base origin/dev --ruff $V/ruff --config standards/ruff.toml --paths 'apps/backend/*.py' 'apps/web-server/*.py' 'scripts/*.py'` → 1 changed file checked (1 improved, 0 unchanged, 0 regressed)
- 2: `$V/python scripts/cq_ratchet.py --tool mypy --base origin/dev --mypy $V/mypy --config standards/mypy.ini --paths 'apps/backend/*.py' 'apps/web-server/*.py' 'scripts/*.py'` → 1 changed file checked (0 improved, 1 unchanged, 0 regressed)
- 2: `$V/ruff format --check apps/backend/core/client.py tests/test_org_context_prompt.py` → 2 files already formatted
- 2 red: `env -u PYTHONPATH PYTHONPATH=apps/backend:apps/web-server $V/python -m pytest -q -p no:cacheprovider tests/test_org_context_prompt.py` (before the client.py change) → 1 error during collection: ImportError: cannot import name '_system_prompt' from 'core.client'
- 3: `grep -c 'AIFACTORY_ORG_CONTEXT' docs/docs/environment-reference.md` → 1
- O1: `pytest tests/test_org_context_prompt.py -q -k flag_off` → 2 passed
- O2: `pytest tests/test_org_context_prompt.py -q -k includes_pack_before_base` → 1 passed
- O3: `pytest tests/test_org_context_prompt.py -q -k "claude_md_once or caps_claude_md"` → 2 passed
- O4: `pytest tests/test_org_context_prompt.py -q -k empty_repo` → 1 passed
- O5: `for d in apps/backend apps/web-server; do git -C $HUB show $(cat $d/factory_common/.hub-sha):shared/factory-common/factory_common/org_context.py | cmp - $d/factory_common/org_context.py; done` → no output, exit 0; both pins are 46b35a7f1f8c76a60fc3d0ef20aa70b1775b5df5

## Review triage

- claude-plan r1: 6 findings
- claude-plan r1 F1 no test for the 16,000-byte CLAUDE.md cap and no Done-when row for it => fixed (plan): sixth test added in step 2; the proof sits in the O3 row, because the table is one row per intent outcome and the intent has five
- claude-plan r1 F2 Known behaviour names only two of the four flag-on CLAUDE.md changes => fixed (plan)
- claude-plan r1 F3 the branch_rules deferral has no follow-up issue => fixed (plan)
- claude-plan r1 F4 the blank print() after the status line is unspecified on the flag-on path => fixed (plan)
- claude-plan r1 F5 the two factory_common README module lists go stale => fixed (plan)
- claude-plan r1 F6 marker strings could match the base text by accident => fixed (plan)
- claude-diff r1: 3 findings
- claude-diff r1 F1 the "Org context: N source(s)" status counts only file blocks, so an ADR-only pack prints 0 sources => rejected: cosmetic console text; the pack is injected correctly
- claude-diff r1 F2 no AIFactory test proves redaction in the prompt => rejected: the hub module owns redaction and its tests cover it; the vendored file is byte-identical (cmp)
- claude-diff r1 F3 the test inserts apps/backend into sys.path itself, so the PYTHONPATH=apps/backend run proves nothing about the env var => rejected: the import question is settled by core.auth already importing factory_common at module top
