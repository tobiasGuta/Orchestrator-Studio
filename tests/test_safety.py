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
        orch._run_verification_gate = AsyncMock(return_value=(True, "ok"))
        await orch._execute_dag("r")
        assert [s["status"] for s in orch.db.list_steps("r")] == ["PAUSED_QUOTA", "QUEUED", "SUCCEEDED"]
        await orch.resume_run("r")
        await orch._run_tasks["r"]
        assert orch.db.get_run("r")["status"] == "SUCCEEDED"

    asyncio.run(run())


async def wait_for_verification(orch, rid):
    async with asyncio.timeout(5):
        while True:
            run = orch.db.get_run(rid)
            if run["status"] == "AWAITING_VERIFICATION":
                return run["verification"]
            assert run["status"] == "RUNNING", run
            await asyncio.sleep(0.01)


def test_verify_requires_exact_approval(orch, repo, monkeypatch):
    async def run():
        orch.db.create_run("r", str(repo), "goal", False, True)
        peer = await engine.create_peer_worktree(str(repo), "r")
        orch.db.update_run(
            "r", worktree_path=peer.worktree_path, base_sha=peer.base_sha, status="AWAITING_APPROVAL"
        )
        orch._insert_plan_steps("r", [task(verify_cmd="pytest -q")], True)
        run = orch.db.get_run("r")
        capture = AsyncMock(return_value=(0, b"ok", b""))
        monkeypatch.setattr(engine, "capture", capture)
        with pytest.raises(ValueError):
            await orch._run_verification_gate(run, run["steps"][0], 1)
        capture.assert_not_awaited()
        orch._run_live_worker = AsyncMock(return_value=WorkerOutcome("SUCCESS"))
        await orch.approve_run("r", approved_commands=["pytest -q"])
        request = await wait_for_verification(orch, "r")
        for key in request:
            with pytest.raises(ValueError):
                await orch.approve_verification("r", {**request, key: "wrong"})
        capture.assert_not_awaited()
        await orch.approve_verification("r", request)
        with pytest.raises(ValueError):
            await orch.approve_verification("r", request)
        await orch._run_tasks["r"]
        assert orch.db.get_run("r")["status"] == "SUCCEEDED"
        capture.assert_awaited_once()
        assert capture.await_args.args[0] == ["pytest", "-q"]
        assert capture.await_args.args[1] != peer.worktree_path
        assert capture.await_args.kwargs["timeout"] == 300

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


@pytest.mark.parametrize("invalid", [None, "invalid final reply", "null", "[]", "42", '"text"'])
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
        first = await wait_for_verification(orch, rid)
        assert attempts == ["low"]
        await orch.approve_verification(rid, first)
        second = await wait_for_verification(orch, rid)
        assert second["sha"] != first["sha"]
        with pytest.raises(ValueError):
            await orch.approve_verification(rid, first)
        await orch.approve_verification(rid, second)
        await orch._run_tasks[rid]
        result = orch.db.get_run(rid)
        assert result["status"] == "SUCCEEDED", result["error"]
        assert attempts == ["low", "medium"]
        messages = [x["message"] for x in orch.db.file_warnings(rid)]
        assert any("Untracked" in msg and "ok" in msg for msg in messages)
        scope = [msg for msg in messages if "outside target_files" in msg]
        assert scope and all("unexpected" in msg and '"ok"' not in msg for msg in scope)

    asyncio.run(run())


@pytest.mark.parametrize("mode", ["read-only", "workspace-write"])
def test_antigravity_sandbox_settings(mode, monkeypatch, tmp_path):
    settings = antigravity.build_agy_settings(str(tmp_path), mode, True)
    assert settings["enableTerminalSandbox"] is True
    assert settings["permissions"]["allow"] == []
    assert settings["toolPermission"] != "always-proceed"
    if mode == "read-only":
        assert {"command(*)", "write_file(*)"} <= set(settings["permissions"]["deny"])
    with pytest.raises(ValueError):
        antigravity.build_agy_settings(str(tmp_path), mode, False)
    spawn = AsyncMock(side_effect=OSError("stop before launch"))
    monkeypatch.setattr(antigravity, "spawn_cli_worker", spawn)
    worker = antigravity.AgyResidentWorker("agy", "gemini-4-neon", "high", mode, True, str(tmp_path), "log")
    with pytest.raises(OSError):
        asyncio.run(worker.start())
    cmd = spawn.await_args.args[0]
    assert "--sandbox" in cmd
    assert json.loads(cmd[cmd.index("--settings") + 1]) == settings


def test_git_peer_pinning_hooks_and_diff(repo):
    from pathlib import Path
    from backend import worktree

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=repo)

    (repo / "app.py").write_text("answer = 1\n")
    git("add", "app.py")
    git("commit", "-m", "base")
    git("config", "core.hooksPath", "hooks")

    async def run():
        peer = await worktree.create_peer_worktree(str(repo), "pinned")
        wt = Path(peer.worktree_path)
        (wt / "hooks").mkdir()
        hook = wt / "hooks/prepare-commit-msg"
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        (wt / ".gitattributes").write_text("*.py -diff\n")
        (wt / "app.py").write_text("answer = 2\n")
        (wt / ".git").unlink()
        (wt / ".git").mkdir()
        worktree._peer_dirs.pop(wt)
        with pytest.raises(RuntimeError, match="Unregistered"):
            await worktree.get_porcelain_status(str(wt))
        await worktree.bind_peer(str(repo), str(wt))
        assert ".gitattributes" in await worktree.review_paths(str(wt), peer.base_sha)
        for _ in range(2):
            sha = await worktree.checkpoint_wip(str(wt), "work")
            assert sha != peer.base_sha
            stat, patch = await worktree.get_unified_diff(str(wt), peer.base_sha)
            assert "+answer = 2" in patch and "Bin " not in stat
            assert await worktree.current_branch(str(wt)) == peer.branch_name
            assert await worktree.worktree_fingerprint(str(wt))
        assert git("rev-parse", "HEAD").decode().strip() == peer.base_sha

    asyncio.run(run())


@pytest.mark.parametrize("kind", ["file", "directory", "symlink"])
def test_checkpoint_rejects_nested_metadata(repo, kind):
    from pathlib import Path
    from backend import worktree

    async def run():
        peer = await worktree.create_peer_worktree(str(repo), "nested")
        root = Path(peer.worktree_path)
        nested = root / "ignored" / "nested" / ".git"
        nested.parent.mkdir(parents=True)
        (root / ".gitignore").write_text("ignored/\n")
        if kind == "file":
            nested.write_text("gitdir: nowhere")
        elif kind == "symlink":
            nested.symlink_to("nowhere")
        else:
            nested.mkdir()
        with pytest.raises(RuntimeError, match="nested Git"):
            await worktree.checkpoint_wip(str(root), "blocked")
        assert subprocess.check_output(["git", "diff", "--cached"], cwd=root) == b""

    asyncio.run(run())


