---
status: approved
issue: 2618
tiers:
  1: "light - one enum value and one field, with tests"
  2: "standard - the gate step decides by the plan's statuses and reports its own failure"
  3: "standard - the QA loop checks a sign-off with the existing rule, with tests"
  4: "standard - the gate shell installs the project's packages, tried in the runner image"
  5: "standard - one setting on the gate Job, tried in the runner image"
reviewers:
  - codex (diff)   # the implementer's blind spots
files:
  - plan/2026-12-30-2618-final-gates-always-run.md
  - CHANGELOG.md
  - apps/backend/implementation_plan/enums.py
  - apps/backend/implementation_plan/verification.py
  - apps/backend/agents/coder.py
  - apps/backend/core/progress.py
  - apps/backend/core/kube_sandbox.py
  - apps/backend/agents/gate_runner.py
  - apps/backend/agents/tools_pkg/tools/qa.py
  - apps/backend/qa/loop.py
  - tests/test_implementation_plan.py
  - tests/test_model_identity.py
  - tests/test_kube_sandbox.py
  - tests/test_progress*.py
  - tests/test_coder_trailing_gates.py
  - tests/test_gate_project_packages.py
  - tests/test_qa_*.py
  - tests/test_gate*.py
dependencies: []
---

# Plan: the final gates always run, and an approval needs their result

## Why

