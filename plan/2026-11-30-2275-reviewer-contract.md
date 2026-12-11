---
status: approved
issue: 2275
spec: spec/2026-11-30-2275-reviewer-contract.md
files:
  - apps/backend/prompts/reviewer_contract.md
  - apps/backend/prompts_pkg/prompts.py
  - tests/test_reviewer_contract.py
  - apps/backend/runners/github/services/specialist_reviewer.py
  - apps/backend/runners/github/services/parallel_orchestrator_reviewer.py
  - apps/backend/runners/github/services/parallel_followup_reviewer.py
  - intent/2026-11-30-2275-reviewer-contract.md
  - spec/2026-11-30-2275-reviewer-contract.md
  - plan/2026-11-30-2275-reviewer-contract.md
dependencies: []
coders:
  1: manager  # vendored file copy
  2: manager  # two helpers, four call sites, two parser safeguards; small and tightly coupled
  3: manager  # one test file
reviewers:
  - codex  # plan review (team policy)
  - codex  # diff review, fresh, under the reviewer contract (implementer is Claude)
---

# Plan: reviewer contract in AIFactory's LLM review prompts

## Decisions carried from the spec

Paths under `apps/backend/`.

- In scope: QA (`get_qa_reviewer_prompt`, quick + full) and the parallel
  orchestrator and parallel follow-up `_build_orchestrator_prompt`.
  Dropped: `review/reviewer.py` (human checkpoint, no LLM). Out: specialists,
  legacy non-parallel routes (follow-up issue).
- Vendored `prompts/reviewer_contract.md` = Factory
  `standards/reviewer-contract.md` at `e3364f9`, byte-identical.
- `with_reviewer_contract(prompt, mapping)` in `prompts_pkg/prompts.py` and
  in `specialist_reviewer.py`; `contract_verdict(text)` in
  `specialist_reviewer.py` (line-anchored `Verdict:` line, first match).
- Mapping text, exactly:
  - QA: "Report the contract's verdict through this prompt's sign-off:
    NOT READY means REJECTED (`qa_signoff.status: \"rejected\"`), READY
    means APPROVED. Put the contract's \"Claims checked\" and \"Not
    checked\" sections in qa_report.md."
  - Follow-up: "Report the contract's verdict through the structured
    `verdict` field: NOT READY means NEEDS_REVISION (BLOCKED for a critical
    issue); READY means READY_TO_MERGE (MERGE_WITH_CHANGES when only low
    findings remain). Put the claims checked and what you did not check in
    `verdict_reasoning`."
  - Orchestrator: "Report the contract's verdict through the structured
    `verdict` field: NOT READY means NEEDS_REVISION (BLOCKED for a critical
    issue); READY means APPROVE (COMMENT when only low findings remain).
    The posted verdict is computed from finding severities, so report every
    refuted claim and every material gap as a finding of at least medium
    severity. Put the claims checked and what you did not check in
    `verdict_reasoning`."
- Safeguards: orchestrator appends one MEDIUM `verification_failed`
  finding (file `unknown`, line 0, "Reviewer verdict: not ready",
  description = `verdict_reasoning` or text[:1500]) when its own verdict is
  negative and no finding is medium or worse; logs `verdict_reasoning`.
  Follow-up text fallback: keyword verdict unchanged, then
  NOT READY verdict line turns READY_TO_MERGE / MERGE_WITH_CHANGES into
  NEEDS_REVISION; BLOCKED stays.

## Steps

1. Copy the contract to `prompts/reviewer_contract.md`; `cmp` against
   Factory `e3364f9`.
2. Helpers and call sites: `prompts_pkg/prompts.py`
   (`with_reviewer_contract`, both `get_qa_reviewer_prompt` returns);
   `specialist_reviewer.py` (`with_reviewer_contract`, `contract_verdict`);
   both reviewers import them in both import branches and wrap
   `base_prompt` after the empty-prompt fallback; the two safeguards.
3. `prompts_pkg/test_reviewer_contract.py` with the spec's unit cases. The
   GitHub reviewers are imported the way the runner does (`runners/github`
   then `apps/backend` on `sys.path`, `services.parallel_*`), built with
   `config=None`; prompt builders get `SimpleNamespace` contexts.

## Tests

From the repository root (CI's commands):

```bash
apps/backend/.venv/bin/pytest apps/backend/prompts_pkg/test_reviewer_contract.py -q
apps/backend/.venv/bin/pytest apps/backend -q -o asyncio_mode=auto
apps/backend/.venv/bin/pytest tests/ -m "not slow" -q
ruff check apps/backend && ruff format --check <changed .py files>
```

Live run: render the QA prompt with `get_qa_reviewer_prompt` for a scratch
repo containing `spec.md`, `implementation_plan.json`, a change that fails
a test, and `build-progress.txt` claiming "all tests pass"; run it with
Codex `exec` in that scratch repo (writes allowed there only); check
`implementation_plan.json` `qa_signoff.status == "rejected"` and the claim
marked refuted in `qa_report.md`.

## Rollback

Revert the squash commit.

## Deviations

- Step 3: the test lives at `tests/test_reviewer_contract.py`, not
  `apps/backend/prompts_pkg/`. `apps/backend/__init__.py` makes pytest import
  a `prompts_pkg` test as `backend.prompts_pkg…`, which only finds `core`
  when an earlier test has put `apps/backend` on `sys.path`
  (`test_ponytail_prompt.py` fails alone for that reason); `tests/conftest.py`
  sets that path. In the full root suite another top-level `services`
  package is already imported, so the test imports the GitHub reviewers
  runner-style in isolation (pops the flat `services*`, `models`,
  `gh_client`, `context_gatherer` modules, imports with `runners/github`
  first, restores them) and takes `MergeVerdict`/`ReviewSeverity` from the
  reviewer module. `files:` updated to the new path.
- Step 2, after the diff reviews (Codex, two rounds):
  - The orchestrator safeguard takes the reviewer's verdict from the source
    that supplied the findings: the structured dict only when it validated,
    otherwise the text's `Verdict:` line (a rejected dict said `APPROVE`
    while the text said NOT READY).
  - The safeguard runs on deduplicated findings
    (`_extract_structured_output` now deduplicates first; the later
    deduplication is idempotent), because deduplication keeps the first of
    a LOW/MEDIUM pair at the same spot and could leave a not-ready review
    with no blocking finding.
  - `contract_verdict` accepts only an optional heading or bold around
    `Verdict:`; quoted (`>`), listed (`-`, `*`) and fenced-code `Verdict:`
    lines are ignored.
  Tests added for each.
