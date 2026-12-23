---
status: approved
issue: 2374
spec: spec/2026-12-22-2374-resolve-uncommitted-keeps-changes.md
tiers:
  1: "heavy — data-loss fix on the project checkout"
  2: "heavy — decides which user files may be overwritten"
  3: "heavy — race with concurrent edits and the only recovery copy"
  4: "standard — response shape, with a regression check"
  5: "light — docstring and the generated API file"
reviewers:
  - codex  # plan review: second provider on a data-loss design
  - codex  # diff review; use another provider if Codex implements
files:
  - intent/2026-12-22-2374-resolve-uncommitted-keeps-changes.md
  - spec/2026-12-22-2374-resolve-uncommitted-keeps-changes.md
  - plan/2026-12-22-2374-resolve-uncommitted-keeps-changes.md
  - apps/web-server/server/routes/worktree_merge.py
  - apps/web-server/tests/test_resolve_uncommitted_keeps_changes.py
  - apps/web-server/tests/test_merge_paused_guard.py
  - apps/web-server/openapi.yaml
dependencies: []
---

# Plan: resolve-uncommitted keeps the work it did not merge (#2374)

## Decisions

Route: `resolve_uncommitted_conflicts` in
`apps/web-server/server/routes/worktree_merge.py` (line 1081 at 41054b2a).
Base: PR #2375; after it merges, rebase on `dev`.

- Never stash, drop, or write the index. The working file is the local side.
- Resolve `HEAD` and the task ref to commit ids once (`_commit_id`); the diff,
  `ls-tree` and content reads use them.
- Change list: `git --no-optional-locks status --porcelain=v1 -z
  --untracked-files=all --find-renames`; task list: `git diff --no-ext-diff
  --no-textconv --name-only -z --no-renames <base>...<task>`; both `check=True`, keeping the `pins`; failure is
  `success: false`. A rename entry counts under both names.
- A task path overlaps when any of these holds: it is in the change list;
  something is on disk there that `HEAD` does not track (status omits ignored
  files); it is a directory on disk with anything untracked under it (`git
  ls-files --others -z -- <path>`, ignored included) or a status entry under it;
  or a parent on disk is not a directory and is changed or untracked.
- Refuse per file, untouched: unmerged, renamed/copied, missing locally,
  ignored or obstructing, not a regular file, symlinked parent directory; task
  side not a `100644`/`100755` blob by `ls-tree`; base side the same unless
  absent; a failed git read (never treated as absent); not UTF-8 (local, task
  or base); AI failure; AI result empty while local and task are not; bytes or
  mode changed since they were read.
- Kept place: `.aifactory/replaced/<task_id>/<uuid4 hex>/<path>` under the
  project, one uuid per request. If the directory cannot be made, write
  nothing. Nothing under it is ever deleted by the route.
- Publish (no `await` inside): write a temporary file beside the target with
  the original mode; log target and kept path; `os.rename(path, kept)`; if
  `kept` is not a regular file with the bytes and mode read before the AI call,
  put it back and report "changed while merging"; else `os.link(tmp, path)`
  (fails if the path reappeared). Put back: only when `path` does not exist,
  `os.link(kept, path, follow_symlinks=False)`, else `os.rename` where links are
  unsupported; otherwise leave it kept and name it. Always remove `tmp`. Never
  `os.replace` or `write_text` onto the live path.
- Pause: `require_unpaused` on entry, after the branch lookup,
  after each AI call in a `finally`, and after the loop. Entry and
  branch-lookup refusals keep the bare `task is paused: <reason>` (existing
  tests). After the AI step, with nothing moved, it ends `; your uncommitted
  changes are untouched`; after a publish, `; merged: <files>; originals in
  <kept place>`.
- Any refused or failed file: `success: false`, `error` names each file and
  reason, the merged files and the kept place. `data`: `resolved`, `failed`,
  `keptIn`, `message`. All merged: `success: true` with the same `data`.
