# Running a project

[Handbook](README.md) · [Setup](setup.md) · [Troubleshooting](operations.md)

A **profile** chooses one planner and a set of available workers. A **plan** assigns specific tasks to those workers. A **run** records the plan, its execution and the Git checkpoint. Several tasks may use the same role. A planner can leave unnecessary workers out.

## Practice without a live worker

1. In **New run**, select **Coding**, leave **Dry run** and **Require approval** enabled, and enter a short goal. Choose **Launch run**. In **Run monitor**, inspect the two tasks and select **Approve & Execute Plan**. The planner is simulated. The sample diff, token counts and verification output are illustrative.
2. Start another **Dry run**. This time clear **Require approval** and select **Simulate quota pause**. Watch for `PAUSED_QUOTA`, then click **Verify Quota & Resume**. Turning off approval for this exercise keeps the simulation flag on the initial dispatch path. Re-enable approval before live work.

The baseline simulator builds a chain from up to eight enabled workers in profile order. Preview builds place independent reviewers last. The pause targets the second task, or the first for a single worker. On the baseline build a writer in position two also demonstrates a failed check and repair. The [hybrid example](../examples/hybrid.yaml) has that ordering. In preview builds synthetic host checks are marked skipped.

## Launch live work

1. Complete [preflight](setup.md#check-readiness). Save or discard any draft settings. Select a profile and inspect **Team overview**. Use **Default** for inspection or **Coding** for changes in the bundled configuration.
2. Select **Browse** or enter the project's absolute path. A dot refers to the server's working directory, usually Studio itself. **Remember profile for this path** stores a preference in the current browser. It does not add a file to the project.
3. Write a goal with a concrete failure, expected behavior, scope, constraints and desired checks. For example,

   > In src/parser.py, make parse("") return an empty list. Preserve the behavior for whitespace and invalid tokens. Add a regression test in tests/test_parser.py. Run pytest -q after the change. Have security_review inspect the final diff for regressions. Leave changes uncommitted.

4. Clear **Dry run**. Keep **Require approval** checked and select **Launch run**. Review any quota warning. Studio creates the worktree and asks the planner to inspect it immediately. Approval controls the planned tasks. The planner has already used the provider by this point.

## Read the plan

A valid plan for the bundled Coding profile could look like this.

```json
{
  "summary": "Handle empty input and review the change.",
  "tasks": [
    {
      "id": "t1",
      "title": "Fix empty input",
      "role": "implementation",
      "goal": "Add the regression test and implement the empty string case.",
      "target_files": ["src/parser.py", "tests/test_parser.py"],
      "verify_cmd": "pytest -q",
      "depends_on": []
    },
    {
      "id": "t2",
      "title": "Check parser compatibility",
      "role": "security_review",
      "goal": "Review the diff for changes to whitespace and invalid tokens.",
      "target_files": ["src/parser.py", "tests/test_parser.py"],
      "verify_cmd": null,
      "depends_on": ["t1"]
    }
  ]
}
```

Studio adds the profile's enabled worker IDs to the [schema](../plan.schema.json). Plans contain 1–8 tasks. IDs must be unique and match `t` followed by digits. All dependencies must exist, and the graph must be acyclic. Include every field shown. Extra fields are rejected. The planner produces this JSON internally. The launch API takes a goal.

Check that the reviewer depends on all the work it should inspect. Tasks share the worktree. A successful read-only task also passes a JSON excerpt of its final output to each direct dependent, including across providers. The prompt labels these reports as untrusted data and includes the task, role and truncation flag. Each encoded excerpt is capped at 1,500 characters. Put important findings first. Full transcripts and writer output stay out of this handoff.

Use exact repository-relative paths in `target_files`. Studio checks pending tracked and nonignored untracked changes against a nonempty list before host verification and on a worker quota pause. An empty list leaves scope unspecified. Directory prefixes and globs have no special meaning. A mismatch produces a warning. It does not block the worker or its checkpoint.

## Approve and verify

Read the goal, role, model, effort, permissions, dependencies and test command for each task. Inspect the `plan_generated` event for full details. You may change a task's effort to a supported setting before approval. Cancel and relaunch with a revised goal if the plan is unsuitable.

**Approve & Execute Plan** asks about each live host command, including repeated commands. Even if you disable general approval, a live plan containing any command requires approval. Plan approval lets the worker start. After the edits, Studio checkpoints the work and enters `AWAITING_VERIFICATION`. Select **Review diff to verify**, read the changes and warnings, then select **Run verification once** at the end of the diff or **Cancel**. Every retry requires a new decision.

| Allowed value of `verify_cmd` | Effect |
| --- | --- |
| `null` | Skip the host runner. No default test is selected. |
| `pytest`, `pytest -q`, `python3 -m pytest` | Run the indicated Python test command. |
| `npm test` | Run the project's npm test script. |
| `cargo test` | Run the Rust tests. |
| `studio-test` | Use the [trusted runner](configuration.md#trusted-project-runners) for the original repository. Inspect the expanded arguments at approval. |

These fixed commands execute **on the host** in a temporary detached checkout of the reviewed commit with a 300-second timeout. Ignored files and local dependencies from the task worktree are absent. Studio passes only the command search path, language and time zone settings, system root where present, a temporary `GOCACHE` and the required auto-update flag. The host’s `HOME` is omitted. Even read-only workers can have a host command. Test scripts and plugins can read local data, use the network or modify files. Only approve commands for trusted projects. Agent tools inside a worker are governed separately by its CLI permissions.

Studio flags changed test paths, common test configuration files and Git attribute files for review. Before host verification, Studio also checks the diff for removed or empty test files and some newly added skip markers. Inspect changes to assertions and test configuration yourself. Exit codes 126 and 127 stop the step as environment/setup errors without repair or effort escalation. Other failed checks can trigger a repair with the previous output and a higher allowed effort. See [retry policy](configuration.md#policy).

## Monitor the work

Select a run in **Run history**. Expand the monitor for a larger graph. Use the bell to enable browser notifications if supported. Leave Studio running even if you close the browser tab.

| View | What to look for |
| --- | --- |
| **Live stream** | Dispatch, tool activity, warnings, failure details and quota events |
| **Timeline** | Attempt boundaries, pauses, retries and overlap between independent readers |
| **Usage** | Reported token totals and cache activity. Use quota reports for remaining capacity. |
| **Diff** | Git changes relative to the original commit, including a bounded preview of untracked files |
| **Verification** | Which commands actually ran, their exit codes and output |
| **YAML** | Studio configuration. The run retains the profile snapshot taken at launch. |

## Decide whether to merge

`SUCCEEDED` means the scheduled steps completed. A task with no command can succeed without executing any tests. A read-only worker can successfully report a serious defect. Read the findings and confirm the desired tests ran against the final changes. Builds with structured verdicts add [acceptance checks](preview.md#decide-what-to-do-after-a-run).

For a live run, inspect the original checkout and the run worktree. Set these variables from the run details first.

```bash
git -C "$repo_path" status --short --branch
git -C "$worktree_path" status --short --branch
git -C "$worktree_path" rev-parse HEAD
git -C "$worktree_path" diff --stat "$base_sha"
git -C "$worktree_path" diff "$base_sha"
```

Check the source branch and `wip_commit_sha`, the full diff and the destination branch. Keep the original checkout clean. If it has moved since planning, evaluate the intervening changes and retest before integrating.

Review **Diff** for file warnings. The dashboard marks invisible and bidirectional control characters with their code points, such as `[U+202E]`. When an Antigravity reviewer receives a truncated diff, it also gets the full list of changed files. Studio warns you before verification and merge. Inspect any changes beyond the 32,000-character excerpt yourself.

Before checkpointing, Studio reports nonignored untracked files, including legitimate new source files. Each warning shows the count and up to 32 names. Warnings persist even if a later repair removes a file. They do not filter `git add -A`. Keep secrets out of the worktree and update project ignore rules before starting.

Studio records the original branch as `base_branch` at live launch. Both merge options require a clean original checkout on that branch and a clean task worktree on the expected branch at the recorded checkpoint. Return to the original branch if you switched. Detached launches and older runs without a recorded branch cannot merge through Studio. Review the changes manually or launch a new run.

- **Merge Branch** uses `git merge --no-ff` and keeps the task's checkpoint history.
- **Squash Merge** runs `git merge --squash` followed by a normal commit. It brings the final changes into the destination as one commit. It leaves intermediate history on the task branch. It cannot remove unwanted files still present in the final change.

Neither action pushes or removes the worktree. Avoid concurrent Git operations during a merge. A conflict or failed commit can leave changes in the original checkout. Inspect `git status` and the index before proceeding.

## History actions

- **Rename** gives a run a display name of 1–100 characters. IDs and Git names stay the same.
- **Cancel** stops ongoing execution and marks unfinished work failed. Inspect the worktree for uncommitted edits. Cancellation does not undo changes.
- **Retry** starts a new run with the same goal, path and mode using the currently saved profile and current project HEAD. A live retry uses quota. To continue paused work, use [resume](operations.md#quota-pauses).
- **Delete** removes finished run history. Record branch and worktree details first. [Git cleanup](operations.md#backups-and-cleanup) is separate.
