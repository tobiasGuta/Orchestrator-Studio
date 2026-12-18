import asyncio
import json
import subprocess
import sys
import time
from unittest.mock import AsyncMock

import jsonschema
import pytest

from backend import engine, quota
from backend.adapters import antigravity, codex
from backend.adapters.base import WorkerOutcome, TokenUsage
from backend.config import load_config, get_project_root
from backend.db import StateDB
from backend.proc import spawn_cli_worker
from backend.worktree import get_unified_diff, merge_worktree_to_main


def hybrid_config():
    """Keep multi-provider scenarios independent of the user's editable profile."""
    return load_config(get_project_root() / "examples" / "hybrid.yaml")


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "repo"
    path.mkdir()
    for args in (
        ["init", "-b", "main"],
        ["config", "user.name", "Test"],
        ["config", "user.email", "test@example.com"],
        ["commit", "--allow-empty", "-m", "init"],
    ):
        subprocess.run(["git", *args], cwd=path, check=True, capture_output=True)
    return path


@pytest.fixture
def orch(tmp_path, monkeypatch):
    db = StateDB(tmp_path / "db")
    cfg = hybrid_config()
    monkeypatch.setattr(engine, "get_project_root", lambda: tmp_path)
    (tmp_path / "plan.schema.json").write_bytes((get_project_root() / "plan.schema.json").read_bytes())
    monitor = quota.QuotaMonitor(cfg)
    monitor.get_quota = AsyncMock(return_value=report(0.8))
    obj = engine.OrchestratorEngine(cfg, db, monitor, AsyncMock())
    yield obj
    db.close()


def report(remaining):
    return quota.ProviderQuotaReport(
        "antigravity",
        True,
        time.time(),
        [quota.QuotaBucket("antigravity", "Gemini Models", "g", "weekly", remaining)],
    )


def task(**changes):
    return {
        "id": "t1",
        "title": "task",
        "role": "boilerplate",
        "goal": "goal",
        "verify_cmd": None,
        "depends_on": [],
        "target_files": [],
        **changes,
    }


@pytest.mark.parametrize(
    "tasks",
    [
        [task(), task()],
        [task(depends_on=["t2"])],
        [task(depends_on=["t1"])],
        [task(role="unknown")],
        [task(verify_cmd="pytest -q && echo extra")],
        [task(id="invalid")],
    ],
)
def test_bad_plans(tasks):
    with pytest.raises((ValueError, jsonschema.ValidationError)):
        engine.validate_plan({"summary": "test", "tasks": tasks}, hybrid_config().snapshot()["workers"])


def test_pool_selection():
    rep = report(0.8)
    rep.buckets.append(quota.QuotaBucket("antigravity", "Gemini Models", "off", "5h", 0, True))
    assert rep.effective_headroom_for_model("gemini")[0] == 0.8
    assert rep.effective_headroom_for_model("claude")[0] == 0
    rep.ok = False
    assert rep.effective_headroom_for_model("gemini")[0] == 0


def test_planner_pause_resume_and_approval(orch, repo):
    async def run():
        plan = {
            "summary": "plan",
            "tasks": [task(verify_cmd="pytest -q"), task(id="t2", role="core_logic")],
        }

        async def planner(*args, **kwargs):
            if not kwargs["resume_conversation_id"]:
                await args[7]("session", None, None)
                return WorkerOutcome("QUOTA_EXHAUSTED", usage=TokenUsage(input_tokens=3))
            assert kwargs["resume_conversation_id"] == "session"
            return WorkerOutcome("SUCCESS", structured_output=plan, usage=TokenUsage(input_tokens=7))

        orch.agy.run_structured_plan = AsyncMock(side_effect=planner)
        rid = (await orch.launch_run(str(repo), "goal", require_approval=False))["id"]
        await orch._run_tasks[rid]
        first = orch.db.get_run(rid)
        assert first["status"] == "PAUSED_QUOTA", first
        assert first["wip_commit_sha"] == first["base_sha"]
        orch.quota.get_quota.return_value = quota.ProviderQuotaReport("antigravity", False, time.time())
        assert (await orch.resume_run(rid))["status"] == "PAUSED_QUOTA"
        orch.quota.get_quota.return_value = report(0.7)
        await orch.resume_run(rid)
        await orch._run_tasks[rid]
        current = orch.db.get_run(rid)
        assert current["status"] == "AWAITING_APPROVAL", current
        assert current["worktree_path"] == first["worktree_path"]
        assert current["steps"][0]["token_usage"]["input_tokens"] == 10
        assert current["steps"][0]["attempt"] == 1
        with pytest.raises(ValueError):
            await orch.approve_run(rid)
        with pytest.raises(ValueError):
            await orch.approve_run(rid, {"t1": "high", "t2": "none"}, ["pytest -q"])
        assert orch.db.get_step(rid + ":t1")["status"] == "AWAITING_APPROVAL"
        orch._run_live_worker = AsyncMock(side_effect=RuntimeError("failed worker"))
        await orch.approve_run(rid, approved_commands=["pytest -q"])
        await orch._run_tasks[rid]
        assert orch.db.get_run(rid)["error"] == "failed worker"

    asyncio.run(run())


