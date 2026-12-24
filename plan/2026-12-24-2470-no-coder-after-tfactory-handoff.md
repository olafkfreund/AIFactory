---
status: approved
issue: 2470
tiers:
  1: "standard - error handling of one route, with a regression test for each path"
  2: "light - one changelog entry and one paragraph of a guide"
reviewers:
  - agy (plan) # another provider reads the plan against the code
  - agy (diff) # another provider checks the diff against the plan
files:
  - apps/web-server/server/routes/execution.py
  - apps/web-server/tests/test_start_task_tfactory_route.py
  - guides/PFACTORY_TAG_TAXONOMY.md
  - CHANGELOG.md
  - plan/2026-12-24-2470-no-coder-after-tfactory-handoff.md
dependencies: []
---

# Plan: Start never runs the coder once a spec went to TFactory

## Why

`start_task` in `apps/web-server/server/routes/execution.py` sends a
`handoff:tfactory` / `type:testing` spec to TFactory. Both points of the issue
are true on dev (86d2f787), reproduced with tests:

- it writes only `TFACTORY_HANDOFF.md`, never `tfactory_handoff.json`, so the
  pull request attach and the task calls do not know the TFactory project;
- one `try` covers reading the labels, the send and the marker write, and it
  swallows `OSError`. A marker that cannot be written after the send is logged
  as "routing check failed" and the AIFactory coder starts on the same spec.

The root cause is that one `except` covers both the route decision and the
hand-over. The same hole starts the coder when the hand-over fails before the
send with an `OSError`, and when `requirements.json` cannot be read.

The other two senders, "Send to TFactory" (`handoff_to_tfactory`) and
`maybe_auto_handoff_tfactory`, never start the coder and already record the
result. They do not change.

## Proposed outcome

