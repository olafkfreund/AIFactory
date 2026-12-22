---
status: approved
approved_digest: 4bdbe037286cc3fd
intent_digest: 7e9d76b939e3f90f
issue: 2351
intent: intent/2026-12-22-2351-transcript-private-key.md
---

# Spec: task logs redact every shape of private key

The design is shared with the fleet re-vendor and lives in one place: `olafkfreund/Factory`, `spec/2026-12-22-4023-revendor-redact-gh-repo.md` (branch `docs/revendor-4023-4029` until merged, then `main`). Its D5 and D6 are this task; D1 to D4 bring the helper they rely on.

## Design, in short

- Re-vendor both `factory_common` copies from hub commit `a1a7707a3ea397d5602a682bb7bbe7822e5ff583`.
- Remove the local private-key patterns in `apps/backend/task_logger/`; the hub's `private-key-block` rule is the only one. `tool_input.py` runs it before `redact()`. `transcript.py` matches it, the token pattern and the secret environment values against the original string and masks the union, so none of them can damage what another has to match.

## Alternatives rejected

A wider local pattern, or keeping the old one beside the hub rule: a second copy of the rule, which is how the gap arose.

## Risks

As in the shared spec. Its D7 lists the malformed shapes that are redacted today and will no longer be.

## Open questions

None. The owner chose option A (see the intent); the rest is olafkfreund/Factory#4039.

## Verification

- O1, O2: new tests for a key with no footer and for PGP armor, in transcripts and tool descriptions, fail before and pass after.
- O3: no private-key pattern remains in `apps/backend/task_logger/`.
- O4: the existing tests, a per-label test, the two rule-order tests and the environment-value test pass; the exceptions are the shared spec's D7.