def fake_cli(monkeypatch, module, source):
    async def spawn(cmd, cwd, env):
        assert "OPENAI_API_KEY" not in env
        return await spawn_cli_worker([sys.executable, "-c", source], cwd, env)

    monkeypatch.setattr(module, "spawn_cli_worker", spawn)


@pytest.mark.parametrize(
    ("result", "status"),
    [
        ({"status": "SUCCESS", "denied_actions": ["blocked"]}, "HARD_ERROR"),
        ({"status": "SUCCESS", "finished_reason": "print_timeout"}, "OVERLOAD"),
        ({"status": "ERROR", "error": "RESOURCE_EXHAUSTED"}, "QUOTA_EXHAUSTED"),
        ({"status": "UNAVAILABLE"}, "OVERLOAD"),
        ({"status": "SUCCESS"}, "SUCCESS"),
    ],
)
def test_planner_stream(monkeypatch, tmp_path, result, status):
    monkeypatch.setattr(antigravity, "check_antigravity_zero_overage", lambda: (True, []))
    frame = json.dumps(
        {
            "event": "result",
            "result": {"structured_output": {"summary": "plan"}, "conversation_id": "sid", **result},
        }
    )
    fake_cli(monkeypatch, antigravity, f"import sys;sys.stdin.read();print({frame!r})")
    adapter = antigravity.AntigravityAdapter(load_config(), tmp_path)
    session = AsyncMock()
    outcome = asyncio.run(
        adapter.run_structured_plan(
            "r",
            str(tmp_path),
            "gemini-4-neon",
            "high",
            "prompt",
            get_project_root() / "plan.schema.json",
            AsyncMock(),
            session,
        )
    )
    assert outcome.status == status
    assert session.await_args.args[0] == "sid"


def test_runtime_overage_guard(monkeypatch, tmp_path):
    monkeypatch.setattr(antigravity, "check_antigravity_zero_overage", lambda: (False, ["blocked"]))
    spawn = AsyncMock()
    monkeypatch.setattr(antigravity, "spawn_cli_worker", spawn)
    worker = antigravity.AgyResidentWorker(
        "agy", "gemini-4-neon", "high", "read-only", False, str(tmp_path), "log"
    )
    assert asyncio.run(worker.send_turn("prompt", 1, AsyncMock(), AsyncMock())).status == "HARD_ERROR"
    spawn.assert_not_called()


def test_codex_dirty_before_turn(monkeypatch, repo):
    (repo / "new.txt").write_text("existing")
    fake_cli(
        monkeypatch,
        codex,
        "import sys;sys.stdin.read();print('{\u0022type\u0022:\u0022turn.completed\u0022}')",
    )
    adapter = codex.CodexAdapter(load_config())
    result = asyncio.run(
        adapter.execute_step(
            "r",
            "s",
            str(repo),
            "gpt-6.3-astra",
            "high",
            "workspace-write",
            "prompt",
            None,
            AsyncMock(),
            AsyncMock(),
        )
    )
    assert result.status == "HARD_ERROR"
    assert not adapter._active_procs
    assert "+existing" in asyncio.run(get_unified_diff(str(repo), "HEAD"))[1]


def test_probe_drain(monkeypatch):
    fake_cli(
        monkeypatch,
        quota,
        "import sys,time;sys.stderr.write('x'*200000);print('{}',flush=True);time.sleep(10)",
    )

    async def run():
        await asyncio.wait_for(quota.probe_antigravity_quota(timeout_sec=1), 2)
        await asyncio.gather(*quota._reapers)

    asyncio.run(run())


