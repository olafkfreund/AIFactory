---
status: approved
issue: 2230
spec: spec/2026-12-05-2230-terminal-admin-message.md
coders:
  1: claude # wave rule: Fable-only run, the team's implementer takes each step
  2: claude # wave rule: Fable-only run, the team's implementer takes each step
tiers:
  1: "light — one test function in one file, run by the existing pytest file"
  2: "standard — authz helper on the shell-create route; decision unchanged, only the 403 text; step 1 is its regression check"
reviewers:
  - codex (plan) # default plan reviewer; step 2 is not light
  - codex (diff) # provider other than the implementer
files:
  - apps/web-server/server/routes/terminal.py
  - tests/test_terminal_ownership.py
  - plan/2026-12-05-2230-terminal-admin-message.md
dependencies: []
---

# Plan: Say why a terminal cannot be opened

Branch `fix/2230-terminal-admin-message`, base `dev`. Bug fix, backend only.

Approved decisions (from the spec):

- Opening a terminal keeps needing the project role `admin`. No
  authorization decision, status code or audit record changes.
- When `create_terminal` is refused because the caller's project role is too
  low, the 403 detail is exactly
  `Opening a terminal needs the admin role on this project`
  instead of `Forbidden`.
- The text is set in `apps/web-server/server/routes/terminal.py` only.
  `apps/web-server/server/routes/project_authz.py` is not edited (line 187
  keeps `Forbidden`; other teams edit that file in this wave).
- 401 and 404 from `require_project_role` pass through unchanged. A failure
  of the authorization lookup keeps `Project authorization unavailable`.
- `create_terminal_worktree` (terminal.py line 529) also requires `admin`
  but creates a worktree, so it keeps `Forbidden`.
- No frontend change: `apps/frontend-web/src/lib/api-client.ts:91-99` copies
  the string `detail` into `result.error`,
  `apps/frontend-web/src/components/terminal/usePtyProcess.ts:103` passes it
  to `onError`, and `Terminal.tsx:103-104` prints `Error: <detail>`.
