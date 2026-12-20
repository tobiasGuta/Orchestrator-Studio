# Preview features

[Handbook](README.md) · [Baseline workflow](runs.md) · [API](api.md)

This guide covers builds with the expanded role library, run monitor, acceptance history and corrective runs. These features are separate from the [baseline implementation](README.md#which-guide-applies). Check your server's [OpenAPI schema](http://127.0.0.1:8765/openapi.json) before using the additional routes. An older server cannot enforce these acceptance rules.

## Startup and upgrades

Some builds launch with `python -m backend.serve` through `./run.sh` and read the bind address from YAML. Check `server.host` before starting. Use `127.0.0.1` and the [explicit loopback command](setup.md#install-and-launch). A value of `0.0.0.0` exposes the listener on all IPv4 interfaces. That launcher prints a new remote password for the `studio` account on each restart. HTTP Basic credentials and traffic are unencrypted. Keep Studio local and do not publish the port.

[Back up the installation](operations.md#backups-and-cleanup) while idle. On startup SQLite adds missing review columns and acceptance and correction tables. Refresh the dashboard. Older verification results without reliable evidence appear as `UNKNOWN`. Open the specific run to recheck its Git state. Preserve all linked worktrees.

Ordinary resume requires a clean worktree on the recorded branch and checkpoint. Boot recovery can checkpoint interrupted edits on the expected branch. When agent completion was confirmed, resuming an interrupted check can rerun the approved command.

## Roles and configuration

Check **Team overview** for every profile, including one named Default. The local default can include writers. The planner appears first, followed by workers in assignment order. Disabled workers still count as assignments and are excluded from execution.

- Open **Manage roles** to search by name, ID, provider or model. Filter by provider, model, assignment or status. Inspect all profile assignments before editing.
- **+ Role** starts read-only. New roles and library duplicates start unassigned unless you add them as workers. **Edit shared role** affects all listed profiles. **Duplicate for this profile** replaces just the selected assignment and preserves position and permissions. Update instructions that refer to old IDs yourself.
- Select **Independent reviewer** on a read-only worker to enable structured decisions. Profiles with `require_review: true` need at least one such enabled worker. Legacy profiles missing a reviewer stay visible for repair. Assign replacements in **Edit profile** and save all affected profiles together.
- Replace an active planner or sole enabled worker before disabling it. Only unassigned roles can be deleted. **Apply changes** updates the draft across profile switches. **Save** writes all edits. **Discard** restores saved settings.
- On conflict, open **Review changes**, preserve your edits separately and use **Reload saved settings** to discard the old draft after confirmation. Reapply edits to the latest settings. Server-side locking covers one Studio process. Avoid simultaneous file edits by other programs.

## Inspect results

Select a run in **Run history**. Expand **Engineering goal** to read or copy it. Goals and corrective objectives allow up to 32,000 characters each. Select a graph node to focus its task. At approval, read expanded instructions, file targets, dependencies, sandbox and commands.

**Results** shows the report, findings, verdict and command output. **Copy result** includes the decision and output. **Copy raw response** uses retained text or the saved structured object. Older records may have only extracted findings.

**Live stream** filters saved events by text, category and task. The initial view shows up to 500 matches. **Earlier events** loads older entries. Scroll up to pause following, or use **Jump to latest** to resume. **Copy filtered log** and **Copy full log** use all persisted events for the selection, including those outside the visible window. **Raw JSON** exposes event records. Treat copied data as sensitive.

## Decide what to do after a run

Check the implementation, verification, independent review and merge decision separately. A successful workspace-write turn does not prove the final Git tree changed. A missing, null or blank verification command means `NOT_CONFIGURED`. Configured checks go from `PENDING` to `RUNNING`, then `PASSED` on zero exit. Outcomes also include `FAILED`, `TIMED_OUT`, `ERROR`, `CANCELLED`, `SKIPPED` and `UNKNOWN`. Only a pass counts. A dry run executes no host command and cannot merge.

Schedule each independent reviewer after **all** write tasks through direct or transitive dependencies. The server validates this ordering. Ordinary read-only prose is informational. An invalid or missing decision on a completed review is inconclusive. A provider failure cannot establish approval.

| Result | What to do |
| --- | --- |
| `ACCEPTED` | Check that all assigned reviewers accepted the final checkpoint and all other merge requirements are met. |
| `ACCEPT_FOR_CONFINED_VERIFICATION` | Perform the allowed verification and request a fresh review with evidence. |
| `INCONCLUSIVE` | Inspect missing evidence or invalid results. Supply evidence and request another review when eligible. |
| `CHANGES_REQUIRED` | Inspect findings and consider a corrective implementation. Repeating a vote cannot clear these findings. |
| `BLOCKED` | Check the blocker classification. Only an explicit implementation blocker can authorize correction. |

**Merge Branch** requires a successful live implementation, actual changes, an intact checkpoint, all configured checks passing and no unresolved blockers. Review the destination and cumulative diff. Studio revalidates and merges the exact checkpoint locally only when requested. An operator must still decide whether the change is suitable.

## Set acceptance requirements

For a profile requiring external verification and independent review, include this fragment alongside its name, planner and workers. Assign an enabled read-only worker with `reviewer: true`.

```yaml
verification_mode: external
external_scopes: [default]
external_assurance: operator
require_review: true
require_verification: false
```

| Verification mode | Required at the final checkpoint |
| --- | --- |
| `none` (default) | No mandatory method |
| `studio` | At least one passing Studio check |
| `external` | Complete passes for every required external scope |
| `either` | Studio or all required external passes |
| `both` | Studio and all required external passes |

These settings add merge requirements. They do not schedule commands or reviewers. Every configured command must pass, and every assigned structured reviewer must accept, even if the corresponding profile flag is false. Legacy `require_verification: true` adds the Studio requirement. Combined with `external` it requires both methods.

Use 1–12 distinct scope IDs matching `[a-z][a-z0-9_-]{0,47}`. Operator reports cannot satisfy `external_assurance: authenticated`. On an eligible older run, **Apply acceptance requirements** adds stricter requirements with a reason while preserving the original profile. Existing methods, required scopes, review and assurance obligations cannot be relaxed.

## Record evidence and request a follow-up

1. In **Verification**, use **Recheck checkpoint**. Studio checks the original repository, linked worktree, branch, baseline ancestry, full commit, tree and clean status including untracked files. Missing paths, ambiguous index flags or drift can block evidence and merging. Verify the exact commit and tree in the external environment yourself.
2. Choose **Record external verification** for each scope. Record the procedure and version, environment, verifier, outcome, summary and limitations. A complete pass needs a reference or SHA-256 digest. Use a timezone for any reported execution time. References are inert. Studio neither runs the procedure nor inspects the outside environment. Reports are operator assertions. A digest identifies content without proving the outcome.
3. The latest server revision per scope is current. To replace it, identify the current record and explain why. History retains superseded reports. A current failure, cancellation, inconclusive result or incomplete pass can block merging even for an optional scope. Repeat verification and supersede the record explicitly. Changes to evidence or requirements invalidate prior acceptance.
4. Choose **Request follow-up review** when evidence exists and no active or blocking review prevents it. Confirm sharing before using live quota. Reviewers receive objectives, constraints, task and plan summaries, earlier read-only outputs and findings, Git identifiers, the cumulative diff, applicable correction context, policy and historical and current evidence summaries. These include procedures, versions, outcomes, reported times, limitations and replacement reasons. Dedicated reference, digest, verifier and environment fields stay local. Check free text and diffs for secrets. Context over 256 KiB is rejected.
5. Open the linked review for usage, quota recovery or cancellation. Only reviewers run, in a temporary read-only context. All prior structured reviewers participate with saved pins. For a legacy run without them, select one eligible reviewer from a saved profile. That choice is retained. The latest round replaces prior approval immediately. Failed, cancelled or incomplete rounds grant no approval.
6. Return to **Reviewed implementation** for the current history and merge decision. Changed inputs require another review. Runs with acceptance history and linked reviews are protected from history deletion.

## Correct a rejected implementation

**Retry** starts over at current development HEAD. **Request follow-up review** evaluates the same implementation with evidence. **Start corrective run** creates a new branch and peer worktree from the rejected, unmerged checkpoint. No verdict launches work automatically.

1. Open the implementation. It needs a successful live write, a clean changed checkpoint, specific structured findings tied to it and a clean destination branch at the original baseline. `CHANGES_REQUIRED` can qualify. A `BLOCKED` response must explicitly identify `blocker_kind: IMPLEMENTATION`. Resolve authority, evidence, safety or unclassified blockers separately. Older two-field verdicts remain readable.
2. Select a saved profile with a writer and an enabled independent reviewer. Check the parent, branch, checkpoint, combined policy and corrective objective. Existing approval requirements stay in effect. Confirm live usage only after reviewing what providers will receive. Prior objectives, restrictions, plan and task summaries, implementation excerpts, findings, requirements and current historical report summaries and limitations can be shared. The same dedicated evidence fields stay local. Corrective history is capped at 96 KiB.
3. Inspect and approve the plan when required. **Related runs** shows ancestry. The graph shows dependencies inside the selected run. In **Diff**, **Cumulative** compares against the original baseline and **Correction only** against the immediate parent checkpoint. Both include current workspace edits.
4. Verify the new checkpoint. The combined policy retains the stricter methods and assurance level and combines required scopes. Every correction requires fresh independent acceptance. Prior passes are historical. Record new external evidence and request follow-up review as needed.
5. Each outstanding review response forms one finding group identified by its step ID. Each accepting reviewer must explain the resolution and list every inherited group exactly once in `resolved_findings`. Review remaining blockers before merging the latest eligible implementation.

For a chain A → B → C, C starts at B's checkpoint and retains A's original baseline. Keep all ancestors intact. Superseded parents are frozen. Failed or cancelled attempts stay visible and the parent can offer another attempt. Missing or changed ancestors can block progress. If the destination has advanced, inspect those changes and start a new plan from the updated baseline. Studio does not rebase or switch branches.

## API extensions

Use the [baseline API](api.md) with the following differences.

- **Configuration** uses a quoted string `revision` from `GET /api/config`. Send it unchanged as the `If-Match` header on `PUT /api/config` with the full configuration object. Missing preconditions return 428, stale revisions 412 and invalid profiles 422. Even formatting changes affect the file revision.
- **Run details** from `GET /api/runs/{id}` recheck eligibility. Lists can be unchecked. In `run.summary`, read `merge_allowed`, `merge_blockers`, `can_record` and `can_review`. A `review_update` WebSocket message identifies the `parent` implementation to refresh. Steps include `execution_status`, `verification_status`, `review_verdict` and `dispatch_count`. The `attempt` counter tracks completed attempts for repair limits. Use verification event `status` for the full outcome. The compatibility field `passed` can be null. Usage totals exclude unavailable data.
- **Bound requests** below include `checkpoint` from `run.wip_commit_sha` and the integer `revision` from `run.revision` in the JSON body. Refresh details after every update or conflict. This revision is separate from the configuration header.

| Route | Additional input or result |
| --- | --- |
| `GET /api/runs/{id}/events` | All saved events for that run. |
| `GET /api/runs/{id}/diff?scope=correction` | Immediate corrective delta. Default scope is `cumulative`. |
| `POST /api/runs/{id}/requirements` | Bound request with `verification_mode`, `external_scopes`, `external_assurance`, `require_review` and `reason`. |
| `POST /api/runs/{id}/evidence` | Bound request with `scope`, `procedure`, `version`, `environment`, `verifier`, `outcome`, `summary` and `limitations`. Optional `references` (up to eight), `sha256`, `executed_at` and paired `supersedes` and `reason`. |
| `POST /api/runs/{id}/reviews` | Bound request with `share_summaries: true` and `reviewers` using the exact labels from run details. Returns the updated implementation. Find the child in `summary.active_review` or history. |
| `POST /api/runs/{id}/corrections` | Bound request with `profile` and opaque `option` from the same `correction_offer.options` entry, `objective`, `require_approval` and `confirm_live: true`. Returns the child run. |
| `POST /api/runs/{id}/merge` | Send a bound request. Only runs without acceptance history or corrective lineage can omit the body. |

Evidence outcomes are `PASSED`, `FAILED`, `INCONCLUSIVE` or `CANCELLED`. Summary and limitations each allow 1,600 characters. Short fields including procedure, version and reason allow 160. Keep secrets out of all fields.

## Dashboard tests

In builds with browser fixtures, set `STUDIO_TEST_CHROME` to an installed Chrome or Chromium executable when running `pytest -q`. The tests use temporary profiles and synthetic data. Without this variable the browser cases are skipped. To retain screenshots, point `STUDIO_ROLE_SCREENSHOTS` and `STUDIO_MONITOR_SCREENSHOTS` at existing output directories.
