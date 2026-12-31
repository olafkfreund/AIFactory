# A damaged task control file

When a task's pause state cannot be read, every action a pause would stop
answers 409 (`the task control file cannot be read` or `the task plan file
cannot be read`), and the task is listed under Human Review with errors.

A broken plan with no `task_control.json` needs none of the steps below: press
Recover, which rebuilds the plan.

1. Find the path in the server log line `[task_control] Cannot read ...`. Stop
   the task if it is running.
2. Copy the damaged file aside. Do not delete it.
3. Write a new `task_control.json` in the task's spec directory to a temporary
   file and `mv` it over the old one:

   ```json
   {"status":"human_review","reviewReason":"needs_input"}
   ```

   Always write the control file, even when the plan was the damaged file (the
   control file takes precedence), then repair the plan.

   Exception: if a file in `questions/` has `"status": "rejected"` and no
   `closed_at`, write `"approval_rejected"` as the reason instead, answer any
   other open question, and clear it with apply-correction (`confirm: true`,
   through MCP or the API; the portal has no button for it). The fixer needs
   the task's local worktree; without one the call answers 409.
4. With `needs_input`, answer every open or expired question in the portal; the
   last answer clears the pause. A question that needs no permission and has a
   suggested answer gets that answer by itself after its time limit.
5. If there is no such question, nothing in the portal clears `needs_input`.
   Once you have decided the task may continue, change the reason to
   `plan_review` and approve the plan in the portal.
6. A plan approval is lost with the old file, so approve the plan again.