def test_recovery(orch):
    async def run():
        orch.db.create_run("r", ".", "goal", True, False)
        orch._insert_plan_steps("r", [task()], False)
        orch.db.update_run("r", status="RUNNING")
        for state in ("PREFLIGHT", "RUNNING", "OVERLOAD_BACKOFF"):
            orch.db.transition_step("r:t1", state)
        await orch.recover_on_boot()
        assert orch.db.get_run("r")["status"] == "RECOVERED"
        assert orch.db.get_step("r:t1")["status"] == "PREFLIGHT"
        await orch.resume_run("r")
        await orch.cancel_run("r")
        assert orch.db.get_run("r")["status"] == "FAILED"

    asyncio.run(run())


@pytest.mark.parametrize("exit_code,expected", [(0, "SUCCEEDED"), (3, "PAUSED_QUOTA"), (2, "FAILED")])
def test_resident_exit_and_merge(orch, repo, monkeypatch, exit_code, expected):
    async def run():
        monkeypatch.setattr(antigravity, "check_antigravity_zero_overage", lambda: (True, []))
        frames = [
            {"event": "init", "conversation_id": "session"},
            {"event": "result", "result": {"status": "SUCCESS", "response": "done"}},
        ]
        source = f"""import sys
sys.stdin.readline()
print({json.dumps(frames[0])!r},flush=True)
open('added.txt','w').write('work')
print({json.dumps(frames[1])!r},flush=True)
sys.stdin.read()
if {exit_code} == 3:
    print('AGY_ERROR: {{"status":"RESOURCE_EXHAUSTED","retryable":true}}',file=sys.stderr)
sys.exit({exit_code})
"""
        fake_cli(monkeypatch, antigravity, source)
        orch.agy.run_structured_plan = AsyncMock(
            return_value=WorkerOutcome(
                "SUCCESS", structured_output={"summary": "test", "tasks": [task()]}
            )
        )
        rid = (await orch.launch_run(str(repo), "goal", require_approval=False))["id"]
        await orch._run_tasks[rid]
        result = orch.db.get_run(rid)
        assert result["status"] == expected, result
        assert not orch.agy._workers
        if exit_code == 0:
            ok, msg = await merge_worktree_to_main(
                result["repo_path"], result["branch_name"], result["worktree_path"]
            )
            assert ok, msg
            assert (repo / "added.txt").read_text() == "work"
        if exit_code == 3:
            assert result["wip_commit_sha"] != result["base_sha"]

    asyncio.run(run())


def test_provider_freeze_and_resume(orch):
    async def run():
        orch.db.create_run("r", ".", "goal", True, False)
        orch._insert_plan_steps("r", [task(), task(id="t2"), task(id="t3", role="core_logic")], False)
        orch.db.update_run("r", status="RUNNING")
        orch._run_simulated_worker = AsyncMock(
            side_effect=[
                WorkerOutcome("QUOTA_EXHAUSTED"),
                WorkerOutcome("SUCCESS"),
                WorkerOutcome("SUCCESS"),
                WorkerOutcome("SUCCESS"),
            ]
        )
        orch._run_verification_gate = AsyncMock(return_value=(True, "ok"))
        await orch._execute_dag("r")
        assert [s["status"] for s in orch.db.list_steps("r")] == ["PAUSED_QUOTA", "QUEUED", "SUCCEEDED"]
        await orch.resume_run("r")
        await orch._run_tasks["r"]
        assert orch.db.get_run("r")["status"] == "SUCCEEDED"

    asyncio.run(run())


def test_verify_requires_exact_approval(orch, repo, monkeypatch):
    async def run():
        orch.db.create_run("r", str(repo), "goal", False, True)
        orch.db.update_run("r", worktree_path=str(repo), base_sha="HEAD", status="AWAITING_APPROVAL")
        orch._insert_plan_steps("r", [task(verify_cmd="pytest -q")], True)
        run = orch.db.get_run("r")
        capture = AsyncMock(return_value=(0, b"ok", b""))
        monkeypatch.setattr(engine, "capture", capture)
        with pytest.raises(ValueError):
            await orch._run_verification_gate(run, run["steps"][0], 1)
        capture.assert_not_awaited()
        orch._run_live_worker = AsyncMock(return_value=WorkerOutcome("SUCCESS"))
        await orch.approve_run("r", approved_commands=["pytest -q"])
        await orch._run_tasks["r"]
        assert orch.db.get_run("r")["status"] == "SUCCEEDED"
        capture.assert_awaited_once_with(["pytest", "-q"], str(repo), timeout=300)

    asyncio.run(run())


