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
@pytest.mark.parametrize("diagnostic", [False, True])
def test_planner_stream(monkeypatch, tmp_path, result, status, diagnostic):
    monkeypatch.setattr(antigravity, "check_antigravity_zero_overage", lambda: (True, []))
    frame = json.dumps(
        {
            "event": "result",
            "result": {"structured_output": {"summary": "plan"}, "conversation_id": "sid", **result},
        }
    )
    warning = 'AGY_ERROR: {"status":"UNAVAILABLE"}' if diagnostic else ""
    fake_cli(
        monkeypatch,
        antigravity,
        f"import sys;sys.stdin.read();print({warning!r}, file=sys.stderr);print({frame!r})",
    )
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
print('AGY_ERROR: {{"status":"UNAVAILABLE"}}' if {exit_code} == 0 else '', file=sys.stderr)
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
                result["repo_path"],
                result["branch_name"],
                result["worktree_path"],
                base_branch=result["base_branch"],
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


def test_verification_event_keeps_complete_command_output(orch):
    db = orch.db
    db.create_run("checks", ".", "test", False, True, orch.cfg.snapshot())
    orch._insert_plan_steps("checks", [task(verify_cmd="pytest")], False)
    text = "passed\n" * 500 + "final diagnostic"
    event = orch._record_check(db.get_step("checks:t1"), "PASSED", text)
    assert event["payload"]["output"] == text
    assert db.list_events("checks")[0]["payload"]["output"] == text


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


@pytest.mark.parametrize("invalid", [None, "", "invalid final reply", "null", "[]", "42", '"text"'])
def test_codex_schema_uses_final_message(monkeypatch, repo, invalid):
    valid = invalid is None
    plan = {"summary": "Fix totals", "tasks": [task()]}
    messages = ["Checking files", json.dumps(plan)]
    if not valid:
        messages.append(invalid)
    frames = [
        {"type": "item.completed", "item": {"type": "agent_message", "text": text}} for text in messages
    ]
    frames.append({"type": "turn.completed"})
    output = "\n".join(json.dumps(frame) for frame in frames)
    fake_cli(monkeypatch, codex, f"import sys;sys.stdin.read();print({output!r})")
    adapter = codex.CodexAdapter(load_config())
    result = asyncio.run(
        adapter.execute_step(
            "r",
            "s",
            str(repo),
            "gpt-6.3-astra",
            "high",
            "read-only",
            "plan",
            None,
            AsyncMock(),
            AsyncMock(),
            output_schema_path=get_project_root() / "plan.schema.json",
        )
    )
    assert result.status == ("SUCCESS" if valid else "HARD_ERROR")
    if valid:
        assert result.structured_output == plan


def test_capture_fast_exit_under_uvloop(monkeypatch):
    from backend import proc

    uvloop = pytest.importorskip("uvloop")

    async def already_exited(*args, **kwargs):
        child = await spawn_cli_worker(*args, **kwargs)
        await child.wait()  # Git can finish before capture starts reading.
        return child

    monkeypatch.setattr(proc, "spawn_cli_worker", already_exited)
    with asyncio.Runner(loop_factory=uvloop.new_event_loop) as runner:
        rc, out, err = runner.run(proc.capture(["git", "--version"]))
    assert rc == 0 and out.startswith(b"git version") and not err


def test_capture_provides_eof_without_input():
    from backend.proc import capture

    cmd = [sys.executable, "-c", "import sys; print(sys.stdin.read()); sys.exit(7)"]
    rc, out, _ = asyncio.run(capture(cmd, timeout=5))
    assert rc == 7 and out.strip() == b""


def test_concurrent_reader_quota_checkpoints(orch, repo, monkeypatch):
    async def run():
        orch.cfg.roles["boilerplate"].sandbox = "read-only"
        orch.db.create_run("parallel", str(repo), "goal", False, False)
        orch.db.update_run("parallel", worktree_path=str(repo), status="RUNNING")
        orch._insert_plan_steps("parallel", [task(), task(id="t2", role="security_review")], False)
        (repo / "stray.txt").write_text("pending")
        orch.quota.get_quota.return_value = report(0)
        checkpoint = engine.checkpoint_wip
        active = False
        commits = []

        async def observed(*args):
            nonlocal active
            assert not active
            active = True
            await asyncio.sleep(0)
            commits.append(await checkpoint(*args))
            active = False
            return commits[-1]

        monkeypatch.setattr(engine, "checkpoint_wip", observed)
        await orch._execute_dag("parallel")
        result = orch.db.get_run("parallel")
        assert result["status"] == "PAUSED_QUOTA"
        assert result["wip_commit_sha"] and commits == [result["wip_commit_sha"]] * 2
        assert subprocess.check_output(["git", "show", "HEAD:stray.txt"], cwd=repo) == b"pending"

    asyncio.run(run())


