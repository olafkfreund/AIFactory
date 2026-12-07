---
status: approved
issue: 2178
spec: spec/2026-12-05-2178-handback-tested-sha.md
coders:
  1: claude # Fable-only wave; independent of step 3 and passes its own check alone.
  2: claude # Fable-only wave; small route wiring after step 1.
  3: claude # Fable-only wave; independent of steps 1-2 and passes its own check alone.
tiers:
  1: "standard — local new logic in the handback path, with regression tests on a real git repo"
  2: "light — three-line route wiring with a route test"
  3: "standard — local new logic in the adopted-PR watcher, with regression tests"
reviewers:
  - codex (plan) # Check the ancestor rule, the duplicate ordering and the line references.
  - codex (diff) # Independent read of the diff against this plan.
files:
  - apps/backend/qa/correction.py
  - apps/web-server/server/routes/execution.py
  - apps/web-server/server/services/pr_endgame.py
  - tests/test_handback_contract.py
  - apps/web-server/tests/test_correction_job_backend.py
  - apps/web-server/tests/test_pr_endgame.py
  - plan/2026-12-05-2178-handback-tested-sha.md
dependencies: []
---

# Plan: refuse a stale TFactory handback; detect a head change during the ready flip

Two small changes from #2178, both AIFactory-only. Approved decisions, copied from the spec:

- **Stale rule.** A handback with a `tested_sha` is refused only when AIFactory can prove the
  task head moved past that commit. Two proofs, either is enough:
  - *Superseded marker*: `<spec>/handback_superseded/<tested_sha>` exists. `publish_correction`
    writes it for the receipt's `pre_fix_sha` after it pushes a fix. Both correction backends
    push through `publish_correction`; the Job backend pushes from a disposable clone and
    never moves the local branch, so ancestry alone would miss it.
  - *Ancestry*: the local task head resolves, differs from `tested_sha`, and
    `git merge-base --is-ancestor <tested_sha> <head>` exits 0.

  Any other outcome (no marker and: head not resolved, exit 1, exit 128, git cannot run) is
  accepted as today. Plain inequality is not used: on the adopted packed path the local
  branch can lag the tested commit, and TFactory's write-back commit (#2258) is a child of
  the head. Neither has a marker or is an ancestor of the local head, so neither is refused.
  The git reads run in `asyncio.to_thread`.
- **Order.** The check runs before the receipt is created and is skipped when that receipt
  already exists, so a replay of an accepted handback still answers `duplicate`.
- **Retry.** `apply_correction(..., retry=True)` skips the check. The route passes `True` only
  on the existing rejected-approval retry. No request field; the OpenAPI files do not change.
- **`tested_sha` stays optional.** Requiring it waits for TFactory#1744.
- **Ready race.** After a successful ready flip the watcher re-reads the PR head. If it
  changed or cannot be read, the PR goes back to draft (`gh pr ready --undo`) and the loop
  verifies the new head. If the undo fails the result is `ready: False` with
  `factory:needs-human`. The window is detected, not closed.

Line numbers are for `origin/dev` at `34e19b4b`. Run every command from the repository root.

## Steps