def test_dry_run_with_quota_and_repair(orch, monkeypatch):
    async def run():
        monkeypatch.setattr(engine.asyncio, "sleep", AsyncMock())
        rid = (
            await orch.launch_run(
                ".", "dry", simulate=True, require_approval=False, simulate_quota_pause=True
            )
        )["id"]
        await orch._run_tasks[rid]
        assert orch.db.get_run(rid)["status"] == "PAUSED_QUOTA"
        await orch.resume_run(rid)
        await orch._run_tasks[rid]
        state = orch.db.get_run(rid)
        assert state["status"] == "SUCCEEDED", state
        assert state["steps"][1]["attempt"] == 2
        assert state["steps"][1]["effort"] == "high"
        orch.quota.get_quota.assert_not_called()

    asyncio.run(run())


def test_failed_probe_not_cached(monkeypatch):
    async def run():
        monitor = quota.QuotaMonitor(load_config())
        probe = AsyncMock(
            side_effect=[quota.ProviderQuotaReport("antigravity", False, time.time()), report(0.8)]
        )
        monkeypatch.setattr(quota, "probe_antigravity_quota", probe)
        assert not (await monitor.get_quota("antigravity")).ok
        assert (await monitor.get_quota("antigravity")).ok
        assert (await monitor.get_quota("antigravity")).ok
        assert probe.await_count == 2

    asyncio.run(run())


def test_parallel_readers_see_latest_checkpoint(orch, monkeypatch):
    async def run():
        orch.cfg.roles["boilerplate"].sandbox = "read-only"
        orch.db.create_run("r", ".", "goal", True, False)
        orch._insert_plan_steps(
            "r",
            [
                task(role="core_logic"),
                task(id="t2", depends_on=["t1"]),
                task(id="t3", role="security_review", depends_on=["t1"]),
            ],
            False,
        )
        seen = {}

        async def execute(snapshot, step, **kwargs):
            if step["task_id"] == "t1":
                orch.db.update_run("r", wip_commit_sha="updated")
            else:
                seen[step["task_id"]] = snapshot["wip_commit_sha"]
            for status in ("PREFLIGHT", "RUNNING", "VERIFICATION_GATE", "SUCCEEDED"):
                orch.db.transition_step(step["id"], status)

        monkeypatch.setattr(orch, "_execute_single_step", execute)
        await orch._execute_dag("r")
        assert seen == {"t2": "updated", "t3": "updated"}

    asyncio.run(run())


def test_quota_readout_preserves_small_positive_fraction():
    tiny = report(0.00001).to_dict()["buckets"][0]
    assert tiny["remaining_fraction"] == 0.00001
    assert report(0).to_dict()["buckets"][0]["remaining_fraction"] == 0


def test_timeline_survives_stream_log_truncation(orch):
    db = orch.db
    db.create_run("sample", ".", "timeline", True, False)
    with db.tx():
        db.record_event("sample", "step_dispatched", {}, "sample:t1")
        for i in range(305):
            db.record_event("sample", "step_update", {"index": i}, "sample:t1")
        db.record_event("sample", "verification_result", {"passed": True}, "sample:t1")
    events = db.get_run("sample")["timeline"]
    assert [event["kind"] for event in events] == ["step_dispatched", "verification_result"]
    assert events[0]["created_at"] <= events[1]["created_at"]


def custom_registry():
    from backend.config import OrchestratorConfig

    cfg = hybrid_config().model_dump()
    cfg["roles"] = {
        "lead": dict(cfg["roles"]["planner"], instructions="Use a minimal plan."),
        "docs": dict(cfg["roles"]["boilerplate"], name="Writer", instructions="Include examples."),
        "off": dict(cfg["roles"]["core_logic"], enabled=False),
        "outside": cfg["roles"]["security_review"],
    }
    cfg["profiles"] = {"guide": {"name": "Documentation", "planner": "lead", "workers": ["docs", "off"]}}
    cfg["default_profile"] = "guide"
    return OrchestratorConfig.model_validate(cfg)