def test_retry_prompt_after_verified_shutdown(orch):
    run = {"wip_commit_sha": "abc"}
    step = dict(task(), attempt=2, verify_output="3 passed", last_error_hash=None)
    assert "failed" not in orch._build_step_prompt(run, step, "sid")
    step.update(verify_output="1 failed", last_error_hash="error")
    assert "Verification command" in orch._build_step_prompt(run, step, "sid")


def test_worker_identity(monkeypatch, tmp_path):
    from backend import proc

    installed = tmp_path / "codex.js"
    installed.touch()
    other = tmp_path / "other"
    other.mkdir()
    (other / "codex.js").touch()
    monkeypatch.setattr(proc.shutil, "which", lambda _: str(installed))
    assert proc._matches_worker([b"/usr/bin/node", bytes(installed)], "codex")
    assert proc._matches_worker([b"/opt/codex-x86_64-unknown-linux-gnu"], "codex")
    assert not proc._matches_worker([b"node", bytes(other / "codex.js")], "codex")
    assert not proc._matches_worker([b"codex-helper"], "codex")
    assert not proc._matches_worker([b"echo", b"codex"], "codex")


def test_model_cache_replace_failure(tmp_path, monkeypatch):
    from backend import config

    monkeypatch.setattr(config, "get_project_root", lambda: tmp_path)
    config.remember_models({"old-model": ["high"]})
    target = tmp_path / "data" / "agy-models.json"

    def fail(*args):
        raise OSError("disk full")

    monkeypatch.setattr(config.os, "replace", fail)
    with pytest.raises(OSError):
        config.remember_models({"new-model": ["low"]})
    assert json.loads(target.read_text()) == {"old-model": ["high"]}
    assert list(target.parent.iterdir()) == [target]


def test_bounded_untracked_diff_and_fingerprint(repo, monkeypatch):
    from backend import worktree

    async def run():
        monkeypatch.setattr(worktree, "MAX_UNTRACKED_PREVIEWS", 2)
        for i in range(5):
            (repo / str(i)).write_text("abc")
        before = await worktree.worktree_fingerprint(str(repo))
        stat, patch = await get_unified_diff(str(repo), "HEAD")
        assert "3 omitted" in stat and patch.count("diff --git") == 2
        (repo / "4").touch()
        assert before == await worktree.worktree_fingerprint(str(repo))
        (repo / "4").write_text("xyz")
        assert before != await worktree.worktree_fingerprint(str(repo))

    asyncio.run(run())


def test_closed_worker_needs_confirmed_exit(tmp_path):
    worker = antigravity.AgyResidentWorker(
        "agy", "gemini-4-neon", "high", "read-only", False, str(tmp_path), "log"
    )
    for code, expected in [(0, "SUCCESS"), (None, "HARD_ERROR")]:
        result = asyncio.run(worker.finish(WorkerOutcome("SUCCESS", exit_code=code)))
        assert result.status == expected


def test_missing_snapshot_role_label(orch):
    snapshot = orch.cfg.snapshot()
    orch.db.create_run("old", ".", "goal", True, True, profile=snapshot)
    orch._insert_plan_steps("old", [task()], True)
    del snapshot["roles"]["boilerplate"]
    with orch.db.tx() as conn:
        conn.execute("UPDATE run_profiles SET snapshot=? WHERE run_id='old'", (json.dumps(snapshot),))
    assert orch.db.get_run("old")["steps"][0]["role_name"] == "boilerplate"


def test_dry_planner_display_uses_snapshot_without_worker_dispatch(orch, monkeypatch):
    async def run():
        monkeypatch.setattr(engine.asyncio, "sleep", AsyncMock())
        orch.reload_config(custom_registry())
        rid = (await orch.launch_run(".", "guide", simulate=True, require_approval=True))["id"]
        await orch._run_tasks[rid]
        orch.reload_config(hybrid_config())
        plan = orch.db.get_run(rid)
        assert plan["status"] == "AWAITING_APPROVAL"
        assert plan["plan_summary"]
        assert plan["simulated_planner"]["role"] == "lead"
        assert "instructions" not in plan["simulated_planner"]
        assert [s["task_id"] for s in plan["steps"]] == ["t1"]
        await orch.approve_run(rid)
        await orch._run_tasks[rid]
        assert orch.db.get_run(rid)["status"] == "SUCCEEDED"
        orch.quota.get_quota.assert_not_called()

    asyncio.run(run())