- No frontend change (it shows `error` on 409). No MCP or CLI caller.
- Out of scope: the list in the spec's "Other places", #2372, #2373, and the
  merge step refusing the still-uncommitted merged files.

## Done when

| Outcome | Proven by | When |
|---|---|---|
| O1 files not merged, index and stash list are unchanged | steps 1 and 3 whole-checkout tests | pre-merge |
| O2 unsafe files are left and named | step 2 tests | pre-merge |
| O3 no success claim for anything not merged | steps 2 and 4 tests | pre-merge |
| O4 replaced files are kept and named | step 3 tests | pre-merge |
| O5 pause guards still refuse | `test_merge_paused_guard.py` | pre-merge |

## Steps

In every step write the tests first, run them, record the failure, then change
code. New tests go in `tests/test_resolve_uncommitted_keeps_changes.py` under
`apps/web-server`, with the temporary-repository helpers of
`test_merge_paused_guard.py` and a stub for `get_conflict_service`. It has one
`snapshot(repo)`: every file outside `.git` and `.aifactory` (ignored ones
too) with bytes, mode and link target, the bytes of `.git/index`, and the stash
commit ids. Every test asserts that only the paths it expects to be merged
differ, and checks their bytes and mode separately. Where the test itself acts
as another user (edit or stash during the call), assert that change explicitly.

1. Never stash (`worktree_merge.py` 1248-1438). Tests: a checkout with an
   unrelated edit, untracked file, staged addition, rename, deletion, chmod,
   symlink, ignored file and an older stash, plus a staged-and-unstaged overlap
   and an untracked overlap (the AI must receive its content); run for success,
   AI failure, a raised error, `asyncio.CancelledError`, and another stash
   pushed during the AI call; and a forked child killed with SIGKILL after the
   first of two files is published, checked from the parent (both paths and the
   stash list). Then remove the stash code and read the working
   file. In `test_merge_paused_guard.py`: keep both the returns and raises cases;
   add a two-file test that pauses right after the first publish (second file
   untouched, 409 names only the first); rewrite
   `..._late_pause_and_keeps_the_stash`,
   `..._keeps_the_stash_when_paused_after_the_write` (hook the
   function the step uses to write) and
   `..._keeps_the_stash_on_an_unexpected_error` to assert the untouched or
   merged file and an empty stash list; delete
   `..._does_not_retry_the_stash_on_a_paused_task`, whose code is gone.
   → verify by both test files
   Deps: none
   Traps: child git calls pass `env=child_env()`
   Skills: none
2. Per-file refusals and `-z` listing (same file, 1194-1246 and the loop).
   Tests: deleted locally; deleted on the task branch; non-UTF-8 local; symlink
   at the path (link and target unchanged); symlinked parent; `git mv` of the
   overlap; unmerged entry; path with a space and a non-ASCII name (must be
   merged); empty AI result; failing `git diff` answers 409; an ignored local
   file the task adds; a local file `dir` where the task adds `dir/file`; the
   task turning a file into a symlink; a failing base read; `status.renames`
   set to false; an index needing a refresh stays byte identical; a tracked
   `dir/` with an ignored file in it where the task makes `dir` a file, and a
   modified tracked file where the task needs a directory.
   → verify by the new test file
   Deps: 1
   Traps: `--no-renames` on the task diff, so both sides of a rename match
   Skills: none
3. Kept place and publish. Tests: the logged place equals `keptIn`; the kept
   file has the old bytes (CRLF kept) and mode; a write through a handle opened
   before the move lands in the kept file; an edit during the AI call is kept
   and reported; a save by another writer just before the `os.rename` (hook it)
   ends at the path; a file created just before the `os.link` is kept; a chmod
   during the call is refused; an `os.link` that always fails leaves the
   original at the path; an unwritable kept directory writes nothing; a child
   killed between the move and the link leaves the original in the kept place;
   an executable stays executable.
   → verify by the new test file
   Deps: 2
   Traps: check `.aifactory/replaced` is not a symlink before using it
   Skills: none