1. `apps/backend/qa/correction.py:133-135`, `:437-448` and `:518-532`,
   `tests/test_handback_contract.py` (new tests after the one at `:421`, one assertion in the
   test at `:644`): refuse a provably stale `tested_sha` → verify by
   `apps/backend/.venv/bin/pytest tests/test_handback_contract.py -q`
   - Add the constant `_SUPERSEDED_DIR = "handback_superseded"` next to `_HANDBACK_RECORD`
     (`:53`).
   - In `publish_correction`, after the `with authed_push_url` block that holds the `git("push", ...)` line (`:134`) and before
     `head = git("rev-parse", "HEAD")`, mark the fixed commit. The value comes from a file,
     so check its shape before it becomes a file name:

     ```python
     pre_fix = str(receipt.get("pre_fix_sha") or "").lower()
     if re.fullmatch(r"[0-9a-f]{40}", pre_fix):
         with contextlib.suppress(OSError):  # a lost marker only loses the stale proof
             (spec_dir / _SUPERSEDED_DIR).mkdir(exist_ok=True)
             (spec_dir / _SUPERSEDED_DIR / pre_fix).touch()
     ```

   - Add a module-level helper above `apply_correction`:

     ```python
     def _head_moved_past(repo: Path, tested: str, head: str) -> bool:
         """True only when ``head`` provably descends from ``tested`` (#2178)."""
         try:
             return (
                 subprocess.run(  # noqa: S603
                     ["git", "merge-base", "--is-ancestor", tested, head],  # noqa: S607
                     cwd=repo,
                     capture_output=True,
                     timeout=30,
                     check=False,
                 ).returncode
                 == 0
             )
         except (OSError, subprocess.SubprocessError):
             return False
     ```

   - Add the keyword `retry: bool = False` to `apply_correction` after `tested_sha` (`:447`)
     and one line for it in the docstring.
   - `:527`: compute `located` when `tfactory_task_id or tested_sha` (today: only
     `tfactory_task_id`). The locator runs git and can raise; with a `tested_sha` an
     unresolved head must not abort the handback:

     ```python
     try:
         located = (
             await asyncio.to_thread(_locate_build_commit, spec, spec.name)
             if tfactory_task_id or tested_sha
             else None
         )
     except (OSError, subprocess.SubprocessError):
         if not tested_sha:
             raise  # as today: pre_fix_sha would silently change the receipt key
         located = None
     ```

     Leave `pre_fix_sha` (`:528-530`) as it is.
   - Split the `if tfactory_task_id:` block (`:532`) in two. The first part keeps only the
     `key = ...` and `reservation = ...` statements. Then add the refusal, then continue the
     rest of the old block, unchanged and at the same indentation, under
     `if reservation is not None:`. The receipt test comes before the git probe, so a replay
     never runs it, and the marker test comes before git:

     ```python
     if (
         tested_sha
         and not retry
         and not (reservation is not None and reservation.exists())
         and (
             (spec / _SUPERSEDED_DIR / pre_fix_sha).exists()
             or (
                 located is not None
                 and pre_fix_sha != located[1].lower()
                 and await asyncio.to_thread(
                     _head_moved_past, located[0], pre_fix_sha, located[1]
                 )
             )
         )
     ):
         _log.warning(
             "handback REJECTED correlation_key=%s: stale tested SHA", correlation_key
         )
         return {
             "success": False,
             "rejected": True,
             "started": False,
             "stale": True,
             "message": "Stale tested SHA: the task head has moved past it",
         }
     ```

   - Tests, in `tests/test_handback_contract.py` after the test at `:421`. Build a real
     repository in `tmp_path / "proj"` with `git init` and two empty commits
     (`git -c user.name=t -c user.email=t@example.com commit --allow-empty -m ...`; the file
     already imports `subprocess` and carries `# ruff: noqa: S603, S607`). Read `old` and
     `head` with `git rev-parse`. Patch the locator as the W2 test does:
     `monkeypatch.setattr(tfactory_client, "_locate_build_commit", lambda *_a, **_k: (proj, head))`.
     Cases, each with `tfactory_task_id="tf-1"` and a recording `fixer_fn`:
     - `tested_sha=old` → `rejected`, `stale` and not `started`; the fixer did not run;
       `QA_FIX_REQUEST.md`, `handback_received.json` and `handback_receipts/` do not exist.
     - `tested_sha=head` → `started`. Same with `head.upper()` in a fresh spec directory.
     - `tested_sha=old, retry=True` → `started`.
     - `tested_sha="f" * 40` (unknown to the repository, git exit 128) → `started`.
     - Reverse direction (git exit 1): the locator returns `old`, `tested_sha=head` → `started`.
     - The locator raises `subprocess.TimeoutExpired("git", 1)` and `tested_sha=old` →
       `started`.
     - Replay: patch the locator to return `old`, send `tested_sha=old` (started). Write a
       pending `<receipt>.pushed` file as the test at `:421` does, patch
       `tfactory_client.send_fix_completed` to record, patch the locator to return `head`
       and `qa.correction._head_moved_past` to fail the test if called. Send the same
       request again → `duplicate is True`, not `rejected`, and the callback was delivered.
     - `tested_sha=old` without `tfactory_task_id` → `rejected` and `stale`.
     - Marker, no repository (the locator is not patched and resolves nothing): create
       `spec / "handback_superseded" / ("a" * 40)`, send `tested_sha="A" * 40` → `rejected`
       and `stale`; with `retry=True` → `started`.
     - In `test_publish_correction_pushes_task_branch` (`:644`): before the call, write
       `handback_received.json` with `{"pre_fix_sha": <the base commit SHA>}`; after it,
       assert `spec / "handback_superseded" / <that SHA>` exists.

   Deps: none
   Traps: the import of `_locate_build_commit` at `:518` is function-local on purpose; keep
   it there so the tests can patch `tfactory_client._locate_build_commit`. Do not move the
   check above the `if not confirm:` preview return. Do not create `handback_receipts/`
   before the refusal: `reservation.parent.mkdir` stays after it. `tested_sha` is 40-hex
   checked at `:520` before `pre_fix_sha` is used as a file name; keep that order. The Job
   backend's fixer runs in a pod and the web server process may restart meanwhile: the marker
   is a file in the spec directory for that reason, not process state. `completion_orchestration.py:515`
   and `:613` call `apply_correction` without `tested_sha`; do not touch them. The function
   already carries `# noqa: PLR0912, PLR0915`; if ruff reports `PLR0911` (returns), add it to
   that comment instead of restructuring. The existing tests at `:421`, `:477` and `:595-640`
   use SHAs with no repository, so the locator returns `None` and they must stay green
   unchanged.

