---
status: approved
issue: 2517
tiers:
  1: "standard — seven test files, about 80 changed lines, checked by running each bad order"
reviewers:
  - agy   # plan review: a provider other than the author
  - agy   # diff review: a provider other than the implementer
files:
  - plan/2026-12-25-2517-order-chance-tests.md
  - tests/test_ask_human_tool.py
  - tests/test_child_process_env.py
  - tests/secrets/conftest.py
  - tests/secrets/helpers.py
  - tests/secrets/test_p2_encrypted_string.py
  - tests/postgres/test_p1_driver.py
  - apps/web-server/tests/test_error_ref.py
dependencies: []
---

# Plan: tests that depend on order or chance (#2517)

Decided by the manager on the owner's pre-approval of 2026-12-23.

## Why

All four cases still fail on `dev` (e94ed5de). The product is right in each.

| Test | Bad order or value | Cause |
|---|---|---|
| `test_standalone_omits_ask_human` | `test_qa_loop.py` collected first | The test patches the `claude_agent_sdk` object bound at import, a `test_qa_loop` stub. conftest removes the stub before the test, so `_run` imports another module and the patch misses. |
| three more in the same file (`test_serial_registration[local-True]`, `[packed-True]`, `test_parallel_worker_inherits_registration[True]`) | same | `core.client` was first imported under the stub and keeps the mock `ClaudeAgentOptions`. |
| `test_blank_agent_token_warns_once...` | run before anything that warned for the same fake tokens, for example `-k warns_once` | The real scope check calls api.github.com with the fixture's fake tokens and logs "unreadable scopes" once per token and process. The test counts every warning: 5, not 1. |
| both tests in `tests/audit/test_security_event_coverage.py` | an audit test that imports `audit_service`, then `tests/secrets`, then this file | `reimport_crypto` evicts `server.database` and `server.database.engine` and never puts them back. `audit_service` keeps the old engine module; the test patches the new one. |
| the same two | the same, with `tests/postgres/test_p1_driver.py` in place of `tests/secrets` | `_reimport_engine` evicts the same two modules. Its SQLite test runs without Postgres. The default order runs audit before postgres, so CI does not hit it. |
| `apps/web-server/tests/test_error_ref.py` | the random reference contains `5432` | The leak check searches the whole message, the random id included. |

## Proposed outcome

- **O1.** `test_ask_human_tool.py` passes after a module that stubs the SDK.
- **O2.** The blank-token test passes when run first, without calling GitHub.
- **O3.** The security event tests pass after `tests/secrets`.
- **O4.** `test_error_ref.py` accepts a reference containing `5432` and still fails on a leak.

## Design

Test code only. Each cause is fixed where it lives. No assertion is removed or
loosened.

- `ClaudeAgentOptions` is set to the class of the SDK module in `sys.modules` at
  test time. In the test run that is conftest's stand-in (`MagicMock`): each call
  records its own keyword arguments, unlike `test_qa_loop`'s one shared
  instance.
- The blank-token test stubs `admin_scopes`. Scope behaviour has its own tests
  in `tests/test_agent_token_guard.py`.
- `tests/secrets` and `test_p1_driver.py` restore the modules they evict, so any
  later user of those modules is covered, not only the two tests that failed. One autouse fixture in
  `tests/secrets/helpers.py` serves both. It imports the evicted modules before
  it saves them, so a module first imported inside a test does not stay with that
  test's settings. Removing such a module instead would leave the cached
  `server.database.models` on the old `EncryptedString`.
- The same fixture restores `os.environ`. `reimport_crypto` writes `KMS_*`
  there and nothing removed it. No failure was seen from this; it is the same
  leak in the same function.
- The leak check removes 12-hex reference ids before it searches. No `LEAKS`
  entry is 12 hex characters, so a real leak is still found.
- No changelog or guide change: no behaviour changes.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 ask_human after a stub | `pytest tests/test_qa_loop.py tests/test_ask_human_tool.py` | pre-merge |
| O2 blank token first | `pytest tests/test_child_process_env.py -k warns_once` | pre-merge |
| O3 coverage after secrets | `pytest tests/audit/test_p5_audit.py tests/secrets tests/audit/test_security_event_coverage.py` | pre-merge |
| O3 coverage after the driver test | `pytest tests/audit/test_p5_audit.py tests/postgres/test_p1_driver.py tests/audit/test_security_event_coverage.py` | pre-merge |
| O3 modules and env restored | `test_reimport_is_undone`, `test_first_import_is_undone` | pre-merge |
| O4 reference with the port | `test_a_reference_id_that_spells_the_port_is_not_a_leak` | pre-merge |

## Steps

