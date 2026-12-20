# Handoffs and controlled replanning

[Handbook](README.md) · [Run workflow](runs.md) · [API](api.md#plan-revisions) · [Acceptance report](V1-ACCEPTANCE-REPORT.md)

A read-only explorer can discover a constraint without changing any files. Make the writer depend on that explorer. When the explorer succeeds, the writer receives its report with the next task prompt. Writers can pass decisions to reviewers the same way.

If a discovery invalidates the plan, Studio pauses the run and preserves the worktree. **Generating a replacement plan and executing it are separate decisions.** A worker can request the pause. Only the operator can authorize another planner pass, activate a revision or merge a branch.

## Try it without live workers

[Start Studio](setup.md#install-and-launch). Select **Coding** or a profile with a writer and an ordinary read-only worker. Keep **Dry run** checked, enter “Preserve the parser interface for existing clients”, choose a **Dry-run scenario**, launch and approve the initial plan. These scenarios simulate the provider responses. They use the normal database, scheduler and approval workflow. They skip live coding, host commands and changes to the target checkout. Normal dashboard startup can still check installed CLIs and quota.

| Scenario | API value | What to inspect |
| --- | --- | --- |
| Standard plan | `standard` | The existing team simulation and optional quota exercise in [Running a project](runs.md#practice-without-a-live-worker). |
| Two explorers → writer | `knowledge` | Expand **Handoff** on `t1` and `t2`. Find **Reports supplied** on `t3`. The profile needs an ordinary read-only worker without the independent reviewer flag. |
| Architecture discovery | `replan` | Inspect the paused `t2` and completed `t1`. Choose **Generate revised plan**. Refresh or restart Studio before deciding. Compare the two assignments, then choose **Approve revised plan**. Only the remaining work runs. |
| Architecture discovery, rejection path | `replan` | Choose **Reject and stay paused**. Reload the run. Inspect **Revision history**. Authorize a new pass if available or cancel. |
| Planner quota pause | `planner_quota` | Generate a plan, then choose **Verify Quota & Resume**. The resumed simulated pass still stops for approval. |
| Replan limit | `budget` | With the default budget, generate and approve twice. A third discovery stops at `REPLAN_LIMIT`. Inspect the preserved work and cancel. |

For the last three API values a writer is enough. A profile that also assigns an independent reviewer keeps that review downstream of the writer. A report of partial edits during simulation is illustrative.

## What reaches the next worker

Studio asks ordinary workers for one final JSON object. The adapter uses the last Codex agent message or the Antigravity structured result or final response. The existing native planner and independent review schemas keep their own contracts. A worker can return this report in the same turn as the work.

```json
{
  "schema_version": 1,
  "summary": "Three clients still depend on the legacy parser result.",
  "constraints": ["Preserve the return type."],
  "relevant_files": ["src/parser.py"],
  "findings": ["The CLI checks for an empty list."],
  "decisions": ["Keep an adapter for old clients."],
  "risks": ["Changing the type would break the CLI."],
  "recommendations": ["Test empty input."],
  "open_questions": []
}
```

The integer version and a nonblank summary are required. Other fields are optional arrays of strings. Extra keys and incorrect types invalidate the report. Studio supplies the run, step, task, role, provider, plan version, dispatch attempt, creation time, checkpoint, validation result and truncation flag. Simulations can have a null checkpoint. Provider exit, quota handling and verification still determine success.

| Boundary | Behavior |
| --- | --- |
| Parsing | Up to 64 KiB of serialized report JSON. Prose, examples and nested reports cannot direct execution. |
| Fields | Up to 1,000 characters per string, ten entries per list and twenty relevant files. |
| Stored report | Up to 4,096 UTF-8 bytes including provenance. Summary, constraints and risks get priority. |
| Injected block | Up to 16,384 UTF-8 bytes including the untrusted-data header and JSON framing. Direct dependencies split the available space evenly in task-ID order. |
| Provenance | Studio checks the source run, successful attempt, active step, role, provider, checkpoint and plan version. A preserved success keeps its original version. |

These are byte and character limits. Actual model token counts vary. Studio rebuilds valid JSON after shortening fields. A source can fit on disk and still be shortened in a crowded prompt. **Reports supplied** and the `handoff_injected` event identify the sources and whether they were shortened. The report itself stays on its source task.

- `validated` means the report passed the schema. Its statements still need review.
- `fallback` is a bounded excerpt of ordinary output, including plain findings. An empty result has no usable excerpt. Older successful read-only steps with only text use a `legacy` excerpt.
- `invalid` indicates a malformed optional report. Studio records a diagnostic and substitutes a placeholder. A malformed request for a control action fails closed.
- `withheld` indicates a recognized credential, copied report or control marker. Filtering is best effort. Keep secrets out of prompts, files and test output. Original results and CLI logs can still contain sensitive data.

Only explicit direct dependencies are eligible. A chain `t1 → t2 → t3` gives `t3` the report from `t2`. Add `t1` to `t3.depends_on` if it needs both. Failed attempts, retired assignments, unrelated steps and other runs do not contribute. Reports cannot grant access, change roles or approve commands.

## When the plan stops making sense

A new constraint, incompatible interface, unsafe migration or impossible dependency can justify a pause. Use the existing repair and quota paths for ordinary check failures, overload and exhausted capacity. A successful ordinary worker can return the following **instead of** a handoff. Studio puts the exact `request_for` value in that dispatch's instructions.

```json
{
  "outcome": "REPLAN_REQUESTED",
  "request_for": "run-ab12cd34:t2@1",
  "reason": "The requested replacement would break three existing callers.",
  "evidence": ["Each caller consumes the old result type."],
  "affected_tasks": ["t2", "t3"],
  "discovered_constraints": ["Preserve compatibility."],
  "recommended_changes": ["Introduce a compatibility adapter."],
  "work_completed": ["Mapped the call sites."],
  "partial_changes": true
}
```

All fields are required. The object is capped at 8 KiB. Evidence and affected tasks must be nonempty. IDs must belong to this active graph. Each note is at most 1,000 characters. The binding uses the step ID and dispatch number. The planner, independent reviewers, failed turns, denied actions, text containing the keyword and quoted examples cannot initiate this workflow. The binding helps reject stale examples. It does not prove that an observation is true.

```mermaid
flowchart TD
    Run[RUNNING] -->|Validated discovery| Drain[PAUSING_FOR_REPLAN]
    Drain -->|Readers settle and Git checkpoint succeeds| Wait[AWAITING_REPLAN]
    Drain -->|Duplicate reason or no budget| Limit[REPLAN_LIMIT]
    Drain -->|Checkpoint failed| Stop[REPLAN_CHECKPOINT_FAILED]
    Wait -->|Operator authorizes pass| Plan[REPLANNING]
    Plan -->|Quota exhausted| Quota[REPLAN_PAUSED_QUOTA]
    Quota -->|Confirmed headroom| Plan
    Plan -->|Provider or validation failure| Fail[REPLAN_FAILED]
    Fail -->|Operator retries within budget| Plan
    Plan -->|Valid proposal| Review[AWAITING_REPLAN_APPROVAL]
    Review -->|Reject| Reject[REPLAN_REJECTED]
    Reject -->|Operator authorizes another pass| Plan
    Review -->|Approve exact proposal and checks| Run
```

1. The request and dispatch barrier are committed together. The requesting task stays incomplete as `REPLAN_REQUESTED`. Already-running readers can finish. Concurrent discoveries share a pause. Writers and checkpoints remain exclusive.
2. Studio checks the linked worktree, preserves changed files in a Git checkpoint and records the snapshot. Inspect **Diff**, warnings and the checkpoint. The worker's partial-changes flag is a claim. Git provides the file evidence. [Checkpoint staging rules](runs.md#decide-whether-to-merge) still apply.
3. **Generate revised plan** authorizes the pinned read-only planner on that snapshot. A live pass uses subscription capacity. The structured context contains the goal, initial plan, current revision, tasks, completed reports, requests, approved roles, verification status and a tail of up to 500 characters per check, plus up to 100 changed paths. Studio rejects a context over 192 KiB. The planner sees the trusted runner alias in place of its private argument list.
4. Compare preserved tasks, removed assignments, replacements, additions and reasons. Inspect goals, dependencies, models, efforts and retry ladders, permissions, targets and commands. Check whether the proposal still satisfies the original goal and handles partial work. **Structural validation cannot establish semantic correctness.**
5. **Approve revised plan** authorizes precisely those remaining assignments and their checks. Live checks require separate command confirmations. Studio rechecks the checkpoint, role snapshot, task contents and approvals. Activation records the decision, retires incomplete steps and inserts new steps in one SQLite transaction. **Reject and stay paused** leaves the invalidated tasks stopped. Neither action merges changes.

## Revision rules and limits

The first approved or automatically accepted plan is v1. Each authorized planner pass reserves another revision number, including failed passes. Numbers can have gaps. Each proposal stores its parent, source requests, checkpoint, planner settings, original task references, changes, approval binding and decision history. Only one revision is active. The run's separate acceptance `revision` concerns [review and merge evidence](preview.md#decide-what-to-do-after-a-run).

The revised planner returns the usual [plan fields](runs.md#read-the-plan) with a nonblank summary up to 2,000 characters and a maximum proposal size of 64 KiB. Each remaining task has a fresh `t` plus digits ID of at most 32 characters, a nonblank `reason` up to 1,000 characters and `replaces` listing unfinished IDs. An empty list adds a task. Every unfinished task must be accounted for exactly once. Dependencies can point to preserved successes or new tasks. Combined plans have at most eight tasks.

Completed tasks retain their identities, approvals, evidence, checkpoints and handoffs. A correction needs a new task. Studio validates the graph, restricts roles to the launch snapshot, preserves outstanding checks, rejects read-only assignment elevation and requires independent review after all writers. Revised step IDs include the version. An older tab cannot approve a newer proposal.

Set `policy.max_replans` in [configuration](configuration.md#policy) before launch. The default is two, the range is zero through five. The run remembers the budget. A failed, interrupted or rejected pass still counts. Overload retries use `max_overload_retries`. A quota resume continues the same pass, with up to two quota redispatches beyond the initial turn. Unsuccessful preflight probes do not count as turns. A repeated normalized reason from an earlier cycle or an exhausted budget blocks further generation. There is no in-place extension.

## Recovery and troubleshooting

| Situation | Action |
| --- | --- |
| Waiting for a planner or proposal decision | Reopen the run and inspect **Revision history**. Refresh and quota wake-ups cannot approve anything. |
| `REPLAN_PAUSED_QUOTA` | Wait for the existing wake loop or use **Verify Quota & Resume**. Live execution checks fresh capacity for the same model. Manual quota policy requires the button. |
| `REPLAN_FAILED` | Read the error. An interrupted planner needs a newly authorized pass. Retry only with remaining budget and an unchanged snapshot. |
| `REPLAN_REJECTED` or `REPLAN_LIMIT` | Inspect completed work and partial changes. Generate another proposal only if offered. Otherwise cancel and plan a fresh run. A fresh checkout starts from the project's committed HEAD. |
| `REPLAN_CHECKPOINT_FAILED` or snapshot mismatch | Preserve the worktree and inspect branch, HEAD, index, untracked files and permissions. Resolve unexpected edits deliberately. A stale approval cannot override a mismatch. |
| Restart during checkpoint or activation | Boot reconciles the worktree and restores the barrier. An interrupted activation rolls back as a unit. A committed activation or interrupted revised worker returns as `RECOVERED`. Review side effects before resuming. |
| Need to stop | **Cancel** terminates work and records `FAILED` with an operator cancellation. Keep any useful checkpoint or unstaged edits. Cancellation leaves the branch and worktree in place. |

[Back up Studio](operations.md#backups-and-cleanup) before upgrading. Startup adds `runs.adaptive_json`, `steps.plan_version`, `retired`, `handoff_json`, `supplied_json` and the `plan_revisions` table. Existing rows default to v1 and remain readable. Studio does not fabricate past reports or approval history. Start a new run for full revision support on legacy work. Terminal history deletion removes associated revision records subject to existing lineage protections. Git cleanup stays separate.