4. Response. Tests: one merged and one failed answers 409 with both names and
   the kept place in `error`; all failed answers 409; all merged answers 200 with
   `keptIn`; a late pause carries the suffixes above. Replace "kept in git
   stash".
   → verify by both test files
   Deps: 3
   Traps: `honest_status` turns `success: false` into 409
   Skills: none
5. Rewrite the docstrings of the route and of the sentence in
   `resolve_git_merge_conflicts` that says this route uses a stash; regenerate
   `apps/web-server/openapi.yaml` with `python scripts/generate-openapi-spec.py`
   in the environment `techdocs.yml` uses.
   → verify by `git diff --stat` showing only those descriptions
   Deps: 4
   Traps: do not commit other drift the generator produces
   Skills: none

## Tests

From the repo root with a temporary `HOME`:

```
GRAPHITI_ENABLED=false APP_DISABLE_AUTH=true apps/backend/.venv/bin/pytest \
  apps/web-server/tests/test_resolve_uncommitted_keeps_changes.py \
  apps/web-server/tests/test_merge_paused_guard.py \
  apps/web-server/tests/test_worktree_branch_as_truth.py -q -o asyncio_mode=auto
GRAPHITI_ENABLED=false APP_DISABLE_AUTH=true apps/backend/.venv/bin/pytest \
  apps/web-server/tests -q -o asyncio_mode=auto
pre-commit run --files <changed files>
python scripts/cq_ratchet.py   # as cq-ratchet.yml runs it
```

All pass. The two existing files passed (94 tests) at 41054b2a.

## Post-merge

1. Open follow-up issues for the spec's "Other places" rows.

## Rollback

Revert the commits. Kept files stay under `.aifactory/` and are harmless.

## Deviations

Each takes the choice that keeps the user's file, or refuses.

- Publish: a moved file is restored by a hard link only. The `os.rename`
  fallback in Decisions can replace a save made between the check and the
  rename, so anything that cannot be linked back (a directory swapped in just
  before the move included) stays in the kept place and is named.
- Publish: hard link support is probed with the temporary file before the
  original is moved. Without it nothing is moved.
- Kept place (manager addition): `.aifactory/replaced/.gitignore` containing
  `*`, so kept originals cannot be committed where `.aifactory/` is not
  ignored. It is created exclusively and only read afterwards; a request is
  refused unless it is a regular file containing exactly that.
- Kept place: a symlinked `.aifactory` or task directory is refused too.
- A project path that is not the root of its git checkout is refused: status
  and diff name paths from the root.
- An empty AI result is refused when the local or the task side is not empty.
- Before the move the parents are checked again, and a kept path that is
  already taken (a case-insensitive disk) is refused.
- A file name that is not UTF-8 is answered and logged with backslash escapes.
- The pause message also names the kept place when a moved file was left there.
- `origin/dev` was merged, not rebased onto (no force push). Its squash of
  PR #2375 is the same tree as the commit this branch started from.
- Test runs: a virtualenv inside the worktree, and `-n 6` for the whole
  web-server suite. One `pre-commit run` with a stale file list also ran the
  repository's root test hook without the temporary `HOME`; it stopped at
  `test_worktree_cleanup.py::test_failed_removal_is_returned_and_logged`,
  which passes on its own (34 of 34 in that file).
- The kept directory of each request is readable by its owner only (`0700`), so a file that was private because of its parent directory stays private.
- The spec's recovery command is `cp -np <kept>/<path> <path>.recovered`: without `-n` a second try replaces an earlier recovered copy.

## Evidence