1. Fix the test files. Check: the commands under Tests.
   - `tests/test_ask_human_tool.py`:
     - In `test_standalone_omits_ask_human` use
       `monkeypatch.setattr("claude_agent_sdk.create_sdk_mcp_server", capture)`
       and drop the now unused `import claude_agent_sdk`.
     - In the `sdk_client` fixture add
       `monkeypatch.setattr(client, "ClaudeAgentOptions", importlib.import_module("claude_agent_sdk").ClaudeAgentOptions)`.
     - One `#2517` comment at each.
   - `tests/test_child_process_env.py`, fixture `github_tokens` (about line
     589): import `server.utils.subprocess_env` and
     `monkeypatch.setattr(subprocess_env, "admin_scopes", lambda _token: frozenset())`,
     with a comment.
   - `tests/secrets/helpers.py`: add a context manager
     `restored_modules_and_env`. It imports and saves every `_MODULES_TO_EVICT`
     module and wraps the block in `mock.patch.dict(os.environ)`.
     After the block it puts each module back, parents first, into
     `sys.modules` and as the attribute on its parent package. `from server
     import database` and `import server.database.engine as x` read that
     attribute. Add the autouse fixture `restore_reimported_modules` over it.
   - `tests/secrets/conftest.py` and `tests/postgres/test_p1_driver.py`: import
     that fixture (`# noqa: F401`), which makes it autouse in both.
   - `tests/secrets/test_p2_encrypted_string.py`: add `test_reimport_is_undone`.
     It reimports inside the context manager and asserts that
     `server.database` and `os.environ` are as before. Add
     `test_first_import_is_undone`: with the database modules not yet imported,
     the block imports the engine on a temporary URL; the next import does not
     have that URL.
   - `apps/web-server/tests/test_error_ref.py`:
     - `_assert_no_leak` searches `REF.sub("", text)`; the failure message
       still shows `text`.
     - Add `test_a_reference_id_that_spells_the_port_is_not_a_leak`:
       `_assert_no_leak("Failed (ref a5432bcdef01)")` passes, and
       `_assert_no_leak(f"port {INTERNAL_PORT} (ref a5432bcdef01)")` raises
       `AssertionError`.

## Tests

With a temporary HOME. From the repo root, each with
`-c tests/pytest.ini --rootdir=tests`:

- `pytest tests/test_qa_loop.py tests/test_ask_human_tool.py`
  (old: 4 failed; also run the reverse order).
- `pytest tests/test_child_process_env.py -k warns_once` (old: 1 failed).
- `pytest tests/test_child_process_env.py tests/test_agent_token_guard.py`,
  and the reverse order.
- `pytest tests/audit/test_p5_audit.py tests/secrets tests/audit/test_security_event_coverage.py`
  (old: 2 failed).
- `pytest tests/audit/test_p5_audit.py tests/postgres/test_p1_driver.py tests/audit/test_security_event_coverage.py`
  (old: 2 failed, 2 Postgres tests skip).
- `pytest tests/secrets tests/audit`.

From `apps/web-server`: `pytest tests/test_error_ref.py --asyncio-mode=auto`.
For the chance case, set `ref = "a5432bcdef01"` in
`server/error_ref.py` for one run and revert it: old 4 failed; new only
`test_two_failures_get_different_ids` fails, as it must with a fixed id.

## Rollback

Revert the merge commit. Test code only.

## Deviations

## Evidence

## Known, not changed

- Only the five modules in `_MODULES_TO_EVICT` are restored. A submodule first
  imported inside such a block (for example `server.crypto.rotation`) stays in
  `sys.modules`, may hold the block's objects, and is not an attribute of the
  restored parent. The old helpers did the same, and no failing order is known.

- `tests/test_worktree_commit_logging.py` was reported to fail (7 cases) in a
  large run inside a git worktree. It did not fail in a full serial run inside a
  worktree, nor after the test files that edit `sys.modules`. No cause is known,
  so it is not changed.
- `tests/test_worktree_cleanup.py::test_failed_removal_is_returned_and_logged`
  fails when an earlier test leaves a GitHub token in the process environment
  (the file alone passes). It is outside the four cases; follow-up reported to
  the manager.
- `tests/oidc/helpers.py:reimport_oidc` also evicts modules and writes the
  environment without restoring. It runs only with a real IdP and no failing
  order was shown, so it stays.

## Review triage

- agy-plan r1: 2 findings
- agy-plan r1 F1 modules first imported inside the block are never put back => fixed (tests/secrets/helpers.py imports every evicted module before saving it, so it is always restored; test_first_import_is_undone in tests/secrets/test_p2_encrypted_string.py fails without that import; plan Design and Steps). The review suggested popping such modules instead. Not done: the cached server.database.models imports EncryptedString from server.crypto and would be left on the old copy.
- agy-plan r1 F2 ClaudeAgentOptions is conftest's stand-in, not the real class => fixed (plan/2026-12-25-2517-order-chance-tests.md, Design). The code was right and is unchanged.