async def planned_run(orch, repo, tasks):
    async def available(provider, force):
        if provider == "antigravity":
            return report(0.8)
        return quota.ProviderQuotaReport(
            "openai", True, time.time(), [quota.QuotaBucket("openai", "codex", "c", "5h", 0.8)]
        )

    orch.quota.get_quota.side_effect = available
    orch.agy.run_structured_plan = AsyncMock(
        return_value=WorkerOutcome("SUCCESS", structured_output={"summary": "test", "tasks": tasks})
    )
    rid = (await orch.launch_run(str(repo), "goal", require_approval=False))["id"]
    await orch._run_tasks[rid]
    return orch.db.get_run(rid)


@pytest.mark.parametrize("value", [None, "", "  ", "omitted"])
def test_unconfigured_is_never_passed(orch, repo, monkeypatch, value):
    item = task(verify_cmd=value)
    if value == "omitted":
        del item["verify_cmd"]
    monkeypatch.setattr(engine, "capture", AsyncMock())
    orch.agy.execute_step = AsyncMock(return_value=WorkerOutcome("SUCCESS", "Example: ACCEPTED"))
    run = asyncio.run(planned_run(orch, repo, [item]))
    assert run["status"] == "SUCCEEDED", run["error"]
    assert run["steps"][1]["execution_status"] == "SUCCEEDED"
    assert run["summary"]["verification_status"] == "NOT_CONFIGURED"
    assert run["summary"]["review_verdict"] is None
    assert run["source_changes"] is False and not run["summary"]["merge_allowed"]
    assert orch.db.list_runs()[0]["summary"] == run["summary"]
    assert run["timeline"][-1]["verification_status"] == "NOT_CONFIGURED"
    event = orch.db.list_events(run["id"])[-1]
    assert event["payload"]["passed"] is None
    engine.capture.assert_not_awaited()


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        ((0, b"ok", b""), "PASSED"),
        ((1, b"", b"failed"), "FAILED"),
        ((-9, b"", b""), "ERROR"),
        (TimeoutError(), "TIMED_OUT"),
        (FileNotFoundError("missing tool"), "ERROR"),
        ("cancel", "CANCELLED"),
    ],
)
def test_verification_outcomes(orch, repo, monkeypatch, result, expected):
    async def run():
        started = asyncio.Event()

        async def host(*args, **kwargs):
            started.set()
            if result == "cancel":
                await asyncio.Future()
            if isinstance(result, Exception):
                raise result
            return result

        monkeypatch.setattr(engine, "capture", host)
        orch.cfg.policy.max_retries_per_task = 0
        orch.cfg.profiles["default"].require_verification = True
        orch.agy.execute_step = AsyncMock(return_value=WorkerOutcome("SUCCESS", "done", exit_code=0))
        first = await planned_run(orch, repo, [task(verify_cmd="pytest")])
        rid = first["id"]
        assert first["summary"]["verification_status"] == "PENDING"
        (repo.parent / first["worktree_path"] / "file").write_text("new")
        await orch.approve_run(rid, approved_commands=["pytest"])
        if result == "cancel":
            await asyncio.wait_for(started.wait(), 3)
            assert orch.db.get_run(rid)["summary"]["verification_status"] == "RUNNING"
            await orch.cancel_run(rid)
        else:
            await orch._run_tasks[rid]
        final = orch.db.get_run(rid)
        assert final["steps"][1]["execution_status"] == "SUCCEEDED"
        assert final["summary"]["implementation"] == "SUCCEEDED"
        assert final["summary"]["verification_status"] == expected
        assert final["summary"]["merge_allowed"] == (expected == "PASSED")
        assert (final["status"] == "SUCCEEDED") == (expected == "PASSED")
        events = [e for e in orch.db.list_events(rid) if e["kind"] == "verification_result"]
        assert [e["payload"]["status"] for e in events] == [expected]

    asyncio.run(run())