- 1 red: `pytest tests/test_resolve_uncommitted_keeps_changes.py` → 6 failed before the change
- 1: 56204f2f
- 2 red: `pytest tests/test_resolve_uncommitted_keeps_changes.py` → 21 failed, 8 passed before the change
- 2: c2b1f562
- 3 red: `pytest` on the new file and `test_merge_paused_guard.py` → 20 failed, 110 passed before the change
- 3: 5d0dda82
- 3: 73433ae2
- 4 red: `pytest` on the same two files → 15 failed, 119 passed before the change
- 4: 2537121b
- 5: 9322fb99
- O1: apps/web-server/tests/test_resolve_uncommitted_keeps_changes.py
- O2: apps/web-server/tests/test_resolve_uncommitted_keeps_changes.py
- O3: apps/web-server/tests/test_resolve_uncommitted_keeps_changes.py
- O4: apps/web-server/tests/test_resolve_uncommitted_keeps_changes.py
- O5: apps/web-server/tests/test_merge_paused_guard.py
- O5: `pytest apps/web-server/tests -n 6` → 2125 passed after merging dev

## Review triage

- codex r1: 7 findings
- codex r1 F1 [blocker] a save between the byte comparison and `os.replace` is lost, chmod and parent swap too => fixed (17bc94c2: rename aside and exclusive link; parent swap by a hostile local process rejected as out of scope; open-handle writes stated as a limit)
- codex r1 F2 ignored files, file/directory obstructions and rename config are missed => fixed (17bc94c2; rejected part: an untracked file at a task rename destination is an ordinary both-added merge with a saved copy)
- codex r1 F3 a task-side symlink or tree is read as text, a failed base read as absent => fixed (17bc94c2)
- codex r1 F4 `git restore` can change the recovered bytes => fixed (17bc94c2)
- codex r1 F5 the snapshot check cannot pass with an outside actor, and server death is untested => fixed (17bc94c2)
- codex r1 F6 `git status` can rewrite the index => fixed (17bc94c2)
- codex r1 F7 the pause suffix contradicts the entry tests; no midway two-file test => fixed (17bc94c2)
- codex r2: 4 findings
- codex r2 F1 [blocker] a write through an open handle is lost when the moved file is unlinked => fixed (061bd677: the file is moved under `.aifactory/replaced/` and never deleted)
- codex r2 F2 [blocker] a death after the move leaves the path empty; without hard links the original cannot be put back => rejected: the empty path is the chosen trade-off (spec choice 7, intent question 7, owner decides), the original is kept and logged; fixed part (061bd677): put-back falls back to rename, death between move and link is tested
- codex r2 F3 tracked obstructions with work under them are missed => fixed (061bd677)
- codex r2 F4 the recovery command truncates the live file; spec and plan disagree on the pause suffix => fixed (061bd677)
- codex r3: 4 findings
- codex r3 F1 [blocker] diff review: the restore by rename can replace a concurrent save => fixed (7230d2fc)
- codex r3 F2 an AI failure with an empty message counted as merged => fixed (7230d2fc)
- codex r3 F3 a symlinked `.aifactory` moves originals outside the checkout => fixed (7230d2fc)
- codex r3 F4 an empty or unrelated ignore file was accepted => fixed (7230d2fc)
- codex r4: 4 findings
- codex r4 F1 [blocker] writing the ignore file can truncate an existing file => fixed (73433ae2)
- codex r4 F2 [blocker] probe cleanup can unlink a file this call did not create => fixed (73433ae2)
- codex r4 F3 restoring a directory can replace an empty one => fixed (73433ae2)
- codex r4 F4 a FIFO at the ignore path blocks the server => fixed (73433ae2)
- codex r5: 4 findings
- codex r5 F1 [blocker] a file under a private parent directory becomes readable in the kept directory => fixed (the request's directory is `0700`; asserted in `test_the_replaced_file_is_kept_with_its_bytes_and_mode`)
- codex r5 F2 the ignore file gets CRLF on Windows and is then refused => rejected: the server imports `fcntl` and does not start on native Windows
- codex r5 F3 `os.fchmod` is Unix-only => rejected: same reason
- codex r5 F4 the spec's recovery command replaces an earlier recovered copy => fixed (corrected command under Deviations)