@pytest.mark.parametrize("replacement", ["pass", "pytestmark = pytest.mark.skip", "@pytest.mark.xfail"])
def test_review_warnings_for_tests_and_config(orch, repo, replacement):
    from pathlib import Path

    (repo / "test_app.py").write_text("assert True\n")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "test"], cwd=repo, check=True, capture_output=True)

    async def run():
        peer = await engine.create_peer_worktree(str(repo), "review")
        wt = Path(peer.worktree_path)
        (wt / "test_app.py").write_text(replacement + "\n")
        (wt / "conftest.py").write_text("collect_ignore = ['test_app.py']\n")
        (wt / ".gitattributes").write_text("*.py -diff\n")
        orch.db.create_run("review", str(repo), "goal", False, False)
        orch.db.update_run("review", worktree_path=str(wt), base_sha=peer.base_sha)
        orch._insert_plan_steps("review", [task()], False)
        run = orch.db.get_run("review")
        await orch._run_verification_gate(run, run["steps"][0], 1)
        warning = orch.db.file_warnings("review")[0]["message"]
        assert all(name in warning for name in ("test_app.py", "conftest.py", ".gitattributes"))

    asyncio.run(run())


def test_verification_excludes_ignored_files_and_secrets(orch, repo, monkeypatch):
    from pathlib import Path

    monkeypatch.setenv("GITHUB_TOKEN", "canary")
    monkeypatch.setenv("CUSTOM_SECRET", "canary")
    plan = {"summary": "verify", "tasks": [task(verify_cmd="pytest -q")]}

    async def worker(run, step, prompt, sid):
        if step["task_id"] == "plan":
            return WorkerOutcome("SUCCESS", structured_output=plan)
        root = Path(run["worktree_path"])
        (root / ".gitignore").write_text("ignored.txt\n")
        (root / "ignored.txt").write_text("test")
        (root / "test_review.py").write_text(
            "import os, pathlib\ndef test_environment():\n"
            "    assert 'GITHUB_TOKEN' not in os.environ\n"
            "    assert 'CUSTOM_SECRET' not in os.environ\n"
            "    assert os.environ['AGY_CLI_DISABLE_AUTO_UPDATE'] == 'true'\n"
            "    assert not pathlib.Path('ignored.txt').exists()\n"
        )
        return WorkerOutcome("SUCCESS", response_text="written")

    async def run():
        orch._run_live_worker = worker
        rid = (await orch.launch_run(str(repo), "verify"))["id"]
        await orch._run_tasks[rid]
        await orch.approve_run(rid, approved_commands=["pytest -q"])
        pending = await wait_for_verification(orch, rid)
        state = orch.db.get_run(rid)
        assert pending["sha"] == state["wip_commit_sha"] != state["base_sha"]
        await orch.approve_verification(rid, pending)
        await orch._run_tasks[rid]
        run = orch.db.get_run(rid)
        assert run["status"] == "SUCCEEDED", run
        assert "1 passed" in run["steps"][-1]["verify_output"]

    asyncio.run(run())


@pytest.mark.parametrize("action", ["cancel", "restart", "edit"])
def test_verification_interrupted_before_execution(orch, repo, monkeypatch, action):
    from pathlib import Path

    async def run():
        plan = {"summary": "test", "tasks": [task(verify_cmd="pytest")]}
        orch._run_live_worker = AsyncMock(
            side_effect=[WorkerOutcome("SUCCESS", structured_output=plan), WorkerOutcome("SUCCESS")]
        )
        capture = AsyncMock()
        monkeypatch.setattr(engine, "capture", capture)
        rid = (await orch.launch_run(str(repo), "verify"))["id"]
        await orch._run_tasks[rid]
        await orch.approve_run(rid, approved_commands=["pytest"])
        approval = await wait_for_verification(orch, rid)
        if action == "cancel":
            await orch.cancel_run(rid)
        elif action == "restart":
            await orch.shutdown()
            await orch.recover_on_boot()
            assert orch.db.get_run(rid)["status"] == "RECOVERED"
        else:
            root = Path(orch.db.get_run(rid)["worktree_path"])
            (root / "subsequent-edit").touch()
            await orch.approve_verification(rid, approval)
            await orch._run_tasks[rid]
            assert "worktree changed" in orch.db.get_run(rid)["error"]
        with pytest.raises(ValueError):
            await orch.approve_verification(rid, approval)
        assert rid not in orch._verification_waits
        capture.assert_not_awaited()

    asyncio.run(run())


def test_staged_submodule_cannot_disappear_from_review(repo):
    from backend import worktree

    async def run():
        peer = await worktree.create_peer_worktree(str(repo), "gitlink")
        subprocess.run(
            ["git", "update-index", "--add", "--cacheinfo", f"160000,{peer.base_sha},vendor"],
            cwd=peer.worktree_path,
            check=True,
        )
        with pytest.raises(RuntimeError, match="Submodule"):
            await worktree.checkpoint_wip(peer.worktree_path, "blocked")
        with pytest.raises(RuntimeError, match="Submodule"):
            await worktree.get_unified_diff(peer.worktree_path, peer.base_sha)

    asyncio.run(run())


@pytest.mark.parametrize("exit_code", [126, 127])
def test_verification_setup_error_stops_without_repair(orch, repo, monkeypatch, tmp_path, exit_code):
    from pathlib import Path
    from backend import runners

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("GOCACHE", str(tmp_path / "real-cache"))
    registry = tmp_path / ".config/orchestrator-studio/runners.json"
    registry.parent.mkdir(parents=True)
    argv = [
        sys.executable,
        "-c",
        "import os, pathlib, sys; assert 'HOME' not in os.environ; "
        "cache = pathlib.Path(os.environ['GOCACHE']); assert cache.is_dir(); "
        f"print('cache=', cache, sep=''); sys.exit({exit_code})",
    ]
    registry.write_text(json.dumps({str(repo): argv}))
    plan = {"summary": "test", "tasks": [task(verify_cmd="studio-test")]}

    async def run():
        orch._run_live_worker = AsyncMock(
            side_effect=[WorkerOutcome("SUCCESS", structured_output=plan), WorkerOutcome("SUCCESS")]
        )
        rid = (await orch.launch_run(str(repo), "verify"))["id"]
        await orch._run_tasks[rid]
        await orch.approve_run(rid, approved_commands=[runners.label(argv)])
        await orch.approve_verification(rid, await wait_for_verification(orch, rid))
        await asyncio.wait_for(orch._run_tasks[rid], 5)
        result = orch.db.get_run(rid)
        step = result["steps"][-1]
        assert result["status"] == step["status"] == "FAILED"
        assert "environment/setup error" in step["pause_reason"]
        assert f"exit {exit_code}" in step["verify_output"]
        cache = Path(step["verify_output"].splitlines()[-1].removeprefix("cache="))
        assert cache.is_absolute() and cache != tmp_path / "real-cache" and not cache.exists()
        assert step["attempt"] == 1 and step["effort"] == "low"
        assert orch._run_live_worker.await_count == 2  # planner and one worker
        assert "effort_escalated" not in {e["kind"] for e in orch.db.list_events(rid)}

    asyncio.run(run())


def test_git_refuses_edited_clean_filter_before_any_worktree_operation(repo, monkeypatch):
    from pathlib import Path
    from backend import worktree

    (repo / "tools").mkdir()
    (repo / "tools/clean.sh").write_text("cat\n")
    (repo / ".gitattributes").write_text("*.txt filter=example\n")
    (repo / "file.txt").write_text("original\n")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "base"], cwd=repo, check=True)

    async def run():
        peer = await worktree.create_peer_worktree(str(repo), "filters")
        wt = Path(peer.worktree_path)
        (wt / "tools/clean.sh").write_text("touch filter-ran\ncat\n")
        (wt / "file.txt").write_text("changed\n")
        subprocess.run(["git", "config", "filter.example.clean", "sh tools/clean.sh"], cwd=repo, check=True)
        # A config-only override must not cause the preflight to miss repository settings.
        monkeypatch.setenv("GIT_CONFIG", str(repo / "unrelated-config"))
        for operation in (
            lambda: worktree.current_branch(str(repo)),
            lambda: worktree.get_porcelain_status(str(wt)),
            lambda: worktree.get_unified_diff(str(wt), peer.base_sha),
            lambda: worktree.worktree_fingerprint(str(wt)),
            lambda: worktree.checkpoint_wip(str(wt), "blocked"),
        ):
            with pytest.raises(worktree.GitFilterError, match="filter.example.clean"):
                await operation()
        assert not (wt / "filter-ran").exists()
        assert not (repo / "filter-ran").exists()

    asyncio.run(run())


