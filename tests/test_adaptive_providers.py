"""Captured-format CLI frames with synthetic text, real local subprocesses, no credentials."""

import asyncio
import json
import sys
from unittest.mock import AsyncMock

import pytest
from test_adaptive import discovery
from test_safety import hybrid_config

from backend.adapters import antigravity, codex
from backend.proc import spawn_cli_worker

pytest_plugins = ["test_safety"]


@pytest.mark.parametrize("module", [antigravity, codex])
@pytest.mark.parametrize(
    "mode,expected",
    [
        ("structured", "SUCCESS"),
        ("legacy", "SUCCESS"),
        ("malformed", "SUCCESS"),
        ("request", "SUCCESS"),
        ("interrupted", "HARD_ERROR"),
        ("exit", "HARD_ERROR"),
        ("denied", "HARD_ERROR"),
        ("quota", "QUOTA_EXHAUSTED"),
        ("timeout", "OVERLOAD"),
    ],
)
def test_worker_frames(module, mode, expected, repo, tmp_path, monkeypatch):
    agy = module == antigravity
    payload = {"schema_version": 1, "summary": "Compatibility discovery"}
    if mode == "request":
        payload = discovery({"id": "r:t1", "dispatch_count": 1, "task_id": "t1"})
    content = {"legacy": "Keep compatibility", "malformed": '{"schema_version":'}.get(
        mode, json.dumps(payload)
    )
    sid = "00112233-4455-6677-8899-aabbccddeeff"
    if agy:
        monkeypatch.setattr(antigravity, "check_antigravity_zero_overage", lambda: (True, []))
        frames = [{"event": "init", "conversation_id": sid}]
        if mode != "interrupted":
            result = {"status": "SUCCESS", "response": content}
            if mode == "denied":
                result["denied_actions"] = [{"command": "write"}]
            if mode == "structured":
                result = {"status": "SUCCESS", "structured_output": payload}
            frames.append({"event": "result", "result": result})
    else:
        frames = [
            {"type": "thread.started", "thread_id": sid},
            {"type": "turn.started"},
            {"type": "item.completed", "item": {"type": "agent_message", "text": "Earlier progress"}},
            {"type": "item.completed", "item": {"type": "agent_message", "text": content}},
        ]
        if mode in {"denied", "quota"}:
            frames.append(
                {
                    "type": "turn.failed",
                    "error": {"message": "quota exceeded" if mode == "quota" else "permission denied"},
                }
            )
        elif mode != "interrupted":
            frames.append({"type": "turn.completed"})
    script = "import sys,time;sys.stdin.readline();"
    if mode == "timeout":
        script += "time.sleep(30);"
    for frame in frames:
        script += f"print({json.dumps(frame)!r},flush=True);"
    if mode == "quota" and agy:
        script += 'print(\'AGY_ERROR: {"status":"RESOURCE_EXHAUSTED","retryable":true}\',file=sys.stderr);sys.exit(3)'
    elif mode == "exit":
        script += "sys.exit(1)"
    seen = []

    async def spawn(cmd, cwd, env):
        assert not set(env).intersection(
            {"GEMINI_API_KEY", "OPENAI_API_KEY", "CODEX_API_KEY", "AGY_ADC_AUTH"}
        )
        assert env["AGY_CLI_DISABLE_AUTO_UPDATE"] == "true"
        if agy:
            assert cmd[cmd.index("--conversation") + 1] == sid and "--disable-slash-commands" in cmd
        else:
            assert cmd.index("-c") < cmd.index("resume") and cmd[cmd.index("resume") + 1] == sid
        proc = await spawn_cli_worker([sys.executable, "-c", script], cwd, env)
        seen.append(proc)
        return proc

    monkeypatch.setattr(module, "spawn_cli_worker", spawn)

    async def case():
        cfg = hybrid_config()
        if mode == "timeout":
            cfg.policy.turn_timeout_sec = 0.15
        client = antigravity.AntigravityAdapter(cfg, tmp_path) if agy else codex.CodexAdapter(cfg)
        model = "gemini-4-neon" if agy else "gpt-6.3-astra"
        events = AsyncMock()
        session = AsyncMock()
        out = await client.execute_step(
            "r", "r:t1", str(repo), model, "high", "read-only", "Inspect", sid, events, session
        )
        if agy:
            out = await client.finish_step("r", "r:t1", out)
        assert out.status == expected, out
        assert len(seen) == 1 and seen[0].returncode is not None
        if mode != "timeout":
            assert session.await_args.args[0] == sid
        if expected == "SUCCESS":
            assert out.structured_output == (payload if mode in {"structured", "request"} else None)
            if mode in {"structured", "request"}:
                assert content not in str(events.await_args_list)

    asyncio.run(case())