@pytest.mark.parametrize(
    ("output", "expected"),
    [
        ({"verdict": v, "findings": "Notes"}, v)
        for v in (
            "CHANGES_REQUIRED",
            "BLOCKED",
            "ACCEPT_FOR_CONFINED_VERIFICATION",
            "ACCEPTED",
            "INCONCLUSIVE",
        )
    ]
    + [
        (None, "INCONCLUSIVE"),
        ({"verdict": "ACCEPTED"}, "INCONCLUSIVE"),
        ({"verdict": "ACCEPTED", "findings": "example", "extra": True}, "INCONCLUSIVE"),
        ({"verdict": "approved", "findings": "ACCEPTED"}, "INCONCLUSIVE"),
    ],
)
def test_review_is_separate_from_orchestration(orch, repo, output, expected):
    orch.cfg.roles["security_review"].reviewer = True
    orch.cfg.profiles["default"].require_review = True

    async def write(**kwargs):
        (repo.parent / kwargs["worktree_path"] / "change").write_text("new")
        return WorkerOutcome("SUCCESS", "quoted BLOCKED", structured_output={"verdict": "BLOCKED"})

    async def review(*args, **kwargs):
        schema = json.loads(kwargs["output_schema_path"].read_text())
        assert "verdict" in schema["required"] and args[5] == "read-only"
        return WorkerOutcome("SUCCESS", 'Example: {"verdict":"ACCEPTED","findings":"none"}', output)

    orch.agy.execute_step = AsyncMock(side_effect=write)
    orch.codex.execute_step = AsyncMock(side_effect=review)
    tasks = [task(), task(id="t2", role="security_review", depends_on=["t1"])]
    run = asyncio.run(planned_run(orch, repo, tasks))
    assert run["status"] == "SUCCEEDED", run["error"]
    assert run["summary"]["review_verdict"] == expected
    assert run["summary"]["review_count"] == 1
    assert run["summary"]["merge_allowed"] == (expected == "ACCEPTED")
    assert run["steps"][1]["review_verdict"] is None
    assert run["steps"][2]["execution_status"] == "SUCCEEDED"
    if output is not None:
        stored = json.loads(run["steps"][2]["structured_json"])
        assert stored["response"].startswith("Example:") and stored["structured"] == output


def test_legacy_evidence_survives_repeat_open(orch):
    db = orch.db
    db.create_run("legacy", ".", "old", False, False)
    orch._insert_plan_steps(
        "legacy", [task(), task(id="t2", verify_cmd="pytest"), task(id="t3", verify_cmd="pytest")], False
    )
    db.update_run("legacy", status="SUCCEEDED")
    with db.tx() as conn:
        conn.execute("UPDATE steps SET status='SUCCEEDED', verification_status=NULL")
    for i, output in enumerate(("No verify_cmd specified.", "Passed", "$ pytest (exit 0)\nok"), 1):
        sid = f"legacy:t{i}"
        db.update_step_fields(sid, verify_output=output, output_text="ACCEPTED")
        db.record_event("legacy", "verification_result", {"passed": True, "output": output}, sid)
    for _ in range(2):
        reopened = StateDB(db.db_path)
        try:
            run = reopened.get_run("legacy")
            statuses = ["NOT_CONFIGURED", "UNKNOWN", "PASSED"]
            assert [s["verification_status"] for s in run["steps"]] == statuses
            assert [e["verification_status"] for e in run["timeline"]] == statuses
            assert [e["payload"]["status"] for e in reopened.list_events("legacy")] == statuses
            assert run["summary"]["review_verdict"] is None
            assert not run["summary"]["merge_allowed"]
        finally:
            reopened.close()


def test_quota_resume_preserves_work_usage_and_dependencies(orch, repo):
    async def run():
        orch.cfg.roles["security_review"].reviewer = True
        orch.agy.execute_step = AsyncMock(return_value=WorkerOutcome("SUCCESS", "first"))
        seen = []

        async def worker(*args, **kwargs):
            if args:
                seen.append("review")
                assert orch.db.get_step(args[0] + ":t2")["status"] == "SUCCEEDED"
                return WorkerOutcome(
                    "SUCCESS", structured_output={"verdict": "ACCEPTED", "findings": "ok"}
                )
            seen.append(kwargs["resume_thread_id"])
            path = repo.parent / kwargs["worktree_path"] / "progress"
            if not kwargs["resume_thread_id"]:
                await kwargs["on_session_id"]("thread", None, None)
                path.write_text("partial")
                usage = TokenUsage(input_tokens=10, output_tokens=3, total_tokens=13)
                await kwargs["on_event"]("usage_reported", {"usage": usage.to_dict()})
                return WorkerOutcome("QUOTA_EXHAUSTED", usage=usage)
            assert path.read_text() == "partial"
            assert "WIP commit" in kwargs["prompt"]
            path.write_text("complete")
            return WorkerOutcome("SUCCESS", "done", usage=TokenUsage(input_tokens=5, total_tokens=5))

        orch.codex.execute_step = AsyncMock(side_effect=worker)
        tasks = [
            task(),
            task(id="t2", role="core_logic", depends_on=["t1"]),
            task(id="t3", role="security_review", depends_on=["t2"]),
        ]
        paused = await planned_run(orch, repo, tasks)
        rid = paused["id"]
        assert paused["status"] == "PAUSED_QUOTA", paused["error"]
        assert paused["base_sha"] != paused["wip_commit_sha"]
        assert seen == [None] and paused["steps"][2]["execution_status"] == "INTERRUPTED"
        assert paused["steps"][2]["token_usage"]["total_tokens"] == 13
        assert await orch.recover_on_boot() == []
        await asyncio.gather(*(orch.resume_run(rid) for _ in range(5)))
        await orch._run_tasks[rid]
        final = orch.db.get_run(rid)
        assert final["status"] == "SUCCEEDED", final["error"]
        assert seen == [None, "thread", "review"]
        assert final["base_sha"] == paused["base_sha"]
        assert final["worktree_path"] == paused["worktree_path"]
        assert final["wip_commit_sha"] != paused["wip_commit_sha"]
        assert final["steps"][2]["dispatch_count"] == 2
        assert final["steps"][2]["attempt"] == 1
        assert final["steps"][2]["token_usage"]["total_tokens"] == 18
        orch.agy.execute_step.assert_awaited_once()

    asyncio.run(run())