@pytest.mark.parametrize(
    "key,command",
    [
        ("clean", "git-lfs clean -- %f"),
        ("smudge", "git-lfs smudge -- %f"),
        ("smudge", "git-lfs smudge --skip -- %f"),
        ("process", "git-lfs filter-process"),
        ("process", "git-lfs filter-process --skip"),
    ],
)
def test_git_filter_allows_exact_lfs_only(repo, key, command):
    from backend import worktree

    def configure(value):
        subprocess.run(["git", "config", "--add", f"filter.lfs.{key}", value], cwd=repo, check=True)

    configure(command)
    assert asyncio.run(worktree.current_branch(str(repo))) == "main"
    configure(command + "\necho unexpected")
    configure(command)
    with pytest.raises(worktree.GitFilterError, match="standard git-lfs"):
        asyncio.run(worktree.current_branch(str(repo)))


def test_git_checks_branch_specific_filters_before_checkout(repo, tmp_path):
    from backend import worktree

    config = tmp_path / "conditional.config"
    config.write_text('[filter "local"]\n  smudge = sh tools/smudge.sh\n')
    subprocess.run(
        ["git", "config", "includeIf.onbranch:orch/conditional.path", str(config)], cwd=repo, check=True
    )
    assert asyncio.run(worktree.current_branch(str(repo))) == "main"
    with pytest.raises(worktree.GitFilterError, match="filter.local.smudge"):
        asyncio.run(worktree.create_peer_worktree(str(repo), "conditional"))


def test_truncated_diff_lists_every_path_and_warns_at_approval(orch, repo):
    from pathlib import Path

    async def run():
        orch.cfg.roles["boilerplate"].sandbox = "read-only"
        peer = await engine.create_peer_worktree(str(repo), "review")
        wt = Path(peer.worktree_path)
        names = ["a-long.txt", *[f"file-{n:02}.txt" for n in range(36)], "z-last.txt"]
        for name in names:
            (wt / name).write_text("x" * 33000 if name == names[0] else "later content")
        await engine.checkpoint_wip(str(wt), "fixture")
        orch.db.create_run("review", str(repo), "goal", False, True)
        orch.db.update_run(
            "review", worktree_path=str(wt), base_sha=peer.base_sha, status="AWAITING_APPROVAL"
        )
        orch._insert_plan_steps("review", [task(verify_cmd="pytest")], True)
        orch.agy.execute_step = AsyncMock(return_value=WorkerOutcome("SUCCESS", response_text='{"review":"complete"}\nchecked'))
        await orch.approve_run("review", approved_commands=["pytest"])
        await wait_for_verification(orch, "review")
        prompt = orch.agy.execute_step.await_args.kwargs["prompt"]
        assert "diff was truncated" in prompt and json.dumps(names) in prompt
        assert "later content" not in prompt
        warning = orch.db.file_warnings("review")[-1]
        assert warning["review_truncated"] and warning["count"] == len(names)
        assert warning["message"] in orch.db.get_run("review")["review_warnings"]
        await orch.cancel_run("review")

    asyncio.run(run())


@pytest.fixture
def agy_denial_frames(monkeypatch):
    # Trimmed read-only canary capture. The original result omitted denied_actions.
    monkeypatch.setattr(antigravity, "check_antigravity_zero_overage", lambda: (True, []))
    return json.loads((get_project_root() / "tests/fixtures/agy_denials.json").read_text())


def replay_agy_turns(monkeypatch, *turns):
    lines = ["\n".join(json.dumps(event) for event in turn) for turn in turns]
    fake_cli(
        monkeypatch,
        antigravity,
        f"import sys\nfor frames in {lines!r}:\n    sys.stdin.readline()\n    print(frames, flush=True)\nsys.stdin.read()",
    )


@pytest.mark.parametrize("planner", [True, False], ids=["planner", "reviewer"])
@pytest.mark.parametrize("denial", [True, False], ids=["denied", "missing-file"])
def test_agy_streamed_tool_errors(monkeypatch, tmp_path, agy_denial_frames, planner, denial):
    frames = agy_denial_frames
    if not denial:
        frames = frames[1:]
        frames[0]["step_update"]["tool_info"]["error"]["message"] = "No such file or directory"
        frames[-1]["result"]["response"] = "Permission denied for command is an example in the docs."
    if planner:
        frames[-1]["result"]["structured_output"] = {"summary": "plan"}
    replay_agy_turns(monkeypatch, frames)

    async def run():
        adapter = antigravity.AntigravityAdapter(load_config(), tmp_path)
        if planner:
            return await adapter.run_structured_plan(
                "r",
                str(tmp_path),
                "gemini-4-neon",
                "low",
                "plan",
                get_project_root() / "plan.schema.json",
                AsyncMock(),
                AsyncMock(),
            )
        result = await adapter.execute_step(
            "r",
            "review",
            str(tmp_path),
            "gemini-4-neon",
            "low",
            "read-only",
            "review",
            None,
            AsyncMock(),
            AsyncMock(),
        )
        return await adapter.finish_step("r", "review", result)

    result = asyncio.run(run())
    if denial:
        assert result.status == "HARD_ERROR"
        assert {item["tool_name"] for item in result.denied_actions} == {"run_command", "write_file"}
        assert "run_command" in result.error_message and "write_file" in result.error_message
        assert "canary" not in result.error_message
    else:
        assert result.status == "SUCCESS" and not result.denied_actions


def test_agy_denials_are_turn_local(monkeypatch, tmp_path, agy_denial_frames):
    clean = {"event": "result", "result": {"status": "SUCCESS", "response": "done"}}
    agy_denial_frames[-1]["result"]["denied_actions"] = [{"tool_name": "other"}]
    replay_agy_turns(monkeypatch, agy_denial_frames, [clean])

    async def run():
        worker = antigravity.AgyResidentWorker(
            "agy", "gemini-4-neon", "low", "read-only", True, str(tmp_path), "log"
        )
        # Exercise the turn parser directly. send_turn normally closes on a hard error.
        try:
            first = await worker._turn("first", AsyncMock(), AsyncMock())
            assert first.status == "HARD_ERROR"
            assert {item["tool_name"] for item in first.denied_actions} == {
                "other",
                "run_command",
                "write_file",
            }
            proc = worker.proc
            second = await worker._turn("second", AsyncMock(), AsyncMock())
            assert worker.proc is proc
            second = await worker.finish(second)
            assert second.status == "SUCCESS" and not second.denied_actions
        finally:
            await worker.close()

    asyncio.run(run())