2. `apps/web-server/server/routes/execution.py:1916-1938`,
   `apps/web-server/tests/test_correction_job_backend.py` (after `:429`): pass the retry →
   verify by
   `apps/backend/.venv/bin/pytest apps/web-server/tests/test_correction_job_backend.py tests/audit/test_task_action_audit.py -q -o asyncio_mode=auto`
   - Before the `if request.confirm and approval_rejected(spec_dir):` block (`:1919`) set
     `retry = False`; inside the block set `retry = True`; pass `retry=retry` to
     `apply_correction` (`:1928`).
   - Tests, using the existing `route` fixture, which records the keyword arguments:
     - default request → `route[0]["retry"] is False`;
     - with `monkeypatch.setattr(execution, "approval_rejected", lambda _d: True)` and
       `monkeypatch.setattr(execution, "require_approval_clear", lambda *_a, **_k: None)` →
       `route[0]["retry"] is True`.

   Deps: 1
   Traps: do not add a field to `ApplyCorrectionRequest` (`:171`) and do not touch
   `apps/web-server/openapi.yaml` or `openapi-optin.yaml`. Read `approval_rejected` before
   `apply_correction` runs: the wrapped fixer clears the rejection later. If a fake
   `apply_correction` in another test has a fixed signature without `**kw`, add `**_kw` to
   that fake only.

3. `apps/web-server/server/services/pr_endgame.py:919-941` and `:2318-2334`,
   `apps/web-server/tests/test_pr_endgame.py` (after the test at `:644`): detect a head change
   during the ready flip → verify by
   `apps/backend/.venv/bin/pytest apps/web-server/tests/test_pr_endgame.py apps/web-server/tests/test_w2_approved_branch_handoff.py -q -o asyncio_mode=auto`
   - After `mark_pr_ready` (ends at `:941`) add:

     ```python
     def mark_pr_draft(
         owner: str, repo: str, pr: int, *, runner: Runner = _default_runner
     ) -> bool:
         """Convert a PR back to draft (#2178). Never raises: a failure is False."""
         try:
             return runner(
                 ["gh", "pr", "ready", str(pr), "--repo", f"{owner}/{repo}", "--undo"],
                 None,
             ).ok
         except Exception:  # noqa: BLE001 - the caller must still label needs-human
             return False
     ```

   - In `_finish_adopted_pr` replace the `if ready: ... return` / `break` tail (`:2328-2333`):

     ```python
     if not ready:
         break
     if head == await asyncio.to_thread(_pr_head, owner, repo, pr, runner):
         await _adopted_issue_label(
             spec_dir, project_id, f"{owner}/{repo}", "factory:done"
         )
         return {"pr": pr, "ready": True, "merged": False}
     # The head moved during the flip: back to draft, then verify the new head.
     if not await asyncio.to_thread(mark_pr_draft, owner, repo, pr, runner=runner):
         break
     ```

     Control then falls through to the existing `await asyncio.sleep(_POLL_INTERVAL_SECONDS)`.
   - Replace the comment at `:2324` with:
     `# shortcut: GitHub cannot flip on an expected head, so a head change is only detected after the flip (the PR is briefly ready); use a conditional API when one exists.`
   - Tests, calling `pe._finish_adopted_pr` directly. Setup for each: `pe.asyncio.sleep`
     patched to an async no-op (do not set `_POLL_INTERVAL_SECONDS` to 0: `:2318` divides by
     it); `pe._pr_head` patched to pop the next value from a list (this replaces the autouse
     `deadbeef` stand-in, so `None` stays `None`); `pe._adopted_issue_label` patched to record
     its label; one shared `events` list to which the gate appends `("gate", head)` and the
     runner function appends `"ready"` or `"undo"` per `gh pr ready` argv. `a` and `b` are
     40-hex.
     - heads `a, a, b, b, b, b` → `events == [("gate", a), "ready", "undo", ("gate", b), "ready"]`;
       the result is `{"pr": ..., "ready": True, "merged": False}`; `factory:done` was
       applied exactly once.
     - heads `a, a, None, b, b, b` (unreadable after the flip) → the same `events` and result.
     - heads `a, a, b` with the runner returning `CmdResult(1, "", "no")` for `--undo` →
       `ready is False`, the last label is `factory:needs-human`, `factory:done` was never
       applied.
     - the same with the runner raising `subprocess.TimeoutExpired("gh", 1)` for `--undo` →
       the same outcome, and no exception leaves `_finish_adopted_pr`.
     - last poll: `monkeypatch.setattr(pe, "_MAX_POLL_MINUTES", 0)` (one iteration), heads
       `a, a, b`, undo succeeds → `ready is False`, the last label is `factory:needs-human`,
       `events == [("gate", a), "ready", "undo"]`. This is the accepted bounded outcome: the
       PR is left in draft for a human and the new head is not verified in this run.

   Deps: none
   Traps: `FakeRunner` matches by substring and the needle `pr ready` also matches the
   `--undo` call, so use a function runner for these tests, not a second `FakeRunner` route.
   The existing tests return one constant head, so the post-flip read matches and they stay
   green unchanged. `mark_pr_ready` has a fallback that reads `isDraft`; do not change it.
   Other teams edit `pr_endgame.py` in this wave: touch only the lines named here.