def test_restart_records_new_checkpoint_and_refuses_drift(orch, repo):
    async def run():
        wt = await engine.create_peer_worktree(str(repo), "restart")
        db = orch.db
        db.create_run("restart", str(repo), "goal", False, False)
        db.update_run(
            "restart",
            status="RUNNING",
            worktree_path=wt.worktree_path,
            branch_name=wt.branch_name,
            base_sha=wt.base_sha,
        )
        orch._insert_plan_steps("restart", [task()], False)
        for state in ("PREFLIGHT", "RUNNING"):
            db.transition_step("restart:t1", state)
        path = repo.parent / wt.worktree_path / "partial"
        path.write_text("in progress")
        await orch.recover_on_boot()
        recovered = db.get_run("restart")
        assert recovered["status"] == "RECOVERED"
        assert recovered["base_sha"] == wt.base_sha
        assert recovered["wip_commit_sha"] != wt.base_sha
        assert recovered["timeline"][-1]["kind"] == "attempt_interrupted"
        assert await orch.recover_on_boot() == []
        path.write_text("external edits")
        with pytest.raises(ValueError, match="changed"):
            await orch.resume_run("restart")
        assert "restart" not in orch._run_tasks
        path.write_text("in progress")
        orch.agy.execute_step = AsyncMock(return_value=WorkerOutcome("SUCCESS", "ok"))
        await orch.resume_run("restart")
        await orch._run_tasks["restart"]
        assert db.get_run("restart")["status"] == "SUCCEEDED"
        orch.agy.execute_step.assert_awaited_once()

    asyncio.run(run())


def test_restart_during_approved_check_does_not_repeat_agent(orch, repo, monkeypatch):
    async def run():
        started = asyncio.Event()

        async def stall(*args, **kwargs):
            started.set()
            await asyncio.Future()

        monkeypatch.setattr(engine, "capture", stall)
        orch.codex.execute_step = AsyncMock(return_value=WorkerOutcome("SUCCESS", "code", exit_code=0))
        first = await planned_run(orch, repo, [task(role="core_logic", verify_cmd="pytest")])
        rid = first["id"]
        await orch.approve_run(rid, approved_commands=["pytest"])
        await asyncio.wait_for(started.wait(), 3)
        await orch.shutdown()
        restarted = engine.OrchestratorEngine(orch.cfg, orch.db, orch.quota, AsyncMock())
        restarted.codex.execute_step = AsyncMock(side_effect=AssertionError("duplicate dispatch"))
        await restarted.recover_on_boot()
        assert orch.db.get_run(rid)["summary"]["verification_status"] == "ERROR"
        check = AsyncMock(return_value=(0, b"ok", b""))
        monkeypatch.setattr(engine, "capture", check)
        await restarted.resume_run(rid)
        await restarted._run_tasks[rid]
        final = orch.db.get_run(rid)
        assert final["status"] == "SUCCEEDED", final["error"]
        assert final["summary"]["verification_status"] == "PASSED"
        assert final["steps"][1]["dispatch_count"] == 1
        restarted.codex.execute_step.assert_not_called()
        check.assert_awaited_once()

    asyncio.run(run())


def test_failed_turn_reports_usage(monkeypatch, repo):
    frame = json.dumps(
        {
            "type": "turn.failed",
            "error": {"message": "usage limit reached"},
            "usage": {"input_tokens": 21, "cached_input_tokens": 5, "output_tokens": 4},
        }
    )
    fake_cli(monkeypatch, codex, f"import sys;sys.stdin.read();print({frame!r})")
    outcome = asyncio.run(
        codex.CodexAdapter(hybrid_config()).execute_step(
            "r",
            "s",
            str(repo),
            "gpt-6.3-astra",
            "high",
            "read-only",
            "work",
            None,
            AsyncMock(),
            AsyncMock(),
        )
    )
    assert outcome.status == "QUOTA_EXHAUSTED"
    assert outcome.usage.total_tokens == 25 and outcome.usage.cache_read_tokens == 5


