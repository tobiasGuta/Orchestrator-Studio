# Operations and troubleshooting

[Handbook](README.md) · [Run workflow](runs.md) · [API](api.md)

Start with the selected run's ID, status, most recent events and the affected step's `pause_reason`. Keep the worktree and provider session intact while diagnosing an interruption.

## Quota pauses

Studio checks available capacity before each live dispatch, including planning. It uses the lowest remaining fraction among relevant enabled windows. One empty weekly window can block a model with available five-hour capacity. Missing, invalid or unconfirmed headroom also causes a pause. A rounded percentage on the dashboard may hide a small positive fraction.

Studio serializes live model turns per provider across all projects in one server process. Codex and Antigravity can run concurrently. A waiting worker gets a new quota reading once its provider is free. Operator holds and verification waits release the slot. Other processes and external clients can still use the same account. Check **Agent Office → Servers** for active and waiting tasks.

The **Google credits off** badge describes the Google configuration at the last preflight check. Codex checks ChatGPT authentication and the provider's included-usage decision before dispatch and resume. Both the five-hour and weekly readings must be available. If the provider denies included usage or its status is unknown, Studio pauses even when the meters show capacity. The dashboard cannot verify whether extra Codex billing is disabled at the account level. Check your provider settings before live work. A reserve is a starting threshold and cannot cap the consumption of an individual turn.

On a quota pause the engine records a Git checkpoint, a reason and an estimated `wake_at`. It holds other pending work on that provider within the run. Independent work on the other provider can finish first. The run can still show `RUNNING` while a step is paused.

1. Studio refreshes both providers every 30 seconds while a dashboard is connected. Choose **Refresh quotas** for an immediate check. Inspect the pool and both reset times. If a probe failed, run `python verify_env.py --probe-quota` in the Studio environment and fix login, settings or connectivity.
2. With `wait_and_resume`, leave the server running. It checks for due steps every 15 seconds. The default buffer adds 90 seconds to the reset. Without a usable reset, a failed preflight schedules another check after five minutes plus the buffer. A worker-reported pause can use a provider delay or one hour plus the buffer.
3. With `checkpoint_and_pause`, choose **Verify Quota & Resume** when ready. You can also use this action before an automatic wake. Live resumption requires a fresh positive reading. Refreshing the dashboard alone does not resume work.
4. Confirm a `run_resumed` event and check the step's model and effort. If capacity is still unavailable the step stays paused. Preserve the run and wait for the next check.