- Out of scope: making the deployment owner an owner or admin of the
  `default` org (the data half of #2230). That is an owner decision; the
  issue stays open for it.

## Steps

1. `tests/test_terminal_ownership.py:120-122`: replace the body of
   `test_member_cannot_open_terminal` with the code below (red until step 2)
   → verify by `apps/backend/.venv/bin/pytest tests/test_terminal_ownership.py -q -k test_member_cannot_open_terminal`,
   which must FAIL on the first `detail` assertion with `'Forbidden'`.

   ```python
   def test_member_cannot_open_terminal(env):
       env.state["members_only"].add("alice")
       a = str(env.root / "a")
       denied = "Opening a terminal needs the admin role on this project"
       for body in ({"cwd": a}, {"projectId": "a"}, {"projectPath": a}):
           res = _create(env, "alice", **body)
           assert (res.status_code, res.json()["detail"]) == (403, denied), body
       # a worktree is not a terminal: its denial keeps the shared text
       worktree = {"terminalId": "t", "name": "x", "projectPath": a}
       res = _as(env, "alice", "post", "/api/terminals/worktrees", json=worktree)
       assert (res.status_code, res.json()["detail"]) == (403, "Forbidden")
       env.state["members_only"].clear()
       assert _create(env, "alice", projectId="a").status_code == 201
       env.state["error"] = True
       res = _create(env, "alice", projectId="a")
       assert (res.status_code, res.json()["detail"]) == (
           403,
           "Project authorization unavailable",
       )
       env.state["error"] = False
       # 401 and 404 from the authorization helper pass through unchanged
       for code, detail in ((401, "Authentication required"), (404, "Project not found")):

           async def refuse(*_args, code=code, detail=detail):
               raise HTTPException(code, detail)

           env.monkeypatch.setattr(terminal, "require_project_role", refuse)
           for body in ({"projectId": "a"}, {"projectPath": a}):
               res = _create(env, "alice", **body)
               assert (res.status_code, res.json()["detail"]) == (code, detail), body
   ```

   Deps: none
   Traps: the file is at the repo root `tests/`, not `apps/web-server/tests`.
   If `apps/backend/.venv` is missing in the worktree: `ln -sfn /mnt/code/Source-home/GitHub/AIFactory/apps/backend/.venv apps/backend/.venv`
   (git-ignored). The `env` fixture replaces `terminal.require_project_role`
   with a fake that raises `HTTPException(403, "Forbidden")` and never
   returns 401 or 404 for a named project, which is why the test swaps in
   `refuse` for those two cases; leave the fixture alone. `HTTPException` is
   already imported in the test file (line 9). Let `ruff format` reflow the
   snippet if it asks. The test pins the wording as a literal on purpose: do not
   import the constant from step 2. Do not commit step 1 alone (red test);
   commit it with step 2.

2. `apps/web-server/server/routes/terminal.py`: three edits → verify by
   `apps/backend/.venv/bin/pytest tests/test_terminal_ownership.py -q`
   (all 19 pass), `ruff check apps/web-server/server/routes/terminal.py tests/test_terminal_ownership.py`,
   and the audit check: the test suite fakes `require_project_role`, so it
   cannot see the audit record. The record is written inside
   `require_project_role` before it raises (`project_authz.py:175-187`), so
   prove by diff that nothing upstream moved:
   `git diff origin/dev --stat -- apps/web-server/server/routes/project_authz.py apps/web-server/server/services/audit_service.py`
   prints nothing, `grep -c TERMINAL_ADMIN_DENIED apps/web-server/server/routes/terminal.py`
   prints `3` (the constant and the two calls; this count does not depend on
   how `ruff format` wraps the calls), and
   `git diff origin/dev -- apps/web-server/server/routes/terminal.py` shows
   that both calls in `create_terminal` keep their first three arguments
   (`user`, the project id, `"admin"`) and only gain the fourth.

   a. Lines 181-192, `_authorize_project`: add the keyword argument and
      rewrite only a 403:

      ```python
      async def _authorize_project(
          user: dict[str, Any] | None,
          project_id: str | None,
          role: str,
          denied: str | None = None,
      ) -> None:
          try:
              async with engine.async_session_factory() as db:
                  await require_project_role(user, project_id, role, db)
          except HTTPException as exc:
              if denied and exc.status_code == 403:
                  raise HTTPException(status_code=403, detail=denied) from exc
              raise
          except Exception as exc:
              raise HTTPException(
                  status_code=403, detail="Project authorization unavailable"
              ) from exc
      ```

   b. Above `_authorize_path` (line 173) add
      `TERMINAL_ADMIN_DENIED = "Opening a terminal needs the admin role on this project"`.
   c. Lines 245 and 275 in `create_terminal`: add
      `TERMINAL_ADMIN_DENIED` as the fourth argument of both
      `_authorize_project(..., "admin")` calls.

   Deps: 1
   Traps: do not touch `_authorize_path` (line 173-178) or its callers at
   lines 399, 505, 529 and 581, nor `_owned`/`may_use` (lines 295, 626, 643,
   670): they keep `Forbidden`/404. Do not edit `project_authz.py`. The
   `except HTTPException` branch must stay before `except Exception`, or the
   new 403 would be turned into `Project authorization unavailable`. Never
   skip the pre-commit hook. Commit steps 1 and 2 together as
   `fix(terminal): say that opening a terminal needs the admin role (#2230)`
   and write `Refs #2230`, not `Fixes`, in the PR: the issue stays open for
   the org-role half.

## Post-merge

1. Nothing to deploy by hand. After the next portal release, a member
   without admin who opens a terminal sees the new text.
2. Owner: decide how the first human owner of the `default` org is set when
   its only owner is the service principal (#2230, data half). Until then the
   owner's account still cannot open a terminal.

## Tests

- `apps/backend/.venv/bin/pytest tests/test_terminal_ownership.py -q` → 19 passed.
- `ruff check apps/web-server/server/routes/terminal.py tests/test_terminal_ownership.py` → no findings.
- `git diff origin/dev --stat -- apps/web-server/server/routes/project_authz.py apps/web-server/server/services/audit_service.py` → empty (audit path untouched).
- No frontend build or test: no frontend file changes.

## Rollback

Revert the fix commit. The detail returns to `Forbidden`; nothing else
depends on the new text.

## Draft review

Codex plan review (`codex exec --sandbox read-only`, reviewer contract),
two rounds, the maximum for this wave. Review output is advice, not
approval.

Round 1: NOT READY, 2 findings, both confirmed and fixed in the plan.

- F1 [blocker] CONFIRMED: the test did not show that 401 and 404 from the
  authorization helper pass through. Fixed: step 1 now injects both and
  asserts status and detail on both `create_terminal` branches.
- F2 CONFIRMED: no check for the unchanged audit record. Fixed: step 2 adds
  the upstream diff check and the call-site check.
- Claim REFUTED by the reviewer: "the worktree has no venv" (the symlink
  already existed). Reworded to "if missing".
- UNVERIFIED: red/green test results; the read-only sandbox could not run
  pytest. The implementer runs them.

Round 2: NOT READY, 2 findings, both confirmed and fixed in the plan. Not
re-reviewed after the fix (round limit).

- F1 CONFIRMED: the database-failure assertion checked the detail but not
  the status. Fixed: it now asserts `(403, "Project authorization unavailable")`.
- F2 CONFIRMED: the call-site `grep` gave a different count after
  `ruff format` wrapped a call. Fixed: replaced by a wrap-independent count
  of the constant plus reading the terminal diff.
- Reviewer confirmed: round 1 gaps closed; the audit write precedes the
  response rewrite; the frontend shows the server's detail.

## Deviations

- Step 2a: the comparison is `exc.status_code == status.HTTP_403_FORBIDDEN`
  (`status` is already imported in `terminal.py`), not the literal `403` of
  the plan's snippet. The literal added one strict-ruff finding (PLR2004,
  34 → 35) and failed the cq ratchet that CI runs on changed
  `apps/web-server` files. Behaviour is the same. The pre-commit hook did not
  catch it because its ratchet covers `apps/backend/*.py` only.

## Evidence

Implementer run, 2026-12-05, steps 1 and 2 in one commit as planned.

- Step 1 red: `pytest tests/test_terminal_ownership.py -q -k test_member_cannot_open_terminal`
  → exit 1, `(403, 'Forbidden') == (403, 'Opening a terminal needs ...')` on the first `detail` assertion.
- Step 2 green: `pytest tests/test_terminal_ownership.py -q` → 19 passed, exit 0.
- `ruff check apps/web-server/server/routes/terminal.py tests/test_terminal_ownership.py` → exit 0;
  `ruff format` on both files → unchanged.
- `git diff origin/dev --stat -- apps/web-server/server/routes/project_authz.py apps/web-server/server/services/audit_service.py` → empty.
- `grep -c TERMINAL_ADMIN_DENIED apps/web-server/server/routes/terminal.py` → 3; the diff shows both
  `create_terminal` calls keep `user`, the project id and `"admin"` and only gain the fourth argument.
- After the deviation: `scripts/cq_ratchet.py --base origin/dev` with CI's arguments → ruff
  exit 0 (34 → 34), mypy exit 0 (unchanged); `pytest tests/test_terminal_ownership.py -q` → 19 passed.

## Review triage

Codex diff review (`codex exec --sandbox read-only`, reviewer contract), one
round, 2026-12-05. Verdict NOT READY, for missing test evidence only; no code
finding, so no fix round and no second review. Review output is advice, not
approval.

- F1 UNVERIFIED by the reviewer: the regression run. Its read-only sandbox
  stopped pytest at fixture setup (`No usable temporary directory found`).
  Closed by the review driver outside the sandbox:
  `pytest tests/test_terminal_ownership.py -q` → 19 passed; `ruff check` and
  `ruff format --check` on both files → clean; `scripts/cq_ratchet.py` with
  CI's arguments → ruff and mypy both "1 unchanged, 0 regressed".
- F2 CONFIRMED, non-blocking, no change: the diff also holds `intent/` and
  `spec/`, which `files:` does not list. They are the required predecessor
  documents of this plan.
- Reviewer confirmed: all three request shapes keep the `admin` check and
  return the new text; 401, 404 and the lookup-failure text pass through; the
  worktree route keeps `Forbidden`; the audit record is written before the
  detail is rewritten; the frontend prints the server's detail.
- Not checked by anyone: the live portal.