def test_profile_contract():
    from backend.config import OrchestratorConfig

    cfg = custom_registry()
    active = cfg.snapshot()
    assert active["workers"] == ["docs"]
    for forbidden in ("lead", "off", "outside", "unknown"):
        with pytest.raises(jsonschema.ValidationError):
            engine.validate_plan({"summary": "test", "tasks": [task(role=forbidden)]}, active["workers"])
    for invalid in (
        {"planner": "docs"},
        {"workers": ["off"]},
        {"workers": ["docs", "docs"]},
        {"workers": ["lead"]},
        {"workers": ["missing"]},
    ):
        data = cfg.model_dump()
        data["profiles"]["guide"].update(invalid)
        with pytest.raises(ValueError):
            OrchestratorConfig.model_validate(data)
    with pytest.raises(ValueError):
        cfg.snapshot("missing")


def test_dynamic_profile_survives_quota_pause_and_config_replacement(orch, repo):
    async def run():
        orch.reload_config(custom_registry())

        async def plan(*args, **kwargs):
            assert "Use a minimal plan." in args[4]
            schema = json.loads(args[5].read_text())
            assert schema["properties"]["tasks"]["items"]["properties"]["role"]["enum"] == ["docs"]
            return WorkerOutcome(
                "SUCCESS", structured_output={"summary": "guide", "tasks": [task(role="docs")]}
            )

        orch.agy.run_structured_plan = AsyncMock(side_effect=plan)
        orch.agy.execute_step = AsyncMock(return_value=WorkerOutcome("SUCCESS", response_text="done"))
        orch.quota.get_quota.return_value = report(0)
        rid = (
            await orch.launch_run(str(repo), "Write a guide", profile="guide", require_approval=False)
        )["id"]
        await orch._run_tasks[rid]
        assert orch.db.get_run(rid)["status"] == "PAUSED_QUOTA"
        orch.reload_config(hybrid_config())
        orch.quota.get_quota.return_value = report(0.5)
        await orch.resume_run(rid)
        await orch._run_tasks[rid]
        current = orch.db.get_run(rid)
        assert current["status"] == "SUCCEEDED", current["error"]
        assert current["profile"] == "guide"
        assert [s["role"] for s in current["steps"]] == ["lead", "docs"]
        assert "Include examples." in orch.agy.execute_step.await_args.kwargs["prompt"]
        assert current["steps"][1]["role_name"] == "Writer"
        assert orch.db.delete_history(rid)
        assert orch.db.run_profile(rid) is None

    asyncio.run(run())


def test_discovery_cache_protects_codex(tmp_path, monkeypatch):
    from backend import config

    monkeypatch.setattr(config, "get_project_root", lambda: tmp_path)
    monkeypatch.setattr(config, "MODEL_EFFORT_CATALOG", dict(config.MODEL_EFFORT_CATALOG))
    config.remember_models({"custom-model": ["medium"], "gpt-6.3-astra": ["none"]})
    assert config.restore_models() == ["custom-model"]
    assert config.RoleConfig(provider="antigravity", model="custom-model", effort="medium")
    assert "none" not in config.MODEL_EFFORT_CATALOG["gpt-6.3-astra"]


@pytest.mark.parametrize("valid", [True, False])
def test_codex_schema_uses_final_message(monkeypatch, repo, valid):
    plan = {"summary": "Fix totals", "tasks": [task()]}
    messages = ["Checking files", json.dumps(plan)]
    if not valid:
        messages.append("invalid final reply")
    frames = [
        {"type": "item.completed", "item": {"type": "agent_message", "text": text}}
        for text in messages
    ]
    frames.append({"type": "turn.completed"})
    output = "\n".join(json.dumps(frame) for frame in frames)
    fake_cli(monkeypatch, codex, f"import sys;sys.stdin.read();print({output!r})")
    adapter = codex.CodexAdapter(load_config())
    result = asyncio.run(
        adapter.execute_step(
            "r", "s", str(repo), "gpt-6.3-astra", "high", "read-only", "plan", None,
            AsyncMock(), AsyncMock(), output_schema_path=get_project_root() / "plan.schema.json",
        )
    )
    assert result.status == ("SUCCESS" if valid else "HARD_ERROR")
    if valid:
        assert result.structured_output == plan