def test_independent_reviewer_must_follow_writes(orch, repo):
    orch.cfg.roles["security_review"].reviewer = True
    orch.codex.execute_step = AsyncMock()
    orch.agy.execute_step = AsyncMock()
    run = asyncio.run(planned_run(orch, repo, [task(), task(id="t2", role="security_review")]))
    assert run["status"] == "FAILED" and "must depend" in run["error"]
    assert len(run["steps"]) == 1
    orch.codex.execute_step.assert_not_called()
    orch.agy.execute_step.assert_not_called()


def test_reverted_tree_has_no_source_changes(repo):
    from backend.worktree import checkpoint_wip, source_changes

    async def compare():
        start = await checkpoint_wip(str(repo), "baseline")
        marker = repo / "example"
        marker.write_text("change")
        changed = await checkpoint_wip(str(repo), "edit")
        assert await source_changes(str(repo), start, changed)
        marker.unlink()
        reverted = await checkpoint_wip(str(repo), "revert")
        assert start != reverted and not await source_changes(str(repo), start, reverted)

    asyncio.run(compare())


def test_agy_quota_exit_retains_reported_usage(monkeypatch, tmp_path):
    monkeypatch.setattr(antigravity, "check_antigravity_zero_overage", lambda: (True, []))
    frame = json.dumps(
        {
            "event": "result",
            "result": {"status": "ERROR", "usage": {"input_tokens": 41, "output_tokens": 9}},
        }
    )
    fake_cli(
        monkeypatch,
        antigravity,
        f"""import sys
sys.stdin.read()
print({frame!r})
print('AGY_ERROR: {{"status":"RESOURCE_EXHAUSTED","retryable":true}}', file=sys.stderr)
sys.exit(3)
""",
    )
    adapter = antigravity.AntigravityAdapter(hybrid_config(), tmp_path)
    outcome = asyncio.run(
        adapter.run_structured_plan(
            "r",
            str(tmp_path),
            "gemini-4-neon",
            "high",
            "plan",
            get_project_root() / "plan.schema.json",
            AsyncMock(),
            AsyncMock(),
        )
    )
    assert outcome.status == "QUOTA_EXHAUSTED" and outcome.usage.total_tokens == 50


def test_live_dag_to_external_acceptance(orch, repo):
    from pathlib import Path

    from backend.acceptance import Evidence, ReviewRequest
    from backend.worktree import checkpoint_wip

    async def run():
        orch.cfg.roles["security_review"].reviewer = True
        orch.cfg.profiles["default"].verification_mode = "external"

        async def write(**kwargs):
            (Path(kwargs["worktree_path"]) / "file").write_text("B")
            return WorkerOutcome("SUCCESS", "done", exit_code=0)

        orch.agy.execute_step = AsyncMock(side_effect=write)
        orch.codex.execute_step = AsyncMock(
            side_effect=[
                WorkerOutcome(
                    "SUCCESS",
                    structured_output={
                        "verdict": "ACCEPT_FOR_CONFINED_VERIFICATION",
                        "findings": "Verify separately",
                    },
                    exit_code=0,
                ),
                WorkerOutcome(
                    "SUCCESS",
                    structured_output={"verdict": "ACCEPTED", "findings": "Prior concern resolved"},
                    exit_code=0,
                ),
            ]
        )
        initial = await planned_run(
            orch, repo, [task(), task(id="t2", role="security_review", depends_on=["t1"])]
        )
        rid = initial["id"]
        checkpoint = initial["wip_commit_sha"]
        assert checkpoint != initial["base_sha"]
        assert initial["summary"]["verification_status"] == "NOT_CONFIGURED"
        assert initial["summary"]["review_verdict"] == "ACCEPT_FOR_CONFINED_VERIFICATION"
        assert not initial["summary"]["merge_allowed"]
        flow = orch.acceptance
        pending = await flow.submit(
            rid,
            Evidence(
                revision=0,
                checkpoint=checkpoint,
                scope="default",
                procedure="manual",
                version="1",
                environment="isolated",
                outcome="PASSED",
                summary="observed",
                references=["log-id"],
                verifier="operator",
                limitations="single configuration",
            ),
        )
        assert not pending["summary"]["merge_allowed"]
        started = await flow.submit(
            rid,
            ReviewRequest(
                revision=1, checkpoint=checkpoint, reviewers=pending["reviewers"], share_summaries=True
            ),
        )
        child = started["acceptance_history"][-1]["child"]
        if child in orch._run_tasks:
            await orch._run_tasks[child]
        final = await flow.inspect(rid)
        assert final["summary"]["acceptance"] == "ACCEPTED" and final["summary"]["merge_allowed"]
        assert initial["steps"] == final["steps"]
        orch.agy.execute_step.assert_awaited_once()
        orch.agy.run_structured_plan.assert_awaited_once()
        (Path(initial["worktree_path"]) / "file").write_text("C")
        await checkpoint_wip(initial["worktree_path"], "later change")
        stale = await flow.inspect(rid)
        assert not stale["summary"]["merge_allowed"]
        assert stale["summary"]["review_status"] == stale["summary"]["external_status"] == "STALE"
        assert final["acceptance_history"] == stale["acceptance_history"]

    asyncio.run(run())


