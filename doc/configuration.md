# Configuration reference

[Handbook](README.md) · [Running a project](runs.md) · [API](api.md)

The server reads [orchestrator.yaml](../orchestrator.yaml) at the Studio root. Use **Role settings** to change the team. **Apply changes** edits a draft. **Save** writes the configuration for all profiles. **Discard** drops unsaved changes. Save or discard before launching. A YAML save rewrites formatting and can remove comments. Avoid simultaneous edits from another tab or text editor.

## Build a profile

The bundled `default` and `coding` profiles share `planner` (Antigravity, `gemini-4-neon`, high) and `security_review` (Codex, high). Both roles are read-only. Coding also includes `implementation` (Codex, medium with high available for repair).

1. Use **+ Role** or duplicate a role. Set the sandbox explicitly. Use a concise description to tell the planner when to assign this worker. Put working instructions, boundaries and reporting requirements in **Instructions**. **Role guide** offers templates.
2. Use **+ Profile** or **Edit profile**. Choose one enabled read-only planner and at least one distinct enabled worker. Assign a `workspace-write` worker if the team must edit files. A worker can be disabled while still assigned. Disabled workers are excluded from new plans.
3. Select the default for new runs if desired. Check shared assignments before saving. Editing a shared role affects all profiles referencing its ID. Duplicate the role and assign the copy to isolate changes.
4. Save, then [simulate](runs.md#practice-without-a-live-worker) the profile. Existing runs keep their saved roles, pins and instructions on resume. Global policy settings can still change. **Retry** takes a new snapshot.

Here is a complete minimal single-provider configuration for read-only work. It uses built-in server, policy and provider defaults. Replacing the file with this example would replace your team. To preserve existing teams, add individual entries under the existing `roles` and `profiles` keys.

```yaml
version: 1
default_profile: inspection
profiles:
  inspection:
    name: Inspection
    planner: plan_work
    workers: [inspect]
roles:
  plan_work:
    name: Planner
    provider: openai
    model: gpt-6.3-astra
    effort: medium
    sandbox: read-only
    instructions: Plan inspection only. Set verify_cmd to null.
  inspect:
    name: Compatibility review
    description: Look for changes to the public interface.
    instructions: Cite file paths and explain how a caller would be affected.
    provider: openai
    model: gpt-6.3-astra
    effort: high
    sandbox: read-only
```

For two providers, see [examples/hybrid.yaml](../examples/hybrid.yaml). Validate a candidate file from the project root without launching workers.

```bash
python -c 'from pathlib import Path; from backend.config import load_config; print(load_config(Path("examples/hybrid.yaml")).default_profile)'
```

## Fields and constraints

| Field | Rules |
| --- | --- |
| `version` | Defaults to 1. Keep the shipped value. |
| `default_profile` | Existing profile ID. Defaults to `default` when omitted. |
| `roles`, `profiles` | Maps keyed by IDs matching `[a-z][a-z0-9_-]{0,63}`. |
| Profile `name`, `planner`, `workers` | Name of 1–64 characters, one planner ID and an ordered list of unique worker IDs. No overlap with the planner. |
| Role `name`, `description`, `instructions` | Optional strings up to 64, 500 and 8,000 characters respectively. The planner sees worker names, descriptions and sandboxes. |
| `enabled` | Defaults to true. A disabled role cannot plan. |
| `sandbox` | `read-only` or `workspace-write`. Omitting this field defaults to **read-only**, including in YAML and API requests. Explicitly set `workspace-write` for writers. |
| `provider`, `model`, `effort` | Required compatible combination. Use `antigravity` or `openai`. |
| `escalate_to` | Optional list of supported, strictly increasing efforts above the starting effort. Default `[]`. |

Legacy files without `profiles` can use a role named `planner`. Studio builds a default profile with the other roles as workers. For structured reviewers, evidence scopes and conditional saves, see [preview configuration](preview.md#roles-and-configuration).

## Providers and models

Both provider blocks accept `binary`, `min_version`, `transport`, `keep_session_warm` (default true) and `quota_cache_ttl_sec` (60 seconds, range 10–600). Configure executable names or paths to the original CLIs. Keep the minimums and transports below.

| Provider | Binary | Minimum | Transport | Pinning |
| --- | --- | --- | --- | --- |
| `antigravity` | `agy` | 1.5.28 | `stream-json` | Choose a model and one of its catalog efforts. `default` omits the effort flag for models that expose only that option. |
| `openai` | `codex` | 0.177.4 | `exec-json` | Only `gpt-6.3-astra` with `low`, `medium`, `high`, `xhigh` or `max`. |

Keep Antigravity's `enable_sandbox: true` and required `enforce_no_overage_credits: true`. Warm Antigravity sessions can serve repair turns with the same settings. Codex launches a process per turn and resumes by thread ID even with the warm setting enabled.

On startup and health recheck, Studio runs `agy models`, separates model names from effort suffixes and caches discovered combinations in `data/agy-models.json`. The health response lists `provider_models` and `model_catalog`. Cached and built-in entries help restore pins offline. Confirm current availability with the provider before live use.

## Trusted project runners

Use a project runner when the built-in commands would select the wrong interpreter or test tool. In the home directory of the account running Studio, create `~/.config/orchestrator-studio/runners.json`. Keep this operator-owned file outside the projects you run. The keys are absolute, resolved Git roots of the **original checkouts**. Each value is one argument list.

```json
{
  "/home/alex/parser": ["/home/alex/parser/.venv/bin/python", "-m", "pytest", "-q"],
  "/home/alex/service": ["/usr/local/go/bin/go", "test", "./..."],
  "/home/alex/library": ["/usr/bin/mvn", "test"]
}
```

1. Replace the paths with your own. Use an absolute executable and 1–64 nonempty printable strings in total. The JSON-encoded list must fit in 4,096 characters. Studio runs these arguments directly without shell expansion. It ignores runner files in the project and worktree.
2. Ask the planner to use `studio-test` for verification. This alias is available only for an exact project match. The built-in commands remain available. A dry run uses synthetic checks.
3. At approval, inspect the expanded argument list. Studio binds approval to that list and checks the mapping again before each host invocation. Changing or removing the mapping invalidates that command. Replan and approve again.
4. Inspect **Verification**. The command runs in the peer worktree with the same timeout and repair budget as built-in checks. A nonzero result can trigger another attempt at the next configured effort.

The Python example selects the existing environment's interpreter without activating it or installing packages. Make sure imports and editable installs actually exercise the peer checkout. Use tools you control. Approval covers argument text, not the contents of executables or test scripts. Host commands can run arbitrary project code. Never put credentials in arguments, which appear in history and output.

## Policy

| Key under `policy` | Default | Meaning |
| --- | --- | --- |
| `require_plan_approval` | true | Default if a launch omits its preference. Live host commands always require approval. |
| `allow_model_fallback`, `allow_effort_downgrade` | false | Both must stay false. Validation rejects true. |
| `on_quota_exhausted` | `wait_and_resume` | Use `checkpoint_and_pause` for manual resume. |
| `quota_resume_buffer_sec` | 90 | Wait 15–600 extra seconds after the estimated reset. |
| `max_replans` | 2 | 0–5 operator-authorized revision passes per run, captured at launch. Zero stops at the first discovery. Failed and rejected passes count. See [revision limits](adaptive.md#revision-rules-and-limits). |
| `max_retries_per_task` | 2 | 0–5 repair attempts beyond the initial attempt. |
| `max_consecutive_same_error` | 2 | Stop after 1–5 identical consecutive verification failures. |
| `max_overload_retries` | 3 | Separate retry budget of 0–6 for transient capacity errors. |
| `turn_timeout_sec` | 900 | 30–7,200 seconds per provider turn. Host checks have a separate timeout. |

For example, with `effort: medium` and `escalate_to: [high, xhigh]`, two different test failures can lead to high and then xhigh. Two identical failures stop the default loop before the third attempt. If no higher level remains, an allowed retry uses the current effort. Quota exhaustion never selects another model or lowers effort.

## Server

Use `server.host: 127.0.0.1` and port `8765`. The bundled launcher binds to loopback and uses `server.port`. A legacy all-interfaces value in YAML cannot broaden that binding. If changing the port, align the Uvicorn command, `server.port`, `allowed_hosts` (host and port) and `allowed_origins` (HTTP scheme, host and port). Keep the lists restricted to local addresses. Restart after manual YAML edits. The API accepts changes to roles, profiles, default profile and policy. Server, provider and version changes require a file edit and restart.
