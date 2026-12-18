# AGENTS.md — Cross-Subscription Coding Orchestrator Contract

This repository implements a local single-user orchestrator coordinating **Google Antigravity CLI (`agy`)** and **OpenAI Codex CLI (`codex`)** over consumer subscriptions (no pay-as-you-go API keys).

## Non-Negotiable Architecture & Compliance Invariants

1. **Strict Model & Reasoning Pinning:**
   - Never silently swap a role's provider/model or downgrade reasoning effort when quota is low.
   - If a subscription hits a 5-hour or weekly quota wall, transition the step to `PAUSED_QUOTA`, create a Git WIP checkpoint in the task worktree, freeze pending tasks for that provider, and resume cleanly once live quota probes confirm headroom has refreshed.
2. **Zero-Overage & Subscription-Only Isolation:**
   - Every worker subprocess MUST strip `GEMINI_API_KEY`, `OPENAI_API_KEY`, `CODEX_API_KEY`, and `AGY_ADC_AUTH` from its environment and set `AGY_CLI_DISABLE_AUTO_UPDATE=true`.
   - Never extract OAuth tokens or proxy raw completions; always invoke unmodified local `agy` and `codex` binaries.
   - Preflight must verify `"useAiCredits": false` in `~/.gemini/config/config.json` and `"useG1Credits": false` in `~/.gemini/antigravity-cli/settings.json`.
3. **Antigravity (`agy` >= 1.5.28) Transport Rules:**
   - Use resident `--input-format stream-json --output-format stream-json` for multi-turn workers (avoids 2.5x-7.2x cold-cache burn of standalone `agy -p`).
   - Always pass `--add-dir <worktree_path>` and `--disable-slash-commands`.
   - Never use `-c`/`--continue` (collides across parallel tasks); always resume by explicit `--conversation <uuid>`.
   - Never use `--mode plan` for headless planning/review (drafts `plan.md` and stalls); use scoped read-only `--settings` JSON instead.
   - `agy usage --json` must NEVER receive `--print-timeout` (exit 2). Parse JSON as soon as stdout delivers it and reap asynchronously (macOS Clearcut shutdown stall #2425).
   - On exit code `3` with `AGY_ERROR:` containing `RESOURCE_EXHAUSTED`, ignore `"retryable": true` and transition straight to `PAUSED_QUOTA`.
   - Fail-closed completion: verify exit `0`, `result.status == "SUCCESS"`, non-empty `response`/`structured_output`, `finished_reason != "print_timeout"`, and empty `denied_actions`.
4. **OpenAI Codex (`codex` >= 0.177.4) Transport Rules:**
   - Pin `gpt-6.3-astra` and reasoning effort (`low|medium|high|xhigh|max`; never `none`) at level-1 CLI flag precedence (`-m` and `-c 'model_reasoning_effort="..."'`) so checked-in `.codex/config.toml` cannot override them.
   - Place `-C`, `-s`, `--json`, `-m`, and `-c` BEFORE `resume <thread_id>`. Never use `--last`.
   - Read real unified diffs from Git in the worktree (`codex exec` strips diffs from `file_change`).
   - Query quotas via `codex app-server --listen stdio://` (`initialize` -> `initialized` -> `account/rateLimits/read`), omitting `"jsonrpc": "2.0"` and keeping `stdin` open until the response arrives. Classify windows by `windowDurationMins` (`300` = 5h, `10080` = weekly).
5. **Process, Durability, and Security Hygiene:**
   - Use 16 MiB `StreamReader` limit + `iter_ndjson_safe`, `start_new_session=True`, and `os.killpg` teardown.
   - Persist `conversation_id` / `thread_id` in SQLite WAL (`synchronous=FULL`, `BEGIN IMMEDIATE`) on the very first stream event.
   - Bind FastAPI strictly to `127.0.0.1` with `Host` and WebSocket `Origin` validation.

## Verification Command
```bash
pytest -q
```