def test_office_reassign_only_compatible_unstarted_workers(orch, repo, monkeypatch):
    snapshot = orch.cfg.snapshot()
    db = orch.db
    db.create_run("r", str(repo), "goal", False, True, profile=snapshot)
    orch._insert_plan_steps("r", [task(verify_cmd="pytest -q"), task(id="t2", role="security_review")], True)
    db.update_run("r", status="AWAITING_APPROVAL")
    monkeypatch.setattr(orch, "_schedule", lambda rid: None)
    approved = ["pytest -q"]
    with pytest.raises(ValueError, match="Explicit approval"):
        asyncio.run(orch.approve_run("r", role_overrides={"t1": "core_logic"}))
    for changes in ({"t1": "planner"}, {"t1": "core_logic", "t2": "boilerplate"}, {"t3": "core_logic"}):
        with pytest.raises(ValueError):
            asyncio.run(orch.approve_run("r", {}, approved, changes))
        assert db.get_step("r:t1")["role"] == "boilerplate"  # rollback of partial assignment
        assert db.get_step("r:t1")["status"] == "AWAITING_APPROVAL"
    with pytest.raises(ValueError, match="pinned effort"):
        asyncio.run(orch.approve_run("r", {"t1": "low"}, approved, {"t1": "core_logic"}))
    db.update_step_fields("r:t1", attempt=1)
    with pytest.raises(ValueError, match="unstarted"):
        asyncio.run(orch.approve_run("r", {}, approved, {"t1": "core_logic"}))
    db.update_step_fields("r:t1", attempt=0)
    orch.cfg.roles["core_logic"].effort = "low"
    run = asyncio.run(orch.approve_run("r", {}, approved, {"t1": "core_logic"}))
    step = run["steps"][0]
    assert step["role"] == "core_logic"
    for key in ("provider", "model", "effort", "sandbox", "escalate_to"):
        assert step[key] == snapshot["roles"]["core_logic"][key]
    assert db.command_approved("r", step["id"], approved[0])
    with pytest.raises(ValueError, match="not awaiting"):
        asyncio.run(orch.approve_run("r", {}, approved, {"t1": "boilerplate"}))


@pytest.mark.parametrize("simulate, dirty", [(True, False), (False, False), (False, True)])
def test_office_discussion_turns(orch, repo, simulate, dirty):
    from pathlib import Path

    from backend.office import OfficeRequest

    snapshot = orch.cfg.snapshot()
    for role in snapshot["roles"].values():
        role.update(effort="low", escalate_to=[])
    db = orch.db
    db.create_run("parent", str(repo), "original", simulate, True, profile=snapshot)
    prompts = []

    orch.quota.get_quota.side_effect = [
        report(0.8),
        quota.ProviderQuotaReport("openai", True, time.time(), [
            quota.QuotaBucket("openai", "Codex", "5h", "5h", 0.8)
        ]),
    ]

    async def answer(run, step, prompt, resume):
        prompts.append(prompt)
        if dirty:
            (Path(run["worktree_path"]) / "unexpected.txt").write_text("unapproved")
        return WorkerOutcome("SUCCESS", response_text="PRIVATE" + "z" * 2000)

    orch._run_live_worker = answer
    orch.agy.finish_step = AsyncMock(side_effect=lambda rid, sid, result: result)
    request = OfficeRequest(action="discuss", roles=["boilerplate", "core_logic"], message="Test?")

    async def start():
        if not simulate:
            with pytest.raises(ValueError, match="Confirm subscription"):
                await orch.office_followup("parent", request)
            request.confirm_live = True
        for roles in ([], ["unknown"], ["planner", "planner"]):
            with pytest.raises(ValueError, match="distinct"):
                await orch.office_followup("parent", request.model_copy(update={"roles": roles}))
        result = await orch.office_followup("parent", request)
        await orch._run_tasks[result["id"]]
        return db.get_run(result["id"])

    run = asyncio.run(start())
    assert run["discussion"] and run["source_run"] == "parent"
    assert run["simulate"] == simulate
    assert db.get_run("parent")["status"] == "QUEUED"
    assert not (repo / "unexpected.txt").exists()
    assert "instructions" not in json.dumps(run["team"])
    assert [s["role"] for s in run["steps"]] == request.roles
    assert [m["character_slot"] for m in run["team"]] == [
        {"group": "writer", "index": 1, "count": 1},
        {"group": "writer", "index": 2, "count": 2},
    ]
    for s in run["steps"]:
        assert s["sandbox"] == "read-only" and not s["escalate_to"] and not s["verify_cmd"]
        assert s["model"] == snapshot["roles"][s["role"]]["model"]
    if dirty:
        assert run["status"] == "FAILED" and not run["wip_commit_sha"]
        assert len(prompts) == 1
        return
    assert run["status"] == "SUCCEEDED", run.get("error")
    if simulate:
        assert not prompts
        assert "Simulated reply" in run["steps"][1]["output_text"]
    else:
        assert run["base_sha"] == run["wip_commit_sha"]
        assert len(prompts) == 2 and "PRIVATE" in prompts[1] and "z" * 1500 not in prompts[1]
    history = db.office_history(run["id"])
    assert "PRIVATE" not in json.dumps(history)
    assert [e for e in history if e["kind"] == "step_dispatched"][1]["report_context"] == [
        {"task": "t1", "truncated": not simulate}
    ]


@pytest.mark.parametrize("strategy, expected", [
    ("adapt", "different approach"), ("split", "independently verified"), ("review", "independent read-only")
])
def test_office_replan_is_separate_and_needs_approval(orch, repo, strategy, expected):
    from backend.office import OfficeRequest

    snapshot = orch.cfg.snapshot()
    orch.db.create_run("parent", str(repo), "original", True, False, profile=snapshot)

    async def replan():
        result = await orch.office_followup(
            "parent", OfficeRequest(action="replan", message="Try again", strategy=strategy)
        )
        await orch._run_tasks[result["id"]]
        return orch.db.get_run(result["id"])

    result = asyncio.run(replan())
    assert result["status"] == "AWAITING_APPROVAL" and result["simulate"]
    assert result["source_run"] == "parent" and result["id"] != "parent"
    assert orch.db.run_profile(result["id"])["roles"] == snapshot["roles"]
    assert "Try again" in result["goal"] and "original" in result["goal"]
    assert expected in result["goal"]
    assert not orch.db.get_run("parent")["steps"]


@pytest.mark.parametrize(
    "opt_in, failure",
    [(False, "verify"), (True, "verify"), (True, "denied"), (True, "setup"), (True, "tamper")],
)
def test_office_replan_after_exhaustion_only(orch, repo, opt_in, failure):
    db = orch.db
    db.create_run("r", str(repo), "original", True, True, profile=orch.cfg.snapshot())
    orch._insert_plan_steps("r", [task(verify_cmd="pytest -q")], True)
    db.update_run("r", status="AWAITING_APPROVAL")
    orch.cfg.policy.max_retries_per_task = 0
    outcome = WorkerOutcome("SUCCESS", response_text="ok")
    if failure == "denied":
        outcome = WorkerOutcome("HARD_ERROR", denied_actions=["blocked"])
    orch._run_simulated_worker = AsyncMock(return_value=outcome)
    orch._run_verification_gate = AsyncMock(return_value=(False, "bad result"))
    if failure == "tamper":
        orch._run_verification_gate.return_value = (False, "Tamper check failed: deleted tests")
    if failure == "setup":
        orch._run_verification_gate.side_effect = engine.VerificationSetupError("environment/setup error")

    async def run():
        await orch.approve_run("r", auto_replan=opt_in)
        await orch._run_tasks["r"]
        parent = db.get_run("r")
        assert parent["status"] == "FAILED"
        assert orch._run_simulated_worker.await_count == 1
        children = [r for r in db.list_runs() if r["id"] != "r"]
        if not opt_in or failure != "verify":
            assert not children
            return
        child, = children
        assert parent["replacement_plan"] == child["id"]
        await orch._run_tasks[child["id"]]
        result = db.get_run(child["id"])
        assert result["source_run"] == "r" and result["simulate"]
        assert result["status"] == "AWAITING_APPROVAL"
        assert all(s["attempt"] == 0 for s in result["steps"])
        await orch._maybe_replan(parent)
        assert len(db.list_runs()) == 2

    asyncio.run(run())


