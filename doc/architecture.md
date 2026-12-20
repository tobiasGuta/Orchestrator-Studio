# Architecture and development

[Handbook](README.md) · [API contract](api.md) · [Repository rules](../AGENTS.md)

Studio runs a FastAPI application, an asynchronous scheduler and a SQLite state store in one local process. The browser renders state and sends actions. The backend owns scheduling, worker processes and Git operations. The native CLIs handle provider authentication and model access.

```mermaid
flowchart TD
    UI[Dashboard] -->|HTTP actions| API[FastAPI]
    API -->|WebSocket updates| UI
    API --> Engine[Run engine]
    Engine --> DB[(SQLite WAL)]
    Engine --> Quota[Quota monitor]
    Engine --> Workers[CLI adapters]
    Engine --> Git[Worktree and verification]
    Workers --> Agy[Antigravity]
    Workers --> Codex[Codex]
    Quota --> Agy
    Quota --> Codex
    Agy --> WT[Run worktree]
    Codex --> WT
    Git --> WT
```

## Trace a run

1. [backend/main.py](../backend/main.py) loads [configuration](../backend/config.py), opens the database, runs [preflight](../verify_env.py) and discovers models. Startup reconciles interrupted work and starts the quota wake loop. [ui/index.html](../ui/index.html) loads the dashboard and subscribes to `/ws`.
2. [backend/engine.py](../backend/engine.py) creates a run ID and stores a profile snapshot before scheduling background planning. A live run resolves the repository root and stores the launch branch in `base_branch` and the original commit in `base_sha`.
3. [backend/worktree.py](../backend/worktree.py) creates `orch/<run-id>` at that commit in `<repo-parent>/.orch-worktrees/<repo-name>-<run-id>`. All steps in that run share the checkout. Git objects and repository settings can be shared with the original. A linked worktree isolates working files, but it is not a VM.
4. The read-only planner receives the goal, role instructions, enabled worker roster and a temporary copy of [plan.schema.json](../plan.schema.json) with allowed role IDs. [runners.py](../backend/runners.py) adds a project-specific verification option when a trusted mapping exists. The planner can select the alias but cannot supply arguments. JSON Schema validation and a topological sort reject invalid assignments and dependency graphs. Studio saves the plan and pending tasks together.
5. The approval transaction saves effort overrides and a per-step command map in the `plan_approved` event. The engine checks the recorded command before live dispatch and again before running it. The run advances automatically only when no approval is needed.
6. The scheduler selects tasks whose dependencies have all succeeded. It can dispatch one ready read-only task per provider concurrently when neither runs a host command. Writes and host checks execute exclusively within the run. A per-run lock serializes Git checkpoints.
7. Each step checks quota, restores its explicit session if available, adds bounded structured reports from successful direct dependencies, dispatches the pinned worker and records usage. Successful work passes through the verification gate. Failures can trigger a bounded repair, overload delay, quota pause or terminal error. The engine broadcasts state and records events.
8. After a successful task or quota pause, a dirty worktree is staged with `git add -A` and committed with a local Orchestrator WIP identity and `--no-verify`. A clean tree reuses HEAD. Keep secrets and generated files out of the worktree. The recorded `wip_commit_sha` can identify either a partial or a completed checkpoint.
9. The operator inspects results and requests a merge separately. See [merge behavior](runs.md#decide-whether-to-merge) and [additional acceptance rules](preview.md).

## Run and step states

Run status summarizes the graph. The database validates transitions for each live planner or worker step. The allowed step transitions are in [backend/db.py](../backend/db.py).

| Level | Normal progression | Exceptions |
| --- | --- | --- |
| Run | `QUEUED → PLANNING → AWAITING_APPROVAL → RUNNING → SUCCEEDED` | Approval can be skipped. Runs can pause in `PAUSED_QUOTA`, return as `RECOVERED` after restart or end in `FAILED`. |
| Worker step | `AWAITING_APPROVAL → QUEUED → PREFLIGHT → RUNNING → VERIFICATION_GATE → SUCCEEDED` | Steps can start queued. `OVERLOAD_BACKOFF`, `PAUSED_QUOTA` and `CRASH_RECOVERY` can return to preflight. Repairs re-enter preflight. `FAILED` is terminal. |

Planning can pause before any worker tasks exist. The scheduler holds pending work on a paused provider in that run. Once nothing else is ready, a remaining pause takes precedence over a failure in the aggregate status. A failed dependency does not authorize downstream tasks.

## Knowledge and revisions

[knowledge.py](../backend/knowledge.py) validates worker reports, labels fallback text and budgets the serialized evidence. The successful transition and report write share a transaction. [revisions.py](../backend/revisions.py) validates remaining work against the existing DAG schema, launch roles, completed work and required checks. It binds approval to the exact plan and execution snapshot.

[adaptive.py](../backend/adaptive.py) handles the run-wide pause, planner authorization, history and activation. The scheduler waits for current readers, checks Git and stops before invoking a planner. A context-local guard checks the barrier before a process starts and before a resident CLI receives another turn. Planning uses the existing worker path. No SQLite write transaction spans a CLI turn or Git operation.

A per-run decision lock serializes conflicting actions. A revision activates in the same transaction that retires incomplete work and writes new command approvals. Preserved steps keep their IDs and reports. The [state diagram and recovery rules](adaptive.md#when-the-plan-stops-making-sense) apply even when initial approval was optional.

## Agent Office presentation

The optional [Agent Office](agent-office.md) tab uses the dashboard's selected run, history, quota reports and one WebSocket per Studio tab. [Navigation](../ui/assets/office/navigation.js) loads the ES modules on demand. The existing [adaptive panel](../ui/assets/adaptive.js) shares the results of its selected-run detail read. The [adapter](../ui/assets/office/adapter.js) groups assignments by role ID, matches receipts by step ID and compares dispatch attempts for one-shot effects. A fresh view takes a baseline without replay. See [run display fields](api.md#run-display-fields) for the additive API contract.

The renderer receives cosmetic data, presentation states and bounded effects. A* paths, local animation time, the ambient sound synthesizer and the canvas have no execution callbacks. The office stores appearance by role in browser local storage and remembers its run ID in tab session storage. Dashboard navigation releases the active scene. The existing scheduler, approvals, revision checks, provider adapters and Git code remain the only execution path.

## Provider adapters

The [common adapter types](../backend/adapters/base.py) describe worker outcomes, usage and the event and session callbacks. Worker settings come from the snapshot and the approved step. Model substitution and automatic effort reduction are invalid.

### Antigravity

[antigravity.py](../backend/adapters/antigravity.py) uses resident `--input-format stream-json --output-format stream-json` workers. The command includes `--model`, the applicable `--effort`, `--add-dir` for the worktree, `--disable-slash-commands`, scoped `--settings` and a log file. Structured planning adds `--json-schema`. Read-only settings restrict tool permissions. Headless planning avoids `--mode plan`.

A worker can stay resident for another turn at the same run, step, model, effort and sandbox. A replacement resumes via `--conversation <uuid>`. Never use implicit continuation. A successful step requires a successful result, nonempty response or structured output, no timeout or denied actions and a confirmed zero exit. Exit 3 with `AGY_ERROR:` containing `RESOURCE_EXHAUSTED` takes the quota path even if marked retryable.

### Codex

[codex.py](../backend/adapters/codex.py) builds `codex exec` with `-C`, `-s`, `--json`, `-m gpt-6.3-astra` and `-c 'model_reasoning_effort="high"'` for a high-effort role. All overrides and any `--output-schema` precede `resume <thread_id>`. The final `-` reads the prompt from stdin. No global last-thread selection is used.

The adapter checks exit status and turn completion. It parses the final agent message for structured planning. A normal turn without an agent message needs a demonstrated change in the worktree fingerprint. The fingerprint bounds untracked inspection at 512 entries and 16 MiB. Codex file events can lack patch text. The Diff view reads Git directly and previews at most 32 untracked entries within a 2 MiB budget.

### Quota probes

[quota.py](../backend/quota.py) serializes probes per provider and caches successful reports with buckets. Failed probes invalidate cached data. Live preflight and pause recovery force fresh probes.

- Antigravity runs `agy usage --json` without `--print-timeout`. The reader accepts the first complete JSON object and reaps the subprocess asynchronously. It selects the Gemini pool or the Claude and GPT pool by model slug. A Unix epoch reset sentinel means unknown.
- Codex uses `codex app-server --listen stdio://`. The client sends `initialize`, waits for the response, sends `initialized` and calls `account/rateLimits/read`. It omits the JSON-RPC version member and keeps stdin open until the response. `windowDurationMins` identifies five hours (300) and weekly (10080), independently of primary or secondary ordering.

## Process boundaries

[proc.py](../backend/proc.py) uses a 16 MiB stream limit. `iter_ndjson_safe` drains oversized records and emits a warning. Stderr drains concurrently. POSIX workers start in new sessions and teardown signals the process group with `os.killpg`. Startup orphan cleanup checks process identity and worktree through `/proc` where available. Avoid assuming every descendant was found after a crash.

The subprocess environment removes `GEMINI_API_KEY`, `OPENAI_API_KEY`, `CODEX_API_KEY` and `AGY_ADC_AUTH`, and sets `AGY_CLI_DISABLE_AUTO_UPDATE=true`. Other inherited variables can remain accessible. Studio does not extract OAuth tokens or proxy completions. Live provider prompts can include code and previous command output. Treat approved host checks as execution of trusted local code.

## Persistence

[StateDB](../backend/db.py) opens `data/orchestrator.sqlite3` with WAL, `synchronous=FULL` and `BEGIN IMMEDIATE` for write transactions. The session callback records the external conversation or thread ID as soon as the stream supplies it. Stored identifiers support resumption across process exits.

| Storage | Contents |
| --- | --- |
| `runs`, `run_profiles` | Goal, status, repository paths, Git references, approval preference and profile snapshot |
| `steps`, `worker_sessions` | Task graph, settings, retry counters, outputs, usage, external session ID and process information |
| `plan_revisions` | Versioned proposals, parent references, approval bindings, decisions and timestamps. `runs.adaptive_json` stores the active version and pause state. `steps` stores handoffs and source references. |
| `events`, `quota_snapshots` | Event history, command approval records and sampled quota buckets |
| `data/worker_logs/`, `data/agy-models.json` | Antigravity logs and locally discovered model options |
| Git and CLI data directories | Actual work, checkpoints and provider-managed session history |

The WebSocket is a notification channel. Re-read durable state after disconnects. See [backup and recovery](operations.md).

## Verification

From the Studio root in the [virtual environment](setup.md), run

```bash
pytest -q
```

The [Agent Office projection tests](../tests/office.mjs) use a local Node.js installation. To include browser tests, set `STUDIO_TEST_CHROME` to a local Chrome or Chromium executable. The [acceptance report](V1-ACCEPTANCE-REPORT.md) lists the exact test commands, fixture coverage and measurements.

[Core tests](../tests/test_core.py) cover configuration, provider parsing, SQLite, Git and HTTP behavior. [Safety tests](../tests/test_safety.py) exercise plan validation, subprocess handling, model pinning, approval, quota scheduling, concurrency and recovery. Tests use temporary workspaces and simulated provider responses. They cannot confirm live CLI compatibility or available subscription quota. Use [preflight](setup.md#check-readiness) for local readiness and [dry runs](runs.md#practice-without-a-live-worker) to inspect the UI.
