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
| `GET /api/runs` | `runs` contains up to 30 newest summaries in creation order, newest first. |
| `POST /api/runs` | Create a run and return `{"run": ...}`. See launch fields below. |
| `GET /api/runs/{id}` | `run` with steps, sessions and timeline, plus the latest 300 `events` in ascending order. |
| `PATCH /api/runs/{id}` | Send `{"name":"Parser review"}`. Returns the updated run. |
| `DELETE /api/runs/{id}` | Delete terminal history. Returns `{"ok":true}`. Git artifacts remain. |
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
| `simulate_quota_pause` | Defaults to false. Set true with `simulate: true` and `require_approval: false` for a pause exercise. |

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

## Verify a checkpoint

When a live run reaches `AWAITING_VERIFICATION`, fetch `GET /api/runs/{id}/diff`. Inspect the patch, warnings and exact command. The diff ends at the requested commit. Only after operator approval, send the returned `verification` object directly as JSON to `POST /api/runs/{id}/verify`. Include all four fields, `request_id`, `step_id`, `sha` and `command`. Never automatically approve the latest request. A repair requires a fresh review even if the command is unchanged. Use the cancel endpoint to decline.

## WebSocket

Connect to `ws://127.0.0.1:8765/ws` from Studio with Origin `http://127.0.0.1:8765`. Offer two WebSocket subprotocols in order, `["studio", token]`, where `token` is the same launch token used for HTTP. The server selects only `studio` and sends JSON messages to connected clients. Filter by run ID. A text `ping` receives a plain text `pong`.

| Message `type` | Data |
| --- | --- |
| `hello` | `runs` with up to 15 recent summaries |
| `run_state` | Updated `run` object |
| `event` | `event` with `id`, `run_id`, nullable `step_id`, `kind`, `payload` and UTC `created_at` |
| `quota_update` | `quotas` with report success, error and bucket data |
| `config_updated` | Saved `config` and `yaml` |
| `run_deleted` | `run_id` to remove from local history |

Typical event kinds include `worktree_ready`, `plan_generated`, `plan_approved`, `step_dispatched`, `worker_init`, `verification_requested`, `verification_approved`, `verification_result`, `file_warning`, `paused_quota`, `run_resumed` and `run_error`. After reconnecting, fetch run details and deduplicate by event ID. The socket does not replay all events. A timeline can include older attempt boundaries beyond the event window.

## Handling errors

Read the JSON `detail` field. HTTP 400 usually means an invalid action or input, 401 a missing or expired token, 403 a disallowed header or immutable setting, 404 a missing resource, 409 a conflict and 422 request validation failure. Refresh the run or configuration before resubmitting a conflicting request. Execution failures after a successful launch appear in `run.error`, step status, `pause_reason` and events.