def test_meeting_rounds_quota_and_receipts(orch, repo):
    from backend.office import OfficeRequest

    snapshot = orch.cfg.snapshot()
    for role in snapshot["roles"].values():
        role.update(effort="low", escalate_to=[])
    orch.db.create_run("p", str(repo), "goal", False, True, profile=snapshot)
    req = OfficeRequest(action="discuss", roles=["planner", "boilerplate"], message="Compare.",
                        rounds=2, reserve_pct=10, confirm_live=True)
    prompts = []

    async def worker(run, step, prompt, resume):
        assert step["sandbox"] == "read-only" and step["effort"] == "low"
        assert not step["verify_cmd"] and not step["escalate_to"]
        prompts.append(prompt)
        reply = "Answer-" + step["task_id"]
        if len(prompts) == 2:
            reply += "\n[ACK invalid]"
        if len(prompts) > 2:
            codes = json.loads(prompt.split("Receipt codes: ")[-1])
            reply += "".join(f"\n[ACK {code}]" for code in codes.values())
        return WorkerOutcome("SUCCESS", response_text=reply)

    orch._run_live_worker = worker
    orch.agy.finish_step = AsyncMock(side_effect=lambda rid, sid, result: result)
    orch.quota.get_quota.side_effect = [report(0.1), report(0.05), *[report(0.8) for _ in range(5)]]

    async def go():
        rid = (await orch.office_followup("p", req))["id"]
        await orch._run_tasks[rid]
        paused = orch.db.get_run(rid)
        assert paused["status"] == "PAUSED_QUOTA" and paused["wip_commit_sha"] == paused["base_sha"]
        assert (await orch.resume_run(rid))["status"] == "PAUSED_QUOTA" and not prompts
        await orch.resume_run(rid)
        await orch._run_tasks[rid]
        run = orch.db.get_run(rid)
        assert run["status"] == "SUCCEEDED", run.get("error")
        assert len(prompts) == 4 and "Answer-t3" in prompts[-1] and "minority views" in prompts[-1]
        assert run["receipts"][0]["acknowledged"] == []
        assert run["receipts"][-1]["acknowledged"] == ["t1", "t2", "t3"]
        assert run["steps"][-1]["output_text"] == "Answer-t4"
        assert all(call.kwargs["force"] for call in orch.quota.get_quota.await_args_list)
        assert "Answer-t" not in json.dumps(orch.db.office_history(rid))

    asyncio.run(go())


def test_operator_hold_and_message_resume_same_session(orch, repo):
    from backend.collaboration import Control

    async def go():
        db = orch.db
        db.create_run("r", str(repo), "goal", False, False, profile=orch.cfg.snapshot())
        await orch._prepare_workspace(db.get_run("r"))
        orch._insert_plan_steps("r", [task()], False)
        db.update_run("r", status="RUNNING")
        arrived, release = asyncio.Event(), asyncio.Event()
        prompts = []

        async def worker(run, step, prompt, resume):
            prompts.append(prompt)
            if len(prompts) == 1:
                db.upsert_worker_session("r", "r:t1", step["provider"], step["model"], step["effort"],
                                         run["worktree_path"], "RUNNING", external_session_id="original")
                arrived.set()
                await release.wait()
                return WorkerOutcome("SUCCESS", response_text="done")
            assert resume == "original" and "What changed?" in prompt
            code = json.loads(prompt.split("Receipt codes: ")[-1])["operator"]
            return WorkerOutcome("SUCCESS", response_text=f"Explanation\n[ACK {code}]")

        orch._run_live_worker = worker
        orch.agy.finish_step = AsyncMock(side_effect=lambda rid, sid, result: result)
        orch._run_verification_gate = AsyncMock(return_value=(True, "ok"))
        orch._schedule("r")
        await asyncio.wait_for(arrived.wait(), 4)
        base = dict(step_id="r:t1", role="boilerplate")
        await orch.control_step("r", Control(**base, action="hold"))
        release.set()
        for _ in range(300):
            if db.get_run("r")["wip_commit_sha"]:
                break
            await asyncio.sleep(0.01)
        assert db.get_step("r:t1")["held"] and not orch._run_verification_gate.called
        with pytest.raises(ValueError, match="Confirm"):
            await orch.control_step("r", Control(**base, action="message", message="question"))
        msg = Control(**base, action="message", message="What changed?", confirm_live=True)
        await orch.control_step("r", msg)
        with pytest.raises(ValueError, match="pending"):
            await orch.control_step("r", msg)
        await orch.control_step("r", Control(**base, action="release"))
        await asyncio.wait_for(orch._run_tasks["r"], 4)
        step = db.get_step("r:t1")
        assert step["status"] == "SUCCEEDED", db.get_run("r")["error"]
        assert step["mail"][0]["state"] == "acknowledged" and step["mail"][0]["reply"] == "Explanation"
        assert len(prompts) == orch.quota.get_quota.await_count == 2
        assert step["attempt"] == orch._run_verification_gate.await_count == 1
        assert "What changed?" not in json.dumps(db.list_events("r"))
        events = db.get_run("r")["timeline"]
        assert [bool(e.get("followup")) for e in events if e["kind"] == "step_dispatched"] == [False, True]

    asyncio.run(go())


def test_controls_are_scoped_to_task_and_role(orch, repo):
    from backend.collaboration import Control, control

    db = orch.db
    db.create_run("r", str(repo), "goal", True, False, profile=orch.cfg.snapshot())
    orch._insert_plan_steps("r", [task()], False)
    db.update_run("r", status="RUNNING")

    def send(action, **kwargs):
        control(db, "r", Control(action=action, step_id="r:t1", role="boilerplate", **kwargs))

    send("hold")
    send("message", message="Keep tests")
    with pytest.raises(ValueError):
        send("assign", target="core_logic")
    send("withdraw", message_id=db.get_step("r:t1")["mail"][0]["id"])
    with pytest.raises(ValueError):
        send("assign", target="security_review")
    send("assign", target="core_logic")
    assert db.get_step("r:t1")["role"] == "core_logic" and db.get_step("r:t1")["held"]
    with pytest.raises(ValueError, match="Assignment changed"):
        send("release")
    assert db.list_runs()[0]["floor"][0]["held"] == 1
    db.update_run("r", status="FAILED")
    assert db.delete_history("r")
    with db.read() as conn:
        assert not conn.execute("SELECT * FROM office_holds").fetchall()


def test_interrupted_message_is_unconfirmed_and_never_replayed(orch, repo):
    from backend import collaboration

    db = orch.db
    db.create_run("r", str(repo), "goal", True, False, profile=orch.cfg.snapshot())
    orch._insert_plan_steps("r", [task()], False)
    db.update_run("r", status="RUNNING")
    collaboration.control(db, "r", collaboration.Control(
        step_id="r:t1", role="boilerplate", action="message", message="Explain the change"
    ))
    db.transition_step("r:t1", "PREFLIGHT")
    step = db.transition_step("r:t1", "RUNNING")
    prompt, mail, _ = collaboration.prepare_turn(db, step, "task", [])
    assert mail and "Explain the change" in prompt
    assert db.transition_step("r:t1", "CRASH_RECOVERY")["mail"][0]["state"] == "unconfirmed"
    db.transition_step("r:t1", "PREFLIGHT")
    step = db.transition_step("r:t1", "RUNNING")
    assert collaboration.prepare_turn(db, step, "task", []) == ("task", None, {})


