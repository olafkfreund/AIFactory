---
status: draft
issue: 2351
intent: intent/2026-12-22-2351-transcript-private-key.md
---

# Spec: task logs redact every shape of private key

The design is shared with the fleet re-vendor and lives in one place: `olafkfreund/Factory`, `spec/2026-12-22-4023-revendor-redact-gh-repo.md` (branch `docs/revendor-4023-4029` until merged, then `main`). Its D5 and D6 are this task; D1 to D4 bring the helper they rely on.

## Design, in short

- Re-vendor both `factory_common` copies from hub commit `a1a7707a3ea397d5602a682bb7bbe7822e5ff583`.
- Remove the local private-key patterns in `apps/backend/task_logger/`. `transcript.py` and `tool_input.py` run the hub's `private-key-block` rule before anything else masks text, so a key header cannot be damaged first. The hub rule is the only one.

## Alternatives rejected

A wider local pattern, or keeping the old one beside the hub rule: a second copy of the rule, which is how the gap arose.

## Risks

As in the shared spec. Its D7 lists the malformed shapes that are redacted today and will no longer be.

## Open questions

None. The owner chose option A (see the intent); the rest is olafkfreund/Factory#4039.

## Verification

- O1, O2: new tests for a key with no footer and for PGP armor, in transcripts and tool descriptions, fail before and pass after.
- O3: no private-key pattern remains in `apps/backend/task_logger/`.
- O4: the existing tests, a per-label test and the two rule-order tests pass; the exceptions are the shared spec's D7.