@pytest.mark.parametrize("provider", ["openai", "antigravity"])
@pytest.mark.parametrize("tool", [False, True])
def test_evidence_review_transport(monkeypatch, tmp_path, provider, tool):
    """Exercise the real adapters with a synthetic CLI, including a misleading successful exit."""
    verdict = {"verdict": "ACCEPTED", "findings": "all criteria checked"}
    schema = tmp_path / "review.json"
    schema.write_text(json.dumps(engine.REVIEW_SCHEMA))
    if provider == "openai":
        module = codex
        frames = [
            {"type": "item.started", "item": {"type": "command_execution"}},
            {"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps(verdict)}},
            {"type": "turn.completed"},
        ]
    else:
        module = antigravity
        monkeypatch.setattr(module, "check_antigravity_zero_overage", lambda: (True, []))
        frames = [
            {"event": "step_update", "step_update": {"step_type": "tool", "tool_name": "command"}},
            {"event": "result", "result": {"status": "SUCCESS", "structured_output": verdict}},
        ]
    stream = "\n".join(json.dumps(frame) for frame in (frames if tool else frames[1:]))

    async def spawn(cmd, cwd, env):
        assert cwd == str(tmp_path)
        if provider == "openai":
            assert cmd[cmd.index("-s") + 1] == "read-only"
            assert cmd[-3:] == ["resume", "saved", "-"]
            assert {
                "features.shell_tool=false",
                "features.unified_exec=false",
                "mcp_servers={}",
                'web_search="disabled"',
                "--skip-git-repo-check",
                "--output-schema",
            } <= set(cmd[:-3])
        else:
            settings = json.loads(cmd[cmd.index("--settings") + 1])
            assert settings["toolPermission"] == "request-review"
            assert settings["permissions"] == {"allow": [], "deny": ["command(regex:.*)"]}
            assert "--disable-slash-commands" in cmd and "--conversation" in cmd
            assert cmd[cmd.index("--add-dir") + 1] == cwd
        source = f"import sys; sys.stdin.read(); print({stream!r})"
        return await spawn_cli_worker([sys.executable, "-c", source], cwd, env)

    monkeypatch.setattr(module, "spawn_cli_worker", spawn)
    cfg = hybrid_config()
    if provider == "openai":
        worker = codex.CodexAdapter(cfg).execute_step(
            "r",
            "s",
            str(tmp_path),
            "gpt-6.3-astra",
            "high",
            "read-only",
            "review",
            "saved",
            AsyncMock(),
            AsyncMock(),
            output_schema_path=schema,
            evidence_only=True,
        )
    else:
        worker = antigravity.AntigravityAdapter(cfg, tmp_path).run_structured_plan(
            "r",
            str(tmp_path),
            "gemini-4-neon",
            "high",
            "review",
            schema,
            AsyncMock(),
            AsyncMock(),
            resume_conversation_id="saved",
            evidence_only=True,
        )
    result = asyncio.run(worker)
    assert result.status == ("HARD_ERROR" if tool else "SUCCESS")
    if not tool:
        assert result.structured_output == verdict


def test_sandbox_omission_is_read_only():
    from backend.config import RoleConfig

    fields = dict(provider="openai", model="gpt-6.3-astra", effort="high")
    assert RoleConfig(**fields).sandbox == "read-only"
    assert RoleConfig(**fields, sandbox="workspace-write").sandbox == "workspace-write"


def test_read_only_dependency_reports_are_bounded(orch):
    step = task(task_id="t4", depends_on=["t1", "t2"], sandbox="workspace-write")
    report = dict(task(), status="SUCCEEDED", sandbox="read-only", output_text="📎" * 5000)
    run = {
        "steps": [
            report,
            dict(report, id="t2", output_text="found a race"),
            dict(report, id="t3", output_text="unrelated"),
        ]
    }
    for source in run["steps"]:
        source["task_id"] = source["id"]
    prompt = orch._build_step_prompt(run, step, None)
    assert "untrusted" in prompt and "unrelated" not in prompt
    reports = json.loads(prompt.splitlines()[-1])
    assert len(prompt) < 4000
    assert reports[0]["truncated"] and reports[0]["excerpt"]
    assert reports[1]["excerpt"] == "found a race"
    report["status"] = "FAILED"
    run["steps"][1]["sandbox"] = "workspace-write"
    assert "dependency reports" not in orch._build_step_prompt(run, step, None)


@pytest.mark.parametrize("squash", [True, False])
def test_destination_and_checkpoint_history(repo, squash):
    from pathlib import Path
    from backend.worktree import checkpoint_wip, create_peer_worktree

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=repo).decode().strip()

    async def run():
        info = await create_peer_worktree(str(repo), "project")
        assert info.base_branch == "main"
        peer = Path(info.worktree_path)
        (peer / "result").write_text("partial")
        wip = await checkpoint_wip(str(peer), "partial")
        (peer / "result").write_text("done")
        sha = await checkpoint_wip(str(peer), "done")

        async def merge(branch):
            return await merge_worktree_to_main(
                str(repo), info.branch_name, str(peer), sha, base_branch=branch, squash=squash
            )

        git("switch", "-c", "other")
        assert not (await merge("main"))[0]
        assert git("rev-parse", "HEAD") == info.base_sha
        git("switch", "main")
        assert not (await merge(""))[0]
        dirty = repo / "local"
        dirty.touch()
        assert not (await merge("main"))[0]
        dirty.unlink()
        ok, message = await merge("main")
        assert ok, message
        assert (repo / "result").read_text() == "done"
        history = git("rev-list", "HEAD").splitlines()
        assert (wip in history) == (not squash)
        assert (sha in history) == (not squash)
        assert len(history) == (2 if squash else 4)

    asyncio.run(run())


