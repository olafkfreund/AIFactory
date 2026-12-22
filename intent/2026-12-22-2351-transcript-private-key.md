---
status: approved
approved_digest: 7e9d76b939e3f90f
issue: 2351
author: Olaf Krasicki-Freund
---

# Intent: task logs redact every shape of private key

## Problem

`apps/backend/task_logger/transcript.py` keeps its own private-key pattern. It
is narrower than the hub's, so some incomplete or less common key formats in a
transcript value are not fully redacted. `task_logger/tool_input.py` (the short
tool description in the task log) carries a copy of the same pattern and has the
same gap.

The hub fixed this in `factory_common.secrets` (olafkfreund/Factory#4037).
AIFactory's vendored copies are pinned at `46b35a7f`, before that fix, so
calling the helper alone does not close the gap today.

## Proposed outcome

- **O1.** A private key with no footer is redacted in transcripts and in tool
  descriptions, when its header is one the hub rule covers (plain, RSA, EC,
  OPENSSH, DSA, PGP, PGP armor). An encrypted-key header is not covered.
- **O2.** PGP armored private keys are redacted in the same two places, unless
  a comment line in the armor itself contains a private-key END line.
- **O3.** AIFactory's task logger keeps no private-key pattern of its own; the
  vendored hub helper is the only one.
- **O4.** Everything redacted today is still redacted, except malformed text
  that the hub rule does not cover: a mismatched END line, or a key header
  written with no space against another secret. No key tool writes these; the
  shared spec (olafkfreund/Factory, D7) lists them.

## Affected users and systems

Anyone who reads task logs or run transcripts. Because the helper is shared,
every other caller of `factory_common.secrets` in the backend and web server
gets the wider redaction too.

## Constraints

- Vendored files are copied from the hub, never edited here. Both copies and
  both `.hub-sha` pins move together, to a commit on the hub's `main` that
  contains #4037 (`a1a7707a`). At the time of writing, `secrets.py` is the only
  file in `factory_common` that differs between the old pin and hub `main`.
- No new dependency and no second pattern.
- `server/services/investigation_scrub.py` (batch-carrying scrubber) and the
  detection rule in `agents/security_reviewer.py` are out of scope.

## Open questions

None. Settled by the owner on 2026-12-22 (comments on #2351):

- `tool_input.py`, which the issue does not name, is included.
- The hub rule redacts from a key header with no footer to the end of the
  value: accepted.
- O1 and O4 are narrowed to what the hub rule covers (option A). The remaining
  key shapes are fixed in the hub first (olafkfreund/Factory#4039).