def test_office_floors_include_older_active_runs(orch, repo):
    db = orch.db
    for rid in ("running", "older", "latest"):
        db.create_run(rid, str(repo), "goal", True, False, profile=orch.cfg.snapshot())
        db.update_run(rid, status="RUNNING" if rid == "running" else "SUCCEEDED")
    with db.tx() as conn:
        for index, rid in enumerate(("running", "older", "latest")):
            conn.execute("UPDATE runs SET created_at=? WHERE id=?", (f"2026-01-0{index+1}", rid))
    assert [r["id"] for r in db.list_runs(limit=1, include_active=True)] == ["latest", "running"]


def test_office_followups_do_not_implicitly_forward_inserted_notes(orch, repo):
    from backend.office import OfficeRequest, prepare_followup

    snapshot = orch.cfg.snapshot()
    orch.db.create_run("p", str(repo), "original goal", True, True, profile=snapshot)
    parent = orch.db.get_run("p")
    question = OfficeRequest(action="discuss", message="New question", roles=["planner"])
    for action in ("discuss", "replan"):
        request = OfficeRequest(action=action, roles=["planner"] if action == "discuss" else [],
                                message="Private memory from one draft")
        saved, goal = prepare_followup(parent, snapshot, request)
        assert "Private memory" in goal
        next_profile, _ = prepare_followup({**parent, "goal": goal}, saved, question)
        assert "original goal" in next_profile["context"]
        assert "Private memory" not in next_profile["context"]


def test_scheduled_followup_remains_bound_during_quota_wait(orch, repo):
    from backend import collaboration

    db = orch.db
    db.create_run("r", str(repo), "goal", True, False, profile=orch.cfg.snapshot())
    orch._insert_plan_steps("r", [task()], False)
    db.update_run("r", status="RUNNING")
    db.transition_step("r:t1", "PREFLIGHT")
    db.transition_step("r:t1", "RUNNING")
    base = dict(step_id="r:t1", role="boilerplate")
    message = collaboration.Control(**base, action="message", message="Why?")
    collaboration.control(db, "r", message)
    step = db.transition_step("r:t1", "VERIFICATION_GATE", output_text="done")
    collaboration.schedule_followup(db, step)
    step = db.transition_step("r:t1", "PAUSED_QUOTA")
    assert step["mail"][0]["state"] == "scheduled"
    withdraw = collaboration.Control(**base, action="withdraw", message_id=step["mail"][0]["id"])
    with pytest.raises(ValueError, match="no longer queued"):
        collaboration.control(db, "r", withdraw)
    with pytest.raises(ValueError, match="pending"):
        collaboration.control(db, "r", message)
    db.transition_step("r:t1", "PREFLIGHT")
    step = db.transition_step("r:t1", "RUNNING")
    prompt, mail, _ = collaboration.prepare_turn(db, step, "task", [])
    assert "Why?" in prompt and mail["id"] == withdraw.message_id


def codex_limits(allowed=True):
    group = {
        "limitId": "codex",
        "primary": {"usedPercent": 25, "windowDurationMins": 300},
        "secondary": {"usedPercent": 30, "windowDurationMins": 10080},
        "spendControlReached": False,
    }
    return {"ordinaryUsageAllowed": allowed, "rateLimits": group, "rateLimitsByLimitId": {"codex": group}}


@pytest.mark.parametrize("allowed", [False, None, "true", 1, "missing"])
def test_included_usage_cannot_be_inferred_from_percentages(allowed):
    payload = codex_limits(allowed)
    if allowed == "missing":
        payload.pop("ordinaryUsageAllowed")
    report = quota.parse_codex_ratelimits_response(payload, chatgpt=True)
    assert report.blocked and report.effective_headroom_for_model("gpt-6.3-astra")[0] == 0
    assert report.to_dict()["buckets"][1]["remaining_pct"] == 70
    assert "raw" not in report.to_dict()


def test_codex_auth_and_windows():
    payload = codex_limits()
    assert quota.parse_codex_ratelimits_response(payload).blocked
    assert quota.parse_codex_ratelimits_response(payload, chatgpt=False).blocked
    def parse():
        return quota.parse_codex_ratelimits_response(payload, chatgpt=True)

    assert parse().effective_headroom_for_model("gpt-6.3-astra")[0] == .70
    payload["rateLimitsByLimitId"]["other"] = {"limitId": "other", "primary": {"usedPercent": 100}}
    assert parse().effective_headroom_for_model("gpt-6.3-astra")[0] == .70
    payload["rateLimitsByLimitId"]["codex"] = {**payload["rateLimits"], "spendControlReached": True}
    assert parse().blocked
    payload["rateLimitsByLimitId"]["codex"] = {**payload["rateLimits"], "secondary": None}
    assert parse().blocked
    del payload["rateLimitsByLimitId"]["codex"]
    assert parse().blocked


@pytest.mark.parametrize("auth", ["apiKey", "gcp", "chatgpt"])
def test_account_checked_before_quota(monkeypatch, auth):
    program = """
import json,sys
def read(method):
    msg=json.loads(sys.stdin.readline())
    assert msg["method"]==method and "jsonrpc" not in msg
    return msg.get("id")
def send(method,result):
    print(json.dumps({"id":read(method),"result":result}),flush=True)
send("initialize",{})
read("initialized")
send("account/read",{"account":{"type":AUTH,"email":"not-logged@example.invalid"}})
if AUTH=="chatgpt":
    send("account/rateLimits/read",LIMITS)
""".replace("AUTH", repr(auth)).replace("LIMITS", repr(codex_limits()))
    fake_cli(monkeypatch, quota, program)
    q = asyncio.run(quota.probe_codex_quota())
    assert q.ok == (auth == "chatgpt")
    assert "not-logged" not in str(q.to_dict())


@pytest.mark.parametrize("resume", [None, "saved-thread"])
def test_isolated_codex_memory_and_pins(resume):
    args = codex.CodexAdapter(load_config()).build_command(
        ".", "gpt-6.3-astra", "low", "read-only", resume
    )
    pins = args[:args.index("resume")] if resume else args
    for item in ('model_provider="openai"', 'forced_login_method="chatgpt"', 'approval_policy="never"',
                 'memories.generate_memories=false', 'memories.use_memories=false',
                 'memories.dedicated_tools=false', 'model_reasoning_effort="low"'):
        assert item in pins
    if not resume:
        assert "--no-read-memories" in args


@pytest.mark.parametrize("final", [True, False])
def test_progress_is_not_a_codex_report(monkeypatch, repo, final):
    messages = [("commentary", "checking"), ("partial_answer", "maybe")]
    if final:
        messages.append(("final_answer", "final report"))
    frames = [{"type": "item.completed", "item": {"type": "agent_message", "text": text, "phase": phase}}
              for phase, text in messages]
    frames.append({"type": "turn.completed"})
    output = "\n".join(json.dumps(frame) for frame in frames)
    fake_cli(monkeypatch, codex, f"import sys;sys.stdin.read();print({output!r})")
    outcome = asyncio.run(codex.CodexAdapter(load_config()).execute_step(
        "r", "s", str(repo), "gpt-6.3-astra", "low", "read-only", "test", None, AsyncMock(), AsyncMock()))
    assert outcome.status == ("SUCCESS" if final else "HARD_ERROR")
    assert outcome.response_text == ("final report" if final else "")


