# Orchestrator Studio — Cross-Subscription Local Coding Orchestrator

A local, loopback-only (`127.0.0.1`) Python FastAPI + WebSocket orchestrator that coordinates **Google Antigravity CLI (`agy`)** and **OpenAI Codex CLI (`codex`)** using your existing consumer subscriptions—with **strict model & reasoning-effort pinning**, **warm prompt-cache workers**, **peer Git worktree isolation**, and **durable SQLite WAL pause-and-resume on quota limits**.

## Architecture Highlights

* **Option A Transports:**
  * **Antigravity (`agy >= 1.5.28`):** Persistent `agy --input-format stream-json --output-format stream-json` workers, explicit `--conversation <id>` resumption, fail-closed completion checks, and `agy usage --json` quota probes.
  * **OpenAI Codex (`codex >= 0.177.4`):** Level-1 pinned `codex exec --json` & `codex exec ... resume <thread_id>` workers (`gpt-6.3-astra` with `low|medium|high|xhigh|max` effort), plus `codex app-server --listen stdio://` (`account/rateLimits/read`) quota probes.
* **Strict Pinning (Zero Architecture Compromise):** Never downgrades reasoning effort or swaps models when credits run low. Instead, checkpoints dirty files as a WIP commit inside an isolated peer Git worktree, parks the blocked provider's step in `PAUSED_QUOTA`, runs any independent DAG steps assigned to the other provider, and resumes cleanly once live quota probes verify refresh.
* **Loopback-Only Security:** Bound strictly to `127.0.0.1` with `Host` and WebSocket `Origin` checks, zero-overage preflight enforcement, and stripped API-key worker environments.

## Quickstart

### 1. Authenticate Both CLIs (Consumer Subscriptions)
```bash
agy login
codex login
```

Disable Google AI credit overages in both files so automated loops stop cleanly at your plan quota:
* `~/.gemini/config/config.json` -> `{"useAiCredits": false}`
* `~/.gemini/antigravity-cli/settings.json` -> `{"useG1Credits": false}`

### 2. Verify Your Environment
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

python verify_env.py --probe-quota
```

### 3. Run Unit Tests
```bash
pytest -q
```

### 4. Launch Orchestrator Studio
```bash
./run.sh
# or directly:
uvicorn backend.main:app --host 127.0.0.1 --port 8765
```
Open **http://127.0.0.1:8765** in your browser. You can enable **Dry-Run Simulation** in the UI to test the full FastAPI + SQLite WAL + WebSocket + Escalation + Quota Pause/Resume flow without touching any repository or spending subscription quota.

## Operational Hygiene

Both CLIs retain session transcripts indefinitely on disk:
```bash
# Clean Antigravity sessions older than 30 days
agy conversations clean --older-than 30d --yes

# Check Codex log directory size periodically
du -sh ~/.codex/log/ ~/.codex/sessions/
```

## Running and resuming tasks

Use Python 3.11 or newer. The local API permits changes to roles and policy. Edit provider and server settings in the YAML file and restart the server to apply them.

Live plans may request `pytest`, `pytest -q`, `python3 -m pytest`, `npm test`, or `cargo test`. Each command requires approval even when plan approval is disabled. Approval covers retries of that step. These commands run repository code directly on the host, so only approve them for trusted repositories. API clients must include the ordered list of commands in `approved_commands` when approving a plan. A null command skips the test runner.

Planning and execution both pause when quota is exhausted or cannot be confirmed. The default `wait_and_resume` policy checks again after the reset and buffer. Select `checkpoint_and_pause` for manual resumption. After a crash, review runs marked `RECOVERED` and use **Verify Quota & Resume**. Older runs without a recorded command approval cannot execute host tests and must be replanned.

Independent read-only tasks from different providers can run together when neither requests a host test. Tasks that write files or run tests share the run's Git worktree and execute one at a time.