## Post-merge

1. Nothing to deploy by hand. The stale check stays dormant until TFactory sends `tested_sha`
   (TFactory#1744). After that ships, open the AIFactory change that makes the field required.

## Tests

```bash
apps/backend/.venv/bin/pytest tests/test_handback_contract.py tests/audit/test_task_action_audit.py -q
GRAPHITI_ENABLED=false APP_DISABLE_AUTH=true apps/backend/.venv/bin/pytest \
  apps/web-server/tests/test_correction_job_backend.py \
  apps/web-server/tests/test_pr_endgame.py \
  apps/web-server/tests/test_w2_approved_branch_handoff.py -q -o asyncio_mode=auto
apps/backend/.venv/bin/ruff check apps/backend/qa/correction.py \
  apps/web-server/server/routes/execution.py apps/web-server/server/services/pr_endgame.py \
  tests/test_handback_contract.py apps/web-server/tests
git diff --stat origin/dev -- apps/web-server/openapi.yaml apps/web-server/openapi-optin.yaml
```

Expected: all tests pass, ruff is clean, and the last command prints nothing.

## Rollback

Revert the implementation commits. No data migration and no stored state: a refused handback
writes nothing.

## Draft review

Codex plan review, round 1 (2026-12-05, `codex exec --sandbox read-only`): NOT READY, four
findings and two refuted claims, all confirmed against the code and fixed in this plan.

- F1 (blocker, confirmed): setting `_POLL_INTERVAL_SECONDS` to 0 divides by zero at
  `pr_endgame.py:2318`. Fixed: the tests stub `asyncio.sleep`.
- F2 (high, confirmed): `_locate_build_commit` can raise `OSError` or `TimeoutExpired`, which
  would abort a handback the spec accepts. Fixed: step 1 treats that as an unresolved head
  when `tested_sha` is given, with a test.
- F3 (high, confirmed): a runner exception in `mark_pr_draft` would skip
  `factory:needs-human`. Fixed: the helper never raises, with a test.
- F4 (medium, confirmed): the ready-race tests did not prove the new head went through the
  gate and missed the unreadable head. Fixed: an ordered `events` list and a `None` case.
- Claim refuted: the ancestry probe ran before the receipt test. Fixed: the receipt test
  comes first, and the replay test fails if the probe runs.
- Claim refuted: `mark_pr_ready` ends at `:941`, not `:939`. Fixed.
- Confirmed as planned: the direction of the ancestry test (a reverse-direction test was
  added), the route retry wiring, no OpenAPI change.
- Unverified by the reviewer: pytest and ruff results (no implementation yet), TFactory
  behaviour, a live GitHub ready/draft round trip.

Codex plan review, round 2 (same command, after the round-1 fixes): NOT READY, three new
findings; all round-1 fixes confirmed. This was the last allowed round, so the fixes below
were not reviewed again; the diff review covers them.

- F1 (high, confirmed, cause: spec): the Job correction backend pushes from a disposable
  clone, so the local branch stays on the tested commit and ancestry misses the stale case.
  Fixed: the spec was reopened and re-approved with the superseded marker written in
  `publish_correction`; step 1 carries it, with a test that needs no repository and an
  assertion in the real-push test.
- F2 (medium, confirmed): the git reads could block the event loop. Fixed: both run in
  `asyncio.to_thread`. No event-loop responsiveness test was added: the change is two
  `to_thread` calls.
- F3 (low, confirmed): a head change on the last poll leaves the PR in draft with
  `factory:needs-human`. Accepted as the bounded outcome, documented in the spec risks and
  covered by a test.

## Deviations

- Step 1: the marker write lives in a helper, `_mark_superseded(spec_dir, pre_fix_sha)`,
  called from `publish_correction` at the planned place, not inline. Inline it took
  `publish_correction` to 53 statements and the pre-commit cq ratchet refused the commit
  (`PLR0915`, limit 50). Behaviour is as planned.
- Step 1: the refusal is two nested `if`s and reads `tested = tested_sha.lower()` instead of
  `pre_fix_sha` (the same value when `tested_sha` is set). As one condition on `pre_fix_sha`
  the cq ratchet refused it: mypy --strict cannot tell `pre_fix_sha` is a `str` there. The
  order of the tests (receipt, marker, git) is unchanged.
- Step 1: the test cases are grouped into four tests (refused, accepted, replay, marker)
  instead of one test per case; every planned case is present.
- Step 3: the five ready-race cases are one parametrized test; every planned case is present.
- Step 3: the `shortcut:` comment is wrapped over three lines. On one line it is 178
  characters and the CI cq ratchet (strict ruff, `E501`, limit 100) counts it as a regression.

- Step 1 (review round 1): the ancestry probe now runs with `child_env()` like the
  neighbouring git calls.
- Step 1 (confirmed diff review finding): `publish_correction` pins the SHA used in
  the push and callback. After a successful push, `_mark_superseded` checks in the
  publishing repository that the receipt SHA is a strict ancestor of that SHA. A
  failed or inconclusive check skips the marker. The real-push test now also covers
  a shared receipt overwritten with the SHA of a divergent commit.
- Known limit: concurrent handbacks for one spec can still overwrite the shared
  receipt. Binding receipts to individual correction runs would need a Job-contract change.
- Red before the fix: `apps/backend/.venv/bin/python -m pytest 'tests/test_handback_contract.py::test_publish_correction_pushes_task_branch[overwritten]' -q`
  → exit 1, 1 failed. The marker existed for the divergent receipt SHA.
- Green after the fix: `apps/backend/.venv/bin/python -m pytest tests/test_handback_contract.py::test_publish_correction_pushes_task_branch -q`
  → exit 0, 2 passed.
- `apps/backend/.venv/bin/python -m pytest tests/test_handback_contract.py tests/audit/test_task_action_audit.py -q`
  → exit 0, 69 passed, 2 Starlette deprecation warnings.
- `GRAPHITI_ENABLED=false APP_DISABLE_AUTH=true apps/backend/.venv/bin/python -m pytest apps/web-server/tests/test_correction_job_backend.py apps/web-server/tests/test_pr_endgame.py apps/web-server/tests/test_w2_approved_branch_handoff.py -q -o asyncio_mode=auto`
  → exit 0, 144 passed, 2 Starlette deprecation warnings.
- `apps/backend/.venv/bin/ruff check apps/backend/qa/correction.py tests/test_handback_contract.py`
  → exit 0, 2 files checked, no findings.
- `apps/backend/.venv/bin/ruff check apps/backend/qa/correction.py apps/web-server/server/routes/execution.py apps/web-server/server/services/pr_endgame.py tests/test_handback_contract.py apps/web-server/tests`
  → exit 0, no findings.
- `apps/backend/.venv/bin/ruff format --check apps/backend/qa/correction.py tests/test_handback_contract.py`
  → exit 0, 2 files already formatted.
- `git diff --stat origin/dev -- apps/web-server/openapi.yaml apps/web-server/openapi-optin.yaml`
  → exit 0, no output.

## Evidence

## Review triage
