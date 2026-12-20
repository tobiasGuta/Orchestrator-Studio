# HTTP and WebSocket API

[Handbook](README.md) · [Configuration](configuration.md) · [Preview extensions](preview.md#api-extensions)

Base URL `http://127.0.0.1:8765`. See the running [FastAPI explorer](http://127.0.0.1:8765/docs) and [OpenAPI JSON](http://127.0.0.1:8765/openapi.json) for the installed build. Use JSON request bodies. Keep access local. Supply one allowed Host and, if present, one allowed Origin. A WebSocket always requires an allowed Origin.

## Exercise the API

The UI starts in dry mode. **The HTTP launch endpoint defaults to live execution.** These examples explicitly select simulation and assume the bundled `coding` profile. Check `GET /api/config` if you use other profile IDs.

```bash
base=http://127.0.0.1:8765
curl -fsS "$base/api/health"
curl -fsS "$base/api/runs" -H 'Content-Type: application/json' \
  -d '{"profile":"coding","goal":"Review the parser","simulate":true,"require_approval":true}'
```

Copy `run.id` into `id`. Fetch details until `run.status` is `AWAITING_APPROVAL`. Confirm `run.simulate` is true, then approve the simulated tasks.

```bash
id=run-REPLACE_ME
curl -fsS "$base/api/runs/$id"
curl -fsS "$base/api/runs/$id/approve" -H 'Content-Type: application/json' \
  -d '{"effort_overrides":{},"approved_commands":[]}'
curl -fsS "$base/api/runs/$id"
```

Launch and approval schedule work asynchronously. Poll details or watch the socket until the run stops or needs input. Repeating a launch creates another run. If a request times out, inspect history before retrying.

## Routes

Paths below include `/api`. Replace `{id}` with the run ID.

| Method and path | Request and result |
| --- | --- |
| `GET /api/health` | Startup `preflight`, `boot_recovery`, `model_catalog` and `provider_models`. Inspect individual checks even when `status` is `ok`. |
| `POST /api/health/recheck` | Repeat environment checks and model discovery. Use the quota endpoint for limits. |
| `GET /api/quota?force=true` | Fresh reports keyed by `antigravity` and `openai`. Omit `force` to allow cached results. Successful buckets are persisted. |
| `GET /api/config` | Parsed `config`, raw `yaml`, model catalog and provider models. |
| `PUT /api/config` | Send the complete edited `config` object directly. Keep server, providers and version unchanged. If GET returns `revision`, send it unchanged in `If-Match`. |
| `POST /api/folders` | Send e.g. `{"path":"~"}`. Requires Origin equal to `http://` plus Host. Returns resolved path, parent, repository flag and immediate subdirectories. |
| `GET /api/runs` | `runs` contains up to 30 newest summaries in creation order, newest first. |
| `POST /api/runs` | Create a run and return `{"run": ...}`. See launch fields below. |
| `GET /api/runs/{id}` | `run` with steps, sessions and timeline, plus the latest 300 `events` in ascending order. |
| `GET /api/runs/{id}/adaptive` | Inspect handoffs, supplied sources, planner authorization and [revision history](#plan-revisions). |
| `POST /api/runs/{id}/adaptive` | Generate, approve or reject one proposal. Returns `{"run": ...}`. |
| `PATCH /api/runs/{id}` | Send `{"name":"Parser review"}`. Returns the updated run. |
| `DELETE /api/runs/{id}` | Delete terminal history. Returns `{"ok":true}`. Git artifacts remain. |
| `POST /api/runs/{id}/approve` | Approve pending tasks and exact commands. Returns the run. |
| `POST /api/runs/{id}/resume` | No body. Recheck paused steps or resume recovered work. Inspect the returned status, which may still be paused. |
| `POST /api/runs/{id}/cancel` | No body. Stops active work. Cancellation appears as `FAILED` with a cancellation event. |
| `GET /api/runs/{id}/diff` | `stat` and `diff` strings relative to the original baseline. Live diffs with a worktree include historical `warnings` and their messages in `stat`. Simulations return sample data. |
| `POST /api/runs/{id}/merge` | Merge into the recorded `run.base_branch` after human review. Append `?squash=true` for one commit. A dirty or mismatched destination returns 409. Dry merges are rejected. Supply the checkpoint and acceptance revision for evidence or corrective runs as described in [acceptance requests](preview.md#api-extensions). |

## Run display fields

Full run objects from `GET /api/runs/{id}` and `run_state` include the following optional fields for [Agent Office](agent-office.md). Summary lists omit them.

| Field | Meaning |
| --- | --- |
| `team` | Roles in the saved launch profile, including unassigned workers. Each entry has `role`, `role_name`, `planner`, `reviewer`, `provider`, `model`, `effort` and `sandbox`. These are launch defaults. Use the step's pins for an assignment, including approved effort overrides or retries. |
| `revision_planner` | When adaptive state references a revision planner, this contains its step ID, role, task ID, title, status, pins, plan version, execution status, dispatch count, wake time and update time. Revision planners remain outside the active task graph. |
| `simulated_planner` | The existing display fields for initial dry planning, which has no executable planner row. |

For older runs without a profile, use known step identities. Match `step.supplied[].step` to the full source step ID, including any revision prefix. The accompanying `truncated` flag describes delivery. Read the stored report from the source or the adaptive response. A compact WebSocket run can carry only `has_handoff` instead of the report.

## Launch fields

| Field | Default and interpretation |
| --- | --- |
| `goal` | Required nonblank text. |
| `repo_path` | Defaults to `.` on the server. Tilde expands under the server account. Prefer an absolute path. |
| `profile` | Saved profile ID. Omit or use null for `default_profile`. |
| `simulate` | Defaults to false. Explicitly use true for practice. |
| `require_approval` | Omit or use null for the policy default. Live commands can force approval. |
| `scenario` | Defaults to `standard`. The other [scenarios](adaptive.md#try-it-without-live-workers) require `simulate: true` and accept `knowledge`, `replan`, `planner_quota` or `budget`. |
| `simulate_quota_pause` | Defaults to false. Set true with `simulate: true` and `require_approval: false` for a pause exercise. |

## Approve a plan

While the run is `AWAITING_APPROVAL`, read `run.steps` in returned order. Review each pending task. For a live plan, collect the non-null commands of pending steps in that order, preserving duplicates. Ask the operator about every command including its retries. For a [project runner](configuration.md#trusted-project-runners), send the entire returned `verify_cmd` string, including the JSON argument list after `studio-test`. The alias alone cannot approve a command.

For the [example plan](runs.md#read-the-plan), an operator raising the writer to high effort and permitting one host command would submit

```json
{
  "effort_overrides": {"t1": "high"},
  "approved_commands": ["pytest -q"]
}
```

Use either `task_id` or the full step `id` per override. Supplying both for the same task is invalid. An empty object preserves all efforts. Unsupported efforts, unknown tasks or a mismatched command list fail approval. There is no separate retry endpoint. The dashboard creates a new run.

## Plan revisions

Fetch `GET /api/runs/{id}/adaptive` before presenting an action. It returns `status`, `state`, `authorization`, `revisions`, `history`, `handoffs` and `supplied`. State includes `active`, `pass`, `limit`, requests and the checkpoint when available. The history lists retired assignments and planner attempts. The ordered revisions carry the proposed payload, binding, decision, evidence and timestamps. Use `state.active` to identify the executing version. The acceptance ledger's `run.revision` is separate.

POST one JSON body to the same path **after the corresponding operator decision**. This table uses `d` for the GET result and `p` for the pending revision. Send actual returned values. The binding is a 64-character lowercase hex string.

| `action` | `version` | `binding` | `approved_commands` |
| --- | --- | --- | --- |
| `generate` | `d.state.pass + 1` | `d.authorization` | Omit or send `[]`. Authorizes a read-only pass. |
| `approve` | `p.version` | `p.binding` | All non-null `verify_cmd` strings from `p.payload.tasks` in order, including duplicates and full trusted runner labels. |
| `reject` | `p.version` | `p.binding` | Omit or send `[]`. Leaves the run paused. |

The first generation request sends `version: 1` and proposes v2. Rejected or failed passes consume a number. Use the returned proposal version for execution decisions. The original `/approve` endpoint cannot activate replacements. Repeating an identical active approval does not redispatch. Conflicts, changed snapshots, superseded proposals and exhausted budgets return 409. Reload before deciding again. Unknown runs return 404 and invalid bodies return 422. Use the existing `/resume` and `/cancel` routes for [recovery](adaptive.md#recovery-and-troubleshooting).

## WebSocket

Connect to `ws://127.0.0.1:8765/ws` from Studio with Origin `http://127.0.0.1:8765`. The server sends JSON messages to connected clients. Filter by run ID. A text `ping` receives a plain text `pong`.

| Message `type` | Data |
| --- | --- |
| `hello` | `runs` with up to 15 recent summaries |
| `run_state` | Updated run with compact adaptive state and `has_handoff` markers. Fetch selected-run details for report contents. |
| `event` | `event` with `id`, `run_id`, nullable `step_id`, `kind`, `payload` and UTC `created_at` |
| `quota_update` | `quotas` with report success, error and bucket data |
| `config_updated` | Saved `config` and `yaml` |
| `run_deleted` | `run_id` to remove from local history |

Typical event kinds include `worktree_ready`, `plan_generated`, `plan_approved`, `step_dispatched`, `worker_init`, `verification_result`, `file_warning`, `paused_quota`, `run_resumed` and `run_error`. After reconnecting, fetch run details and deduplicate by event ID. The socket does not replay all events. A timeline can include older attempt boundaries beyond the event window.

Knowledge events include `handoff_created`, `handoff_diagnostic`, `handoff_omitted` and `handoff_injected`. Look for `replan_requested`, `replan_checkpointed`, `replan_paused`, `replan_started`, `replan_proposed`, `replan_approved`, `plan_revision_activated`, `replan_rejected`, `replan_checkpoint_failed`, `replan_validation_failed`, `replan_retry_limit` and `replan_limit_reached`. Use the saved run status and `/adaptive` after a disconnect. The stream alone cannot reconstruct authorization.

## Handling errors

Read the JSON `detail` field. HTTP 400 usually means an invalid action or input, 403 a disallowed header or immutable setting, 404 a missing resource, 409 a conflict and 422 request validation failure. Refresh the run or configuration before resubmitting a conflicting request. Execution failures after a successful launch appear in `run.error`, step status, `pause_reason` and events.