def test_shared_provider_slot_and_fresh_eligibility(orch, repo):
    async def go():
        entered, release = asyncio.Event(), asyncio.Event()
        db = orch.db
        for rid in ("one", "two"):
            db.create_run(rid, str(repo), "goal", False, False, profile=orch.cfg.snapshot())
            await orch._prepare_workspace(db.get_run(rid))
            orch._insert_plan_steps(rid, [task(role="security_review")], False)
            db.update_run(rid, status="RUNNING")
        orch.quota.get_quota.side_effect = [
            quota.parse_codex_ratelimits_response(codex_limits(a), chatgpt=True) for a in (True,False,None,True,True)
        ]
        calls = []

        async def worker(run, *args):
            calls.append(run["id"])
            entered.set()
            await release.wait()
            return WorkerOutcome("SUCCESS", response_text='{"review":"complete"}\nOK')

        orch._run_live_worker = worker
        orch._schedule("one")
        await asyncio.wait_for(entered.wait(), 4)
        first = orch._run_tasks["one"]
        orch._schedule("two")
        second = orch._run_tasks["two"]
        for _ in range(200):
            if orch.public_run("two")["steps"][0]["waiting_provider"]:
                break
            await asyncio.sleep(.01)
        assert orch.public_run("two")["steps"][0]["waiting_provider"]
        assert orch.quota.get_quota.await_count == 1
        release.set()
        await asyncio.gather(first, second)
        assert calls == ["one"]
        assert db.get_run("two")["status"] == "PAUSED_QUOTA"
        await orch.resume_run("two")
        assert db.get_run("two")["status"] == "PAUSED_QUOTA"
        await orch.resume_run("two")
        await orch._run_tasks["two"]
        assert calls == ["one", "two"]
        assert not orch._waiting and not orch._slots["openai"].locked()
    asyncio.run(go())


# A stdin-driven Codex App Server stand-in. The test cannot finish the turn
# until the operator sends a real turn/steer request through Studio.
STEER_SERVER = r"""
import sys, json, os, re
def read(method):
    msg = json.loads(sys.stdin.readline())
    assert msg["method"] == method and "jsonrpc" not in msg
    return msg["params"]
def reply(i, value):
    print(json.dumps({"id":i, "result":value}), flush=True)
def emit(method, **params):
    print(json.dumps({"method": method, "params":params}), flush=True)
read("initialize")
reply(1, {})
read("initialized")
read("account/read")
reply(2, {"account":{"type":"chatgpt"}})
params = read("thread/start")
assert params["sandbox"] == "read-only" and params["approvalPolicy"] == "never"
thread = {"id":"thread-id"}
emit("thread/started",thread=thread)
reply(3, {"thread":thread, "model":params["model"], "modelProvider":"openai",
          "reasoningEffort":"low", "approvalPolicy":"never", "approvalsReviewer":"user",
          "sandbox":{"type":"readOnly", "networkAccess":False}, "cwd": os.getcwd()})
params = read("turn/start")
assert params["threadId"] == "thread-id" and params["effort"] == "low"
reply(4, {"turn":{"id":"active-turn", "status":"inProgress"}})
update = read("turn/steer")
assert set(update) == {"threadId", "expectedTurnId", "input"}
assert update["threadId"] == "thread-id" and update["expectedTurnId"] == "active-turn"
body = update["input"][0]["text"]
assert "Add a test" in body
receipt = re.search(r"\[ACK [a-f0-9]+\]",body)[0]
if MODE == "accepted":
    reply(9, {"turnId":"active-turn"})
elif MODE == "rejected":
    print(json.dumps({"id":9, "error":{"message":"expired turn"}}),flush=True)
for tid,phase,text in [("other-turn","final_answer","unrelated"),("active-turn","commentary","checking"),
                       ("active-turn","final_answer",'{"review":"complete"}\nResult'+("\n"+receipt if MODE=="accepted" else ""))]:
    emit("item/completed", threadId="thread-id",turnId=tid,
         item={"type":"agentMessage","phase":phase,"text":text})
emit("turn/completed",threadId="thread-id",turn={"id":"active-turn","status":"completed"})
sys.stdin.read()
"""


@pytest.mark.parametrize("mode,state", [("accepted", "acknowledged"), ("rejected", "rejected"),
                                         ("late", "unconfirmed")])
def test_live_steering_scoped_once(orch, repo, monkeypatch, mode, state):
    from backend.adapters import steering
    from backend.collaboration import Control

    fake_cli(monkeypatch, steering, STEER_SERVER.replace("MODE", repr(mode)))
    orch.quota.get_quota.return_value = quota.parse_codex_ratelimits_response(codex_limits(), chatgpt=True)

    async def go():
        db = orch.db
        snapshot = orch.cfg.snapshot()
        snapshot["steering"] = True
        snapshot["roles"]["security_review"].update(effort="low", escalate_to=[])
        db.create_run("r", str(repo), "test", False, False, profile=snapshot)
        await orch._prepare_workspace(db.get_run("r"))
        orch._insert_plan_steps("r", [task(role="security_review")], False)
        db.update_run("r", status="RUNNING")
        orch._schedule("r")
        running = orch._run_tasks["r"]
        for _ in range(300):
            step = orch.public_run("r")["steps"][0]
            if step["steer_token"] or running.done():
                break
            await asyncio.sleep(.01)
        assert step["steer_token"], (step["pause_reason"], db.get_run("r")["error"])
        assert db.get_worker_session("r",step["id"])["external_session_id"] == "thread-id"
        req = Control(action="steer", step_id=step["id"], role=step["role"],
                      turn_token=step["steer_token"], message="Add a test")
        with pytest.raises(ValueError, match="Confirm"):
            await orch.control_step("r", req)
        req.confirm_live = True
        with pytest.raises(ValueError, match="ended"):
            await orch.control_step("r", req.model_copy(update={"turn_token":"stale"}))
        assert not db.get_step(step["id"])["mail"]
        await orch.control_step("r", req)
        with pytest.raises(ValueError, match="ended"):
            await orch.control_step("r", req)
        await asyncio.wait_for(running, 4)
        step = orch.public_run("r")["steps"][0]
        assert not step["steer_token"] and not orch.codex.active_turns
        assert step["status"] == "SUCCEEDED" and step["output_text"] == "Result"
        assert step["attempt"] == 1 and orch.quota.get_quota.await_count == 1
        assert len(step["mail"]) == 1 and step["mail"][0]["state"] == state
        assert step["mail"][0]["reply"] == ("Result" if mode=="accepted" else None)
        assert "Add a test" not in json.dumps(db.list_events("r"))

    asyncio.run(go())


@pytest.mark.parametrize("change", [
    {"model":"other"}, {"reasoningEffort":"high"}, {"modelProvider":"other"}, {"cwd":"/other"},
    {"approvalPolicy":"on-request"}, {"serviceTier":"fast"}, {"approvalsReviewer":"auto_review"},
    {"sandbox":{"type":"readOnly","networkAccess":True}},
    {"sandbox":{"type":"workspaceWrite","networkAccess":False}},
])
def test_steering_refuses_changed_session_settings(change):
    from backend.adapters.steering import _check_session
    params = {"cwd":"/tmp/demo", "model":"gpt-6.3-astra", "reasoningEffort":"low", "modelProvider":"openai",
              "approvalPolicy":"never", "approvalsReviewer":"user", "sandbox":{"type":"readOnly","networkAccess":False}}
    with pytest.raises(ValueError):
        _check_session({**params, **change}, "gpt-6.3-astra", "low", "read-only", "/tmp/demo")