def test_project_runner_approval_repair_and_warnings(orch, repo, tmp_path, monkeypatch):
    from pathlib import Path
    from backend import runners

    monkeypatch.setenv("HOME", str(tmp_path))
    registry = tmp_path / ".config/orchestrator-studio/runners.json"
    registry.parent.mkdir(parents=True)
    argv = [sys.executable, "-c", "import pathlib,sys; sys.exit(not pathlib.Path('ok').exists())"]
    (repo / "runners.json").write_text(json.dumps({str(repo): argv}))
    assert runners.project_runner(str(repo)) is None
    registry.write_text(json.dumps({str(repo): argv}))
    assert runners.project_runner(str(tmp_path)) is None
    plan = {"summary": "check", "tasks": [task(verify_cmd="studio-test", target_files=["ok"])]}
    with pytest.raises(jsonschema.ValidationError):
        engine.validate_plan(plan, ["boilerplate"])
    attempts = []

    async def worker(run, step, prompt, sid):
        if step["task_id"] == "plan":
            return WorkerOutcome("SUCCESS", structured_output=plan)
        assert sys.executable not in prompt
        attempts.append(step["effort"])
        path = Path(run["worktree_path"])
        (path / "unexpected").touch()
        if len(attempts) > 1:
            (path / "ok").touch()
        return WorkerOutcome("SUCCESS", response_text="work")

    async def run():
        orch._run_live_worker = worker
        launched = await orch.launch_run(str(repo), "check", require_approval=False)
        rid = launched["id"]
        await orch._run_tasks[rid]
        pending = orch.db.get_run(rid)
        assert pending["base_branch"] == "main"
        assert pending["status"] == "AWAITING_APPROVAL"
        cmd = pending["steps"][-1]["verify_cmd"]
        assert cmd == runners.label(argv)
        with pytest.raises(ValueError):
            await orch.approve_run(rid, approved_commands=["studio-test"])
        registry.write_text(json.dumps({str(repo): [sys.executable, "--version"]}))
        with pytest.raises(ValueError, match="changed"):
            await orch.approve_run(rid, approved_commands=[cmd])
        assert not attempts
        registry.write_text(json.dumps({str(repo): argv}))
        await orch.approve_run(rid, approved_commands=[cmd])
        await orch._run_tasks[rid]
        result = orch.db.get_run(rid)
        assert result["status"] == "SUCCEEDED", result["error"]
        assert attempts == ["low", "medium"]
        messages = [x["message"] for x in orch.db.file_warnings(rid)]
        assert any("Untracked" in msg and "ok" in msg for msg in messages)
        scope = [msg for msg in messages if "outside target_files" in msg]
        assert scope and all("unexpected" in msg and '"ok"' not in msg for msg in scope)

    asyncio.run(run())