In all three proof runs the plan had one task with the verification type `e2e`. The
planner prompt and the plan schema allow it, the plan model does not. Loading the plan
failed, the final gates were skipped, and only a debug line said so. The reviewer then
wrote its approval into the plan file, where nothing checks it. So a build was approved
without one executed gate, and the new version-constraint gate (#2614) never ran.

The gates would not have helped yet: they run `pytest` in a Nix shell without the
project's own packages, so a Python app with dependencies fails at import.

## Proposed outcome

- **O1.** A plan with an `e2e` task loads, and saving it keeps the task's steps.
- **O2.** A finished build runs its gates whatever types its plan names. When the step itself fails, the build log shows an error with the reason.
- **O3.** A sign-off counts only with the gates' result. Failed gates turn it into a rejection that the fixer gets. Without any result the build goes to a person.
- **O4.** The gates of a Python or Node project run with the project's own packages.

## Design

- The gate step needs only the statuses of the tasks, so it uses `is_build_complete` and
  no longer loads the whole plan. An unknown type can then not switch the gates off.
- The QA loop asks the rule that `update_qa_status` already uses. A failed gate becomes
  an issue of the rejection. The fixer's commit makes the result outdated, and the
  existing refresh runs the gates again before the next approval.
- "No gates detected" does not count either, nor do gates that were all skipped or left no
  result. `update_qa_status` already refuses these (#1496); the QA loop gives the same answer.
- The layout and undeclared-dependency checks are part of the recorded result, so a failure
  there also reaches the fixer.
- Inside the Nix shell a Python gate first installs the project, with its test extra when it
  has one, in a temporary virtual environment, from a temporary copy, so the build's files
  do not change. A Node gate runs `npm ci`, or `npm install` without a lock file. A failed
  install fails the gate with the package manager's message.
- Nix in the gate Job builds as the container's own root. With build users, Nix first kills
  every process of that user, and the node has the same user 30001: another Nix build there
  ends the gate with "builder failed due to signal 9". More memory does not help.

Rejected: mapping unknown types to another type (it hides a planner mistake and changes
the approved plan); packages from nixpkgs (other versions, and not every package exists);
removing `e2e` from the prompt (old plans still have it).

Risks: builds that passed without gates can now be rejected; that is the point. Each gate
takes longer by one install. #4091 of Factory later replaces the install by the lock file.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 e2e loads and keeps its steps | tests/test_implementation_plan.py | pre-merge |
| O2 the gates run or say why not | tests/test_coder_trailing_gates.py | pre-merge |
| O3 a sign-off needs the result | tests/test_qa_loop.py | pre-merge |
| O4 the project's packages are there | tests/test_gate_project_packages.py, and the Pulseboard app in the runner image | pre-merge |

## Steps

1. `apps/backend/implementation_plan/enums.py` `VerificationType` and `verification.py` `Verification`: `e2e` and `steps` → verify by `pytest tests/test_implementation_plan.py`
   Deps: none
   Traps: none
   Skills: none
2. `apps/backend/agents/coder.py` `_run_trailing_gates_if_build_complete`: `is_build_complete`, and a visible error → verify by `pytest tests/test_coder_trailing_gates.py`
   Deps: none
   Traps: the step must still never end the build
   Skills: none
3. `apps/backend/qa/loop.py`: check an approval with the rule of `agents/tools_pkg/tools/qa.py` → verify by `pytest tests/test_qa_loop.py tests/test_qa_loop_enhancements.py tests/test_qa_approval_needs_gate_evidence.py`
   Deps: 2
   Traps: the marker is bound to the current commit
   Skills: none
4. `apps/backend/agents/gate_runner.py` `_nix_kube_runner`: install the project's packages before the gate; new `tests/test_gate_project_packages.py` → verify by that test and by the Pulseboard app in `factory-runner-nix`
   Deps: none
   Traps: the job runs as a normal user; names from the project are quoted
   Skills: none
5. `apps/backend/core/kube_sandbox.py` `build_job_manifest`: `NIX_CONFIG` without build users → verify by `pytest tests/test_kube_sandbox.py` and two builds at once in `factory-runner-nix`
   Deps: none
   Traps: keep the capabilities; other images ignore the setting
   Skills: none

## Tests

The files above, every test that uses the gates or the QA loop, then the full suite in CI.

## Rollback

Revert the commits. No data changes.

## Deviations

- The sign-off tests are in the new `tests/test_qa_gate_objection.py`, not in `tests/test_qa_loop.py`.

## Evidence

- 1: `pytest tests/test_implementation_plan.py` → passed in the run of all related test files
- 2: `pytest tests/test_coder_trailing_gates.py tests/test_qa_gate_objection.py tests/test_gate_project_packages.py` → 27 passed
- 3: `pytest tests/test_qa_gate_objection.py` → passed, part of the 27
- 4: `pytest tests/test_gate_project_packages.py` → passed, part of the 27
- 4: `pytest -q` of the Pulseboard app in `factory-runner-nix:sha-47900d1`, 2 GB, the gate's command → 95 passed, 63 s
- 5: `pytest tests/test_kube_sandbox.py` and all tests that use it → 173 passed
- 5: two builds at once in the image → signal 9 with build users, both finish without
- O1: `pytest tests/test_implementation_plan.py` → passed
- O2: `pytest tests/test_coder_trailing_gates.py` → passed
- O3: `pytest tests/test_qa_gate_objection.py` → passed
- O4: the Pulseboard run of step 4 → 95 passed

## Review triage

- codex-diff r1: 10 findings
- codex-diff r1 F1 [blocker] old plans with chunks are not counted => fixed (038ce4627)
- codex-diff r1 F2 [blocker] layout and dependency failures are not in the result => fixed (038ce4627)
- codex-diff r1 F3 [blocker] no recorded run in the runner image => fixed (9ce50bc58)
- codex-diff r1 F4 [blocker] the two approval paths differ without gates => fixed (038ce4627)
- codex-diff r1 F5 [blocker] a missing result queues a code fix => fixed (038ce4627)
- codex-diff r1 F6 [blocker] different failures look like one issue => fixed (038ce4627)
- codex-diff r1 F7 [blocker] setup.py and setup.cfg projects get no packages => fixed (038ce4627)
- codex-diff r1 F8 npm errors are hidden => fixed (038ce4627)
- codex-diff r1 F9 the temporary copy stays => fixed (038ce4627)
- codex-diff r1 F10 test_model_identity.py is not in the plan => fixed (038ce4627)