An overload is handled separately. `OVERLOAD_BACKOFF` retries after 5, 10 and 20 seconds with the default budget. Further configured delays are capped at 60 seconds. A hard provider error ends the step. [Retry limits](configuration.md#policy) also bound repeated verification failures.

## Restart and recovery

Stop when idle if possible. After an unexpected exit, restart **one** server from the same Studio directory and account. Check `boot_recovery` with the [authenticated health request](api.md#exercise-the-api). Startup inspects interrupted queued, planning and running work, including runs waiting for verification. A restart invalidates any pending verification request. For a saved verification checkpoint, **Resume verification** requests fresh approval for the same commit without another model turn. Studio stops if the worktree changed. This applies to new checkpoints still awaiting approval, not checks already authorized or in flight. For other interrupted work, Studio attempts to stop identifiable orphan workers, reconcile Git state and checkpoint pending edits. An interrupted attempt can appear as `attempt_interrupted`.

| Status | Operator action |
| --- | --- |
| `AWAITING_APPROVAL` | Review the plan and commands. Approve or cancel. |
| `PAUSED_QUOTA` | Follow the quota procedure above. |
| `RECOVERED` | Check the worktree, previous events and any interrupted host test. Use **Resume verification** for a pending check or **Verify Quota & Resume** for interrupted work. |
| `BLOCKED` | Read the reviewer’s output, resolve missing access or unclear instructions, and retry with a new plan. Blocked runs cannot merge. |
| `FAILED` | Inspect the error and preserve useful changes. Retry creates a separate run. |
| `SUCCEEDED` | Review the results and diff before any [merge](runs.md#decide-whether-to-merge). |

Compare the recorded branch and checkpoint with Git before resuming. The baseline recovery routine can report an advanced HEAD as reconciled. Investigate unexpected changes. An interrupted task or approved check may run again, so inspect any side effects first. Older runs with no recorded command approval need a new plan.

## Diagnosis

| Symptom | Check |
| --- | --- |
| UI won't start | Activate `.venv`, verify Python 3.11+, inspect the first YAML validation error and check for another process on port 8765. |
| HTTP 403 or WebSocket closes with 1008 | Open the exact local URL in [setup](setup.md). Verify Host and Origin, including port. The folder picker requires same-origin HTTP. |
| Quota unknown despite a ready preflight | Check the probe results separately, CLI logins and model pool. Recheck health after installing a CLI. |
| Live plan fails before approval | Check for a committed HEAD, write access to the parent directory and a valid model. Inspect schema, worker IDs, task dependencies and commands. |
| A read-only goal produced no patch | Check the selected profile, planned worker sandbox and review output. A review can succeed with no edits. |
| Verification environment/setup error | Check the runner executable, permissions and dependencies on the server PATH. Fix the setup before relaunching. |
| Unsupported Git filter | Review the named filter and its source in Git configuration. Studio refuses custom commands to preserve the expected file format. |
| Tests fail only in Studio | Check the reviewed commit, server PATH and project dependencies. Ignored fixtures are absent from the temporary checkout. Look for a removed test, skip marker, timeout or loop guard in Verification. |
| Empty output or denied actions | Inspect the worker error and role permissions. An empty result can fail even after an exit code of zero. Replan if the requested task needs a different role. |
| Missing or changed worktree | Use `git worktree list --porcelain` from the original repository and compare the recorded path, branch and HEAD. Preserve unexpected work before attempting repairs. |
| Merge fails | Check both checkouts, checkpoint SHA, the launch branch, Git identity and any pending conflict. A failed squash commit can leave staged changes. In preview builds, refresh [merge blockers](preview.md#decide-what-to-do-after-a-run). |
| History looks incomplete | The API lists 30 recent runs. Use the saved run ID to fetch details. After a socket disconnect, reload the selected run. |

## Backups and cleanup

The server stores run goals, prompts or outputs, session identifiers, file paths, commands and events locally. Logs, diffs, screenshots and exported reports can contain source code or secrets. Restrict access to the Studio checkout, `data/`, CLI session stores and backups. Review text before sharing it.

- **Before upgrading**, let work finish, stop Studio and back up `orchestrator.yaml` and the entire `data/` directory, including any SQLite WAL sidecars. Keep the original Git repository, its worktree metadata, peer directories and CLI sessions together. The database alone cannot recreate edits or provider history.
- **To restore**, stop the server, restore the matching files at the same paths, check `git worktree list` and provider logins, then restart. Review recovery results before resuming.
- **To inspect space**, run the following from Studio. Some paths may be absent.

```bash
du -sh data/ ~/.codex/log/ ~/.codex/sessions/
git -C "$repo_path" worktree list --porcelain
git -C "$worktree_path" status --short --branch
git -C "$repo_path" branch --merged
```

Only retire a worktree after reviewing its contents, saving needed artifacts and confirming that no run, review or correction still needs it. Record its exact path and branch. For a completed, merged run, set the variables from its details and confirm the intended destination branch is checked out. Then use Git's normal checks.

```bash
git -C "$repo_path" worktree remove "$worktree_path"
git -C "$repo_path" branch -d "$branch_name"
```

After a squash, Git may still consider the task branch unmerged because its commits are absent from the destination history. If Git refuses, inspect the reason. Avoid forcing removal. Deleting history in Studio leaves Git objects, CLI transcripts and worker logs on disk. Follow each CLI's retention controls only after checking that no session is needed for recovery.