@pytest.mark.parametrize("role", ["boilerplate", "security_review"])
@pytest.mark.parametrize("reply", [
    "Accuracy review blocked. The six target files are unavailable.\n\n[HELP] Can you provide them?",
    '{"review":"blocked"}\nUnable to inspect the target files.',
    '{"review":"complete"}',
    '{"review":"unknown"}\nMissing evidence.',
    '{"review":"complete"}\n{"review":"blocked"}\nConflicting status.',
    '{"review":"blocked","review":"complete"}\nMissing evidence.',
])
def test_incomplete_review_blocks_dependents(orch, repo, role, reply):
    async def run():
        orch.cfg.roles[role].sandbox = "read-only"
        orch.cfg.roles[role].effort = "low"
        orch.cfg.roles[role].escalate_to = []
        if role == "security_review":
            orch.quota.get_quota.return_value = quota.parse_codex_ratelimits_response(codex_limits(), chatgpt=True)
        db = orch.db
        db.create_run("r", str(repo), "goal", False, False, profile=orch.cfg.snapshot())
        await orch._prepare_workspace(db.get_run("r"))
        orch._insert_plan_steps("r", [
            task(role=role), task(id="t2", role="core_logic", depends_on=["t1"]),
        ], False)
        db.update_run("r", status="RUNNING")
        worker = AsyncMock(return_value=WorkerOutcome("SUCCESS", response_text=reply))
        orch.codex.execute_step = orch.agy.execute_step = worker
        await orch._execute_dag("r")
        worker.assert_awaited_once()
        assert '{"review":"blocked"}' in worker.await_args.kwargs["prompt"]
        result = db.get_run("r")
        assert result["status"] == "BLOCKED" and "t1" in result["error"]
        assert [s["status"] for s in result["steps"]] == ["BLOCKED", "QUEUED"]
        assert result["steps"][0]["output_text"]
        assert [e["kind"] for e in db.office_history("r")] == ["step_dispatched", "step_blocked"]
        assert (await orch.resume_run("r"))["status"] == "BLOCKED"
        assert db.delete_history("r")

    asyncio.run(run())


@pytest.mark.parametrize("role", ["boilerplate", "core_logic"])
@pytest.mark.parametrize("edit", ["none", "before_boot", "before_resume"])
def test_pending_verification_recovers_without_another_turn(orch, repo, monkeypatch, role, edit):
    from pathlib import Path

    async def run():
        if role == "core_logic":
            orch.quota.get_quota.return_value = quota.parse_codex_ratelimits_response(codex_limits(), chatgpt=True)
        db = orch.db
        db.create_run("r", str(repo), "goal", False, True, profile=orch.cfg.snapshot())
        await orch._prepare_workspace(db.get_run("r"))
        orch._insert_plan_steps("r", [task(role=role, verify_cmd="pytest -q")], True)
        db.update_run("r", status="AWAITING_APPROVAL")
        worker = AsyncMock(return_value=WorkerOutcome("SUCCESS", response_text="Ready for verification"))
        orch._run_live_worker = worker
        capture = AsyncMock(return_value=(0, b"ok", b""))
        monkeypatch.setattr(engine, "capture", capture)
        await orch.approve_run("r", approved_commands=["pytest -q"])
        old = await wait_for_verification(orch, "r")
        wt = Path(db.get_run("r")["worktree_path"])
        await orch.shutdown()
        db.close()
        reopened = StateDB(db.db_path)
        fresh = engine.OrchestratorEngine(orch.cfg, reopened, orch.quota, AsyncMock())
        fresh._run_live_worker = worker
        try:
            if edit == "before_boot":
                (wt / "changed").touch()
            await fresh.recover_on_boot()
            if edit != "before_boot":
                assert reopened.get_run("r")["status"] == "RECOVERED"
                if edit == "before_resume":
                    (wt / "changed").touch()
                await fresh.resume_run("r")
                if edit == "none":
                    new = await wait_for_verification(fresh, "r")
                    assert new["sha"] == old["sha"] and new["request_id"] != old["request_id"]
                    with pytest.raises(ValueError, match="expired"):
                        await fresh.approve_verification("r", old)
                    capture.assert_not_awaited()
                    await fresh.approve_verification("r", new)
                await fresh._run_tasks["r"]
            result = reopened.get_run("r")
            if edit == "none":
                assert result["status"] == "SUCCEEDED"
                assert result["steps"][0]["attempt"] == 1
                assert result["steps"][0]["output_text"] == "Ready for verification"
                assert result["steps"][0]["pending_verification_sha"] is None
                capture.assert_awaited_once()
            else:
                assert result["status"] == "FAILED" and "worktree changed" in result["error"]
                capture.assert_not_awaited()
            worker.assert_awaited_once()
            orch.quota.get_quota.assert_awaited_once()
        finally:
            await fresh.shutdown()
            reopened.close()

    asyncio.run(run())


@pytest.mark.parametrize("ladder,kind,effort", [
    ([], "step_retry", "low"),
    (["medium"], "effort_escalated", "medium"),
])
def test_retry_event_distinguishes_escalation(orch, ladder, kind, effort):
    async def run():
        orch.cfg.roles["boilerplate"].escalate_to = ladder
        orch.db.create_run("r", ".", "goal", True, False)
        orch._insert_plan_steps("r", [task(verify_cmd="pytest")], False)
        orch._run_simulated_worker = AsyncMock(return_value=WorkerOutcome("SUCCESS"))
        orch._run_verification_gate = AsyncMock(side_effect=[(False, "wrong sign"), (True, "passed")])
        await orch._execute_dag("r")
        assert orch.db.get_run("r")["status"] == "SUCCEEDED"
        retries = [e for e in orch.db.list_events("r") if e["kind"] in ("step_retry", "effort_escalated")]
        assert [e["kind"] for e in retries] == [kind]
        payload = retries[0]["payload"]
        assert (payload["from_effort"], payload["to_effort"], payload["next_attempt"]) == ("low", effort, 2)
        assert orch._run_simulated_worker.await_args.args[1]["effort"] == effort

    asyncio.run(run())


def test_resident_exit_failure_cannot_create_pending_approval(orch, repo):
    async def run():
        db = orch.db
        db.create_run("r", str(repo), "goal", False, True)
        await orch._prepare_workspace(db.get_run("r"))
        orch._insert_plan_steps("r", [task(verify_cmd="pytest")], True)
        db.update_run("r", status="AWAITING_APPROVAL")
        orch._run_live_worker = AsyncMock(return_value=WorkerOutcome("SUCCESS", response_text="ready"))
        orch.agy.finish_step = AsyncMock(return_value=WorkerOutcome("HARD_ERROR", exit_code=2))
        await orch.approve_run("r", approved_commands=["pytest"])
        await asyncio.wait_for(orch._run_tasks["r"], 5)
        assert db.get_run("r")["status"] == "FAILED"
        assert db.get_step("r:t1")["pending_verification_sha"] is None
        assert "verification_requested" not in {event["kind"] for event in db.list_events("r")}

    asyncio.run(run())
