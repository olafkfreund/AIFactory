---
status: approved
issue: 2275
intent: intent/2026-11-30-2275-reviewer-contract.md
---

# Spec: reviewer contract in AIFactory's LLM review prompts

## Scope check (which listed files are live LLM review prompts)

Paths under `apps/backend/`.

| Issue lists | Live LLM review prompt? | Evidence |
|---|---|---|
| `review/reviewer.py` | **No, dropped** | The human approval checkpoint: an interactive menu (`run_review_checkpoint`, `prompt_feedback`), no LLM prompt. |
| `prompts/qa_reviewer.md`, `prompts/qa_reviewer_quick.md` | Yes | Built by `prompts_pkg/prompts.py` `get_qa_reviewer_prompt` (quick mode when `QUICK_MODE=true`), called by `qa/reviewer.py` `run_qa_agent_session`, from `qa_loop` and `cli/build_commands.py`. |
| `runners/github/services/parallel_orchestrator_reviewer.py` | Yes | `_build_orchestrator_prompt` (loads `prompts/github/pr_parallel_orchestrator.md`); called from `services/pr_review_engine.py` when `use_parallel_orchestrator` (default `True`, `runners/github/models.py`). |
| `runners/github/services/parallel_followup_reviewer.py` | Yes | `_build_orchestrator_prompt` (loads `pr_followup_orchestrator.md`); called from `runners/github/orchestrator.py` under the same flag. |

Specialist sub-agent prompts (`build_specialist_agents`) are out of scope:
they return findings to the orchestrator, which owns the verdict.

## Design

1. **One vendored copy:** `apps/backend/prompts/reviewer_contract.md`,
   byte-identical to Factory `standards/reviewer-contract.md` at `e3364f9`.
2. **Prepend in code, at the two builders:**
   - `prompts_pkg/prompts.py`: `with_reviewer_contract(prompt, mapping)`
     returns contract + `## How this review reports the contract` +
     `mapping` + `---` + prompt. Applied to both returns of
     `get_qa_reviewer_prompt` (quick and full; the manual
     `cli/qa_commands.py` path uses the same builder).
   - `runners/github/services/specialist_reviewer.py` (already imported by
     both GitHub reviewers in both their import branches): the same helper
     reading the same file via `_PROMPTS_GITHUB_DIR.parent`, plus
     `contract_verdict(text) -> "NOT READY" | "READY" | None`, which reads
     only a line-anchored `Verdict: …` line (optional markdown bold), first
     match wins. Applied to `base_prompt` in both
     `_build_orchestrator_prompt`s; both import lists gain the names.
   Two short readers of one file, because the GitHub runner imports with
   `runners/github` first on `sys.path`, outside `prompts_pkg`.
3. **Per-reviewer mapping onto existing output (no schema change):**
   - QA: NOT READY → `qa_signoff.status: "rejected"` (sign-off REJECTED),
     READY → `"approved"`; "Claims checked" and "Not checked" go in
     `qa_report.md`.
   - Follow-up (structured `ParallelFollowupResponse.verdict`): NOT READY →
     `NEEDS_REVISION` (`BLOCKED` for a critical issue); READY →
     `READY_TO_MERGE` (`MERGE_WITH_CHANGES` with only low findings); claims
     checked in `verdict_reasoning`, which the follow-up result already
     carries.
   - Orchestrator (structured `ParallelOrchestratorResponse.verdict`, wire
     values `APPROVE | COMMENT | NEEDS_REVISION | BLOCKED`): NOT READY →
     `NEEDS_REVISION` (`BLOCKED` for critical); READY → `APPROVE`
     (`COMMENT` with only low findings). Report every refuted claim and
     material gap as a finding of at least medium severity; claims checked
     in `verdict_reasoning`.
4. **Parser safeguards (map NOT READY onto existing negative states):**
   - Orchestrator `_extract_structured_output`: the posted verdict is
     recomputed from finding severities, so a negative reviewer verdict
     with no medium-or-worse finding would become `READY_TO_MERGE`. When
     the reviewer's own verdict is negative (structured `verdict` in
     `NEEDS_REVISION`/`BLOCKED`, or, on the text path, `contract_verdict`
     = NOT READY) and no finding is medium or worse, append one MEDIUM
     `verification_failed` finding, file `unknown`, line 0, titled
     "Reviewer verdict: not ready", whose description is the reviewer's
     `verdict_reasoning` (or the first 1500 characters of the text). This
     also carries the claims record into the posted review. The structured
     log line adds `verdict_reasoning`.
   - Follow-up `_parse_text_output`: compute the existing keyword verdict
     unchanged; then, only if `contract_verdict` = NOT READY and that
     verdict is `READY_TO_MERGE` or `MERGE_WITH_CHANGES`, use
     `NEEDS_REVISION`. `BLOCKED` stays `BLOCKED`; a quoted "not ready" in
     a claims list is not a verdict line and changes nothing.

## Alternatives rejected

- Pasting the contract into each `.md` prompt (four copies): drift.
- New structured-output fields (`claims_checked`): a parser/schema change
  the issue says not to make in this PR. Follow-up if the reasoning field
  proves too coarse.
- Contract in `load_github_prompt` for every GitHub prompt: would reach
  specialists and triage prompts that do not own a verdict.

## Risks

- Orchestrator: when the reviewer is ready, its claims record reaches only
  the log (`verdict_reasoning`); when not ready without a medium finding,
  the safeguard finding posts it.
- Legacy non-parallel routes stay without the contract until the follow-up.
- Longer prompts (~400 words each).
- The vendored copy can drift from Factory; the source commit is named in
  the helper's docstring.

## Verification

- Unit tests: the built QA prompt (quick and full) and both GitHub
  orchestrator prompts start with the vendored contract;
  `contract_verdict` cases (bold, plain, quoted "not ready" in a claims
  line, none); follow-up `_parse_text_output` keeps `BLOCKED`, turns
  `Verdict: NOT READY` + "ready to merge" text into `NEEDS_REVISION`, and
  leaves `Verdict: READY` with a quoted "not ready" claim positive;
  orchestrator `_extract_structured_output` + `_generate_verdict` give
  `NEEDS_REVISION` for structured `NEEDS_REVISION` with no findings and
  for plain-text `Verdict: NOT READY`, and stay `READY_TO_MERGE` for
  structured `APPROVE` with no findings.
- CI suites `apps/backend` and `tests/ -m "not slow"` pass; ruff clean.
- Live run: the built QA prompt, run by Codex in a scratch repo with a
  spec, an implementation plan, a failing test and a coder note claiming
  "tests pass", writes `qa_signoff.status: "rejected"` with that claim
  refuted in `qa_report.md`.
