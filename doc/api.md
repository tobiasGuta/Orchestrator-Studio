# HTTP and WebSocket API

[Handbook](README.md) · [Configuration](configuration.md) · [Preview extensions](preview.md#api-extensions)

Base URL `http://127.0.0.1:8765`. See the running [FastAPI explorer](http://127.0.0.1:8765/docs) and [OpenAPI JSON](http://127.0.0.1:8765/openapi.json) for the installed build. Use JSON request bodies. Keep access local. Supply one allowed Host and, if present, one allowed Origin. A WebSocket always requires an allowed Origin.

Every HTTP request under `/api` needs the `X-Studio-Token` header. Copy the value after `#token=` from this server’s private launch link. Keep it out of URLs sent to the server, shell history and logs. The Bash helper below passes the header on standard input. Repeat the prompt after a restart.

## Exercise the API

The UI starts in dry mode. **The HTTP launch endpoint defaults to live execution.** These examples explicitly select simulation and assume the bundled `coding` profile. Check `GET /api/config` if you use other profile IDs.

```bash
base=http://127.0.0.1:8765
read -rs -p 'Studio token> ' studio_token
echo
studio_request() {
  printf 'X-Studio-Token: %s\n' "$studio_token" | curl -fsS --header @- "$@"
}
studio_request "$base/api/health"
studio_request "$base/api/runs" -H 'Content-Type: application/json' \
  -d '{"profile":"coding","goal":"Review the parser","simulate":true,"require_approval":true}'
```

Copy `run.id` into `id`. Fetch details until `run.status` is `AWAITING_APPROVAL`. Confirm `run.simulate` is true, then approve the simulated tasks.

```bash
id=run-REPLACE_ME
studio_request "$base/api/runs/$id"
studio_request "$base/api/runs/$id/approve" -H 'Content-Type: application/json' \
  -d '{"effort_overrides":{},"approved_commands":[]}'
studio_request "$base/api/runs/$id"
```

Launch and approval schedule work asynchronously. Poll details or watch the socket until the run stops or needs input. Repeating a launch creates another run. If a request times out, inspect history before retrying.

## Routes

Paths below include `/api`. Replace `{id}` with the run ID.

| Method and path | Request and result |
| --- | --- |
| `GET /api/health` | Startup `preflight`, `boot_recovery`, `model_catalog` and `provider_models`. Inspect individual checks even when `status` is `ok`. |
| `POST /api/health/recheck` | Repeat environment checks and model discovery. Use the quota endpoint for limits. |
| `GET /api/quota` | Return cached successful reports only. This can be empty. |
| `POST /api/quota?force=true` | Fresh reports keyed by `antigravity` and `openai`. Omit `force` to allow cached results. Successful buckets are persisted. |
| `GET /api/config` | Parsed `config`, raw `yaml`, model catalog and provider models. |
| `PUT /api/config` | Send the complete edited `config` object directly. Keep server, providers and version unchanged. If GET returns `revision`, send it unchanged in `If-Match`. |
| `POST /api/folders` | Send e.g. `{"path":"~"}`. Requires Origin equal to `http://` plus Host. Returns resolved path, parent, repository flag and immediate subdirectories. |
| `GET /api/runs` | `runs` contains the newest 30 summaries and any older active runs, newest first. Each includes compact task data in `floor`. |
| `POST /api/runs` | Create a run and return `{"run": ...}`. See launch fields below. |
| `GET /api/runs/{id}` | `run` with steps, sessions and timeline, plus the latest 300 `events` in ascending order. |
| `PATCH /api/runs/{id}` | Send `{"name":"Parser review"}`. Returns the updated run. |
| `DELETE /api/runs/{id}` | Delete terminal history. Returns `{"ok":true}`. Git artifacts remain. |
| `GET /api/runs/{id}/office` | Returns task milestones in `history` for a finished run. Returns 409 while work is pending. |
| `POST /api/runs/{id}/office` | Start a separate discussion or plan with the saved team. Returns the new run. See [Agent Office](#agent-office). |
| `POST /api/runs/{id}/office/control` | Send a task control. Stale or incompatible changes return 409. |
| `GET /api/runs/{id}/memory` | List project and personal memories in `entries`. |
| `POST /api/runs/{id}/memory` | Store an operator-written memory. Returns its `id`. |
| `PUT /api/runs/{id}/memory/{key}?revision=1` | Replace text and category using the current revision. Preserve the scope and role. |
| `DELETE /api/runs/{id}/memory/{key}?revision=1` | Remove the entry using its current revision. A stale revision returns 409. |
| `POST /api/runs/{id}/approve` | Approve the plan and command list. Returns the run. |
| `POST /api/runs/{id}/verify` | Submit the current diff’s `verification` object to run that command once. Stale or reused requests return 409. |
| `POST /api/runs/{id}/resume` | No body. Recheck paused steps or resume recovered work. Inspect the returned status, which may still be paused. |
| `POST /api/runs/{id}/cancel` | No body. Stops active work. Cancellation appears as `FAILED` with a cancellation event. |
| `GET /api/runs/{id}/diff` | `stat` and `diff` strings relative to the original baseline. Live diffs with a worktree include historical `warnings` and their messages in `stat`. Simulations return sample data. |
| `POST /api/runs/{id}/merge` | Merge into the recorded `run.base_branch` after human review. Append `?squash=true` for one commit. A dirty or mismatched destination returns 409. The baseline accepts a bodyless request on success and simulates merges for dry runs. [Preview builds](preview.md#api-extensions) reject dry merges and can require a checkpoint and revision. |

## Launch fields

| Field | Default and interpretation |
| --- | --- |
| `goal` | Required nonblank text. |
| `repo_path` | Defaults to `.` on the server. Tilde expands under the server account. Prefer an absolute path. |
| `profile` | Saved profile ID. Omit or use null for `default_profile`. |
| `simulate` | Defaults to false. Explicitly use true for practice. |
| `require_approval` | Omit or use null for the policy default. Live commands can force approval. |
| `steering` | Optional boolean, off by default. Enables in-turn messages on live Codex worker tasks. Planning and meetings remain on their existing transports. |
| `reserve_pct` | Integer 0–90, default 0. Require remaining quota above this percentage before each live turn. A child discussion inherits at least this threshold. |
| `simulate_quota_pause` | Defaults to false. Set true with `simulate: true` and `require_approval: false` for a pause exercise. |

## Review and retry outcomes

Live read-only project workers start their final response with a single JSON line, either `{"review":"complete"}` or `{"review":"blocked"}`, followed by a report. Studio removes the header from valid reports. Completion means the requested inspection was performed and may include findings that need work. Planning, discussions and simulations use their existing formats.

A blocked outcome, invalid header or missing report produces `step_blocked`. The step and run end in `BLOCKED`. Studio preserves the response for inspection, stops scheduling dependent tasks and prevents merging. A provider denial or transport error still follows the existing failure path.

Verification repairs emit `step_retry` when effort stays the same and `effort_escalated` only when it increases. Both events include `from_effort`, `to_effort` and `next_attempt`. For runs recorded before this change, compare the two effort fields.

## Approve a plan

While the run is `AWAITING_APPROVAL`, read `run.steps` in returned order. Review each pending task. For a live plan, collect the non-null commands of pending steps in that order, preserving duplicates. Have the operator review the planned commands. Each execution needs separate approval after the edits. For a [project runner](configuration.md#trusted-project-runners), send the entire returned `verify_cmd` string, including the JSON argument list after `studio-test`. The alias alone cannot approve a command.

For the [example plan](runs.md#read-the-plan), an operator raising the writer to high effort and permitting one host command would submit

```json
{
  "effort_overrides": {"t1": "high"},
  "approved_commands": ["pytest -q"]
}
```

Use either `task_id` or the full step `id` per override. Supplying both for the same task is invalid. An empty object preserves all efforts. Unsupported efforts, unknown tasks or a mismatched command list fail approval. There is no separate retry endpoint. The dashboard creates a new run.

Optional `role_overrides` maps task IDs to worker role IDs in the saved team. For example, `{"role_overrides":{"t1":"core_logic"}}` requests the worker’s saved provider, model, effort and escalation policy for task t1. Only unstarted tasks can move, and the sandbox must match. Combining role and effort overrides for the same task fails. The existing command approvals remain mandatory.

Optional `auto_replan: true` requests one new plan when verification runs out of retries or trips the repeated-error guard. It defaults to false. A live request can consume planner quota. The original checkout must remain clean at the launch commit and branch. A setup error, denied tool, quota pause or cancellation does not trigger replanning. The failed run remains available and the new plan requires approval.

## Agent Office

The Office uses the dashboard’s authenticated connection. Character settings and notebooks stay in browser storage by role ID. Only text the operator inserts in a submitted message leaves the browser. Replay uses recorded task boundaries and the saved run details. It omits tool arguments, raw output and prompts from the history endpoint. Older runs can lack some boundaries.

A follow-up uses the source run’s repository, simulation flag and saved profile. It starts from the current committed checkout, separate from pending worktree edits. A live follow-up requires `"confirm_live": true`. Messages must have 1 to 4000 characters. Both actions share a summary of the original project goal and source tasks with the new run. The original keeps its own history.

- Send `{"action":"discuss","message":"Which tests cover this?","roles":["planner","implementation"]}` to request read-only replies in order from one to eight distinct team members. Replies are stored in the new run. Later participants receive bounded excerpts of successful replies as untrusted data. Discussions have no host verification or merge action.
- Send `{"action":"replan","message":"Split the migration into smaller tasks."}` on a project run to ask its planner for a fresh plan. Execution requires approval.

Discussions accept `rounds` (1 or 2, at most eight planned turns) and `reserve_pct` (integer 0–90, default 0). Replans accept `strategy` (`adapt`, `split` or `review`). See [Agent Office collaboration](collaboration.md) for quota behavior, provider references and sharing rules.

Task controls require the full step ID and current role. Send `{"step_id":"r:t1","role":"research","action":"message","message":"Explain the risk"}`. Other actions are `hold`, `release`, `withdraw` with `message_id`, and `assign` with a target role in `target`. Live messages and assignments require `confirm_live: true`. Read `steps[].held`, `steps[].mail` and `receipts` from the run.

For in-turn updates, wait until the running step exposes a nonempty `steer_token` in the latest run details or WebSocket state. Submit `action` = `steer` with the current `role`, full `step_id`, `message`, `confirm_live` = true and `turn_token` copied from that step's `steer_token`. The token is single-use. A stale request returns 409. A successful HTTP response means Studio submitted the update. Inspect `mail` for the outcome. Never automatically retry an unconfirmed delivery.

A Codex quota report separates successful parsing (`ok`) from ChatGPT authentication (`chatgpt`), included usage authorization (`included`) and a possible dispatch block (`blocked`). Percentages may remain visible while dispatch is blocked. A task with `waiting_provider` is waiting for the provider slot before its own fresh check.

A memory body looks like `{"scope":"role","role":"research","category":"lesson","text":"Check the fixture versions."}`. For `project` or `personal` scope omit the role. Categories are `preference`, `fact`, `lesson` and `decision`. Text is limited to 2000 characters.

## Verify a checkpoint

When a live run reaches `AWAITING_VERIFICATION`, fetch `GET /api/runs/{id}/diff`. Inspect the patch, warnings and exact command. The diff ends at the requested commit. Only after operator approval, send the returned `verification` object directly as JSON to `POST /api/runs/{id}/verify`. Include all four fields, `request_id`, `step_id`, `sha` and `command`. Never automatically approve the latest request. A repair requires a fresh review even if the command is unchanged. Use the cancel endpoint to decline.

## WebSocket

Connect to `ws://127.0.0.1:8765/ws` from Studio with Origin `http://127.0.0.1:8765`. Offer two WebSocket subprotocols in order, `["studio", token]`, where `token` is the same launch token used for HTTP. The server selects only `studio` and sends JSON messages to connected clients. Filter by run ID. A text `ping` receives a plain text `pong`.

| Message `type` | Data |
| --- | --- |
| `hello` | `runs` with up to 15 recent summaries and any older active runs |
| `run_state` | Updated `run` object |
| `event` | `event` with `id`, `run_id`, nullable `step_id`, `kind`, `payload` and UTC `created_at` |
| `quota_update` | `quotas` with report success, error and bucket data. Sent after a quota POST and every 30 seconds while connected. Periodic checks bypass the cache and do not store snapshots. |
| `config_updated` | Saved `config` and `yaml` |
| `run_deleted` | `run_id` to remove from local history |

Typical event kinds include `worktree_ready`, `plan_generated`, `plan_approved`, `step_dispatched`, `worker_init`, `verification_requested`, `verification_approved`, `verification_result`, `file_warning`, `paused_quota`, `run_resumed` and `run_error`. After reconnecting, fetch run details and deduplicate by event ID. The socket does not replay all events. A timeline can include older attempt boundaries beyond the event window.

## Handling errors

Read the JSON `detail` field. HTTP 400 usually means an invalid action or input, 401 a missing or expired token, 403 a disallowed header or immutable setting, 404 a missing resource, 409 a conflict and 422 request validation failure. Refresh the run or configuration before resubmitting a conflicting request. Execution failures after a successful launch appear in `run.error`, step status, `pause_reason` and events.