- **O1.** Start on a TFactory spec writes `tfactory_handoff.json`; a failed
  send keeps the project of the last successful one (#2467).
- **O2.** Once a spec is known to route to TFactory, no error starts the coder,
  before or after the send.
- **O3.** Start with an unreadable `requirements.json` is refused with 409.
- **O4.** A coder spec starts as before.

## Design

Decided by the manager on the owner's pre-approval of 2026-12-23.

- The `try` covers only the decision: the imports, reading
  `requirements.json` and `routing_target`. The hand-over moves below it,
  under `if route_to_tfactory:`. An error there can no longer fall through.
- Before the send (contract resolution, payload build) an error now reaches
  the caller. Nothing was sent and nothing starts.
- After the send, `write_handoff_record` (shared, unchanged) and the marker
  write each have their own `except OSError` that logs a warning. One failing
  does not stop the other, and Start answers `routed_to: tfactory`.
- If `send_handoff` itself raises, the error reaches the caller. No coder.
- A send that returns `sent: false` behaves as today (no coder, success with
  `transport`), and is now recorded.
- `requirements.json` that cannot be read or parsed (`OSError`, `ValueError`):
  409. Its labels decide the route. Starting the coder on a guess can run a
  second worker on a spec already at TFactory, and costs a coder run; refusing
  costs a file fix and a retry. It follows #1081: "cannot read" is not a
  licence to go on. A missing file still starts the coder.
  Broken JSON on a spec with no valid plan answered 400 "Invalid
  requirements.json format" further down; it now answers this 409 first. That
  later branch is left as it is: it only matters if the file changes between
  the two reads.
- `ImportError` keeps today's behaviour (warn, go on): without the backend
  package nothing can be sent.

Known and not changed: resuming an answered question
(`services/question_answers.py`, `_admit_delivery`) counts only a queued,
delegated, planning or started task as delivered. A TFactory answer is none of
these, so for a paused spec that routes to TFactory the checker can call Start
again, with backoff, and send the spec again. No coder starts. This is older
than this issue and was found by reading the code, not reproduced. It needs a
follow-up issue (not filed): treat `routed_to: tfactory` with
`transport.sent` true as delivered.

Rejected: a "sent" flag checked in the `except`. It keeps one `try` over two
jobs, and a new exception type would need the flag again.

The queue check of #2442 (PR 2468) sits just above this block and is not
touched. With its change applied first, the new tests and the start tests
pass; only `CHANGELOG.md` needs a hand merge.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 Start records the hand-over | `test_start_records_the_handover`, `test_failed_send_is_recorded_and_keeps_the_last_project` | pre-merge |
| O2 no coder after a TFactory route | the three `never_starts_the_coder` tests | pre-merge |
| O3 unreadable labels give 409 | `test_unreadable_labels_refuse_the_start` | pre-merge |
| O4 coder specs unchanged | `test_a_coder_spec_still_starts_the_coder`, `test_without_the_backend_client_the_coder_starts` | pre-merge |

## Steps

1. `apps/web-server/server/routes/execution.py`, the routing block of
   `start_task` (the `try` under the "PFactory taxonomy routing" comment):
   split it as in Design. Import `write_handoff_record` with `send_handoff`,
   use the module `json`, and keep the comment and the `sys.path` lines as
   they are. Add `apps/web-server/tests/test_start_task_tfactory_route.py`.
   It replaces `get_agent_service` with a mock that has
   `is_queued_anywhere`, so no real queue store is read.
   → verify by the new test.
   Deps: none
   Traps: tests need a temporary HOME; keep clear of the #2442 lines.
   Skills: none
2. Add one line to `CHANGELOG.md` under Unreleased, Fixed. In
   `guides/PFACTORY_TAG_TAXONOMY.md`, "Outbound TFactory transport", add the
   record file, the no-coder rule and the 409.
   → verify by reading the diff.
   Deps: 1
   Traps: none
   Skills: none

## Post-merge

1. Nothing to deploy by hand; it ships with the next release.

## Tests

With a temporary HOME, in `apps/web-server`, with `--asyncio-mode=auto`:

- `pytest tests/test_start_task_tfactory_route.py` → 11 passed (on the code of
  dev: 8 failed, 3 passed);
- `pytest $(grep -lE 'start_task|tfactory|audit_task_route|honest_status|question_answer' tests/test_*.py)`
  → all pass;
- `pytest pfactory/` in `apps/backend` → all pass;
- `ruff check` and `ruff format --check` on the two Python files.

## Rollback

Revert the commit. A `tfactory_handoff.json` written by Start is read by the
old code as any other record.

## Deviations

## Evidence

- 1 red: `pytest --asyncio-mode=auto tests/test_start_task_tfactory_route.py` in apps/web-server with the code of dev → 8 failed, 3 passed
- 1: a0b97eb1
- 1: `pytest` over the files that use start_task or TFactory → 1211 passed, 1 skipped in apps/web-server/tests; 672 passed in tests/
- 2: CHANGELOG.md
- 2: guides/PFACTORY_TAG_TAXONOMY.md
- O1: `pytest tests/test_start_task_tfactory_route.py` → 11 passed
- O2: `pytest tests/test_start_task_tfactory_route.py` → 11 passed
- O3: `pytest tests/test_start_task_tfactory_route.py` → 11 passed
- O4: `pytest tests/test_start_task_tfactory_route.py` → 11 passed

## Review triage

- agy-plan r1: 1 finding
- agy-plan r1 F1 low plan/2026-12-24-2470-no-coder-after-tfactory-handoff.md:94: "the three `never_starts_the_coder` tests" is not mapped to the four O2 error paths in Design (pre-send er => rejected: the test file covers each path by name; the plan names the file
- agy-diff r1: 7 findings
- agy-diff r1 F1 low [test_start_task_tfactory_route.py]: `test_unwritable_file_after_the_send_never_starts_the_coder[tfactory_handoff.json]` passes without the production change (on `dev => rejected: the reviewer calls it non-blocking, and the case does cover the new write
- agy-diff r1 F2 low [test_start_task_tfactory_route.py]: The plan's Design states "A missing file still starts the coder" ([plan]), and [execution.py] preserves that (`if _req_file.exist => fixed (3a2acb83)
- agy-diff r1 F3 Any path left where the coder starts after the hand-over was sent? No. In [execution.py], the entire TFactory hand-over (`load_pfactory_metadata`, `lookup`, `resolve_cont => fixed (3a2acb83)
- agy-diff r1 F4 Does the 409 for unreadable `requirements.json` block a normal task? No for healthy tasks: a missing `requirements.json` skips the block (`if _req_file.exists():`, [execu => fixed (3a2acb83)
- agy-diff r1 F5 Is a failed send still visible? Yes. When `send_handoff` returns `{"sent": False, ...}` ([tfactory_client.py]), `write_handoff_record` persists it to `tfactory_handoff.js => fixed (3a2acb83)
- agy-diff r1 F6 Tests that would pass without the change: `test_without_the_backend_client_the_coder_starts` and `test_a_coder_spec_still_starts_the_coder` (intended O4 regression guards => fixed (3a2acb83)
- agy-diff r1 F7 Anything the plan promised that the diff does not do: None. Every file in the diff matches the plan's `files:` list, and both Step 1 and Step 2 deliverables match the pla => fixed (3a2acb83)
