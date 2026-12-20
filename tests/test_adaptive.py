import asyncio
import json
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from test_safety import report, task

from backend import adaptive, engine, revisions
from backend.adapters.base import WorkerOutcome
from backend.db import StateDB

pytest_plugins = ["test_safety"]


def discovery(step, reason="Shared interface invalidates migration"):
    return {
        "request_for": f"{step['id']}@{step['dispatch_count']}",
        "outcome": "REPLAN_REQUESTED",
        "reason": reason,
        "evidence": ["Three callers"],
        "affected_tasks": [step["task_id"]],
        "discovered_constraints": ["Compatibility"],
        "recommended_changes": ["Adapter"],
        "work_completed": ["Mapped dependencies"],
        "partial_changes": True,
    }


async def settle(app, rid):
    if rid in app._run_tasks:
        await asyncio.wait_for(app._run_tasks[rid], 10)
    return app.db.get_run(rid)


async def act(app, rid, action="generate", *, wait=True, token=None):
    state = app.db.get_run(rid)["adaptive"]
    version = state["pass"] + 1
    row = app.db.revisions(rid)[-1]
    binding = revisions.digest(state) if action == "generate" else row["binding"]
    commands = adaptive.commands(row["payload"]) if action == "approve" else []
    await app.workflow.act(rid, action, version, token or binding, commands)
    return await settle(app, rid) if wait else app.db.get_run(rid)


async def dry(app, scenario="replan"):
    rid = (await app.launch_run(".", "Check parser", simulate=True, scenario=scenario))["id"]
    await settle(app, rid)
    await app.approve_run(rid)
    assert (await settle(app, rid))["status"] == adaptive.WAITING
    return rid


def test_approval_conflict_and_idempotence(orch):
    async def case():
        rid = await dry(orch)
        state = orch.db.get_run(rid)["adaptive"]
        await asyncio.gather(act(orch, rid), act(orch, rid), return_exceptions=True)
        run = await settle(orch, rid)
        assert run["status"] == adaptive.PROPOSED, run["error"]
        assert run["adaptive"]["pass"] == 1 and len(orch.db.revisions(rid)) == 2
        with pytest.raises(ValueError):
            await act(orch, rid, "approve", token=revisions.digest(state))
        await asyncio.gather(
            act(orch, rid, "approve", wait=False), act(orch, rid, "approve", wait=False)
        )
        final = await settle(orch, rid)
        assert final["status"] == "SUCCEEDED", final["error"]
        assert [s["dispatch_count"] for s in final["steps"]] == [1, 1, 1]
        assert orch.db.get_step(rid + ":t3")["dispatch_count"] == 0
        assert orch.db.get_step(rid + ":t2")["retired"] == 1

    asyncio.run(case())


@pytest.mark.parametrize("other", ["request", "quota", "completed"])
def test_concurrent_readers_and_quota(orch, repo, other):
    async def case():
        orch.cfg.roles["boilerplate"].sandbox = "read-only"
        orch.quota.get_quota.return_value.provider = "openai"
        arrived = asyncio.Barrier(2)
        calls = []
        plan = [
            task(),
            task(id="t2", role="security_review"),
            task(id="t3", role="core_logic", depends_on=["t1"]),
        ]

        async def worker(run, step, prompt, sid):
            if step["task_id"] == "plan":
                return WorkerOutcome("SUCCESS", structured_output={"summary": "test", "tasks": plan})
            calls.append(step["task_id"])
            await asyncio.wait_for(arrived.wait(), 3)
            if step["task_id"] == "t2":
                if other == "quota":
                    return WorkerOutcome("QUOTA_EXHAUSTED", error_message="Quota", exit_code=3)
                if other == "completed":
                    return success({"schema_version": 1, "summary": "Concurrent completion"})
            return WorkerOutcome("SUCCESS", structured_output=discovery(step), exit_code=0)

        orch._run_live_worker = worker
        rid = (await orch.launch_run(str(repo), "goal", require_approval=False))["id"]
        run = await settle(orch, rid)
        assert run["status"] == adaptive.WAITING, run["error"]
        assert len(run["adaptive"]["requests"]) == (2 if other == "request" else 1)
        assert sorted(calls) == ["t1", "t2"]
        assert (
            orch.db.get_step(rid + ":t2")["status"]
            == {"quota": "PAUSED_QUOTA", "completed": "SUCCEEDED", "request": "REPLAN_REQUESTED"}[other]
        )
        assert (await orch.resume_run(rid))["status"] == adaptive.WAITING

    asyncio.run(case())


def test_replan_quota_and_budget(orch):
    async def case():
        rid = await dry(orch, "planner_quota")
        pause = await act(orch, rid)
        assert pause["status"] == adaptive.QUOTA, pause["error"]
        await asyncio.gather(orch.resume_run(rid), orch.resume_run(rid))
        assert (await settle(orch, rid))["status"] == adaptive.PROPOSED
        assert (await act(orch, rid, "approve"))["status"] == "SUCCEEDED"
        rid = await dry(orch, "budget")
        for i in range(2):
            assert (await act(orch, rid))["status"] == adaptive.PROPOSED
            run = await act(orch, rid, "approve")
            assert run["status"] == (adaptive.WAITING if i == 0 else adaptive.LIMIT), run["error"]
        with pytest.raises(ValueError):
            await act(orch, rid)

    asyncio.run(case())


def git(path, *args):
    return subprocess.check_output(["git", *args], cwd=path, text=True).strip()


def configure(orch, repo, monkeypatch):
    import sys

    from backend import runners

    orch.quota.get_quota.return_value.provider = "openai"
    orch.cfg.roles["boilerplate"].sandbox = "read-only"
    argv = [sys.executable, "-c", "assert open('result.txt').read() == 'compatible'"]
    monkeypatch.setattr(runners, "project_runner", lambda path: argv if path == str(repo) else None)
    return runners.label(argv)


def success(data):
    return WorkerOutcome("SUCCESS", response_text=json.dumps(data), structured_output=data, exit_code=0)


@pytest.mark.parametrize("multiple", [False, True])
def test_explorer_to_writer(orch, repo, monkeypatch, multiple):
    """E2E-01/02/08. Capture what the real engine sends to both adapters."""
    command = configure(orch, repo, monkeypatch)

    async def case():
        plan = [task()]
        deps = ["t1"]
        if multiple:
            plan.extend([task(id="t2", role="security_review"), task(id="t3")])
            deps.append("t2")
        plan.append(task(id="t4", role="core_logic", depends_on=deps, verify_cmd="studio-test"))
        plan.append(task(id="t5", role="security_review", depends_on=["t4"]))
        orch.agy.run_structured_plan = AsyncMock(
            return_value=success({"summary": "Inspect", "tasks": plan})
        )
        outbound = {}

        async def reply(**kw):
            step = orch.db.get_step(kw["step_id"])
            tid = step["task_id"]
            wt = Path(kw["worktree_path"])
            outbound[tid] = kw["prompt"]
            if tid == "t4":
                assert not git(wt, "status", "--porcelain")
                (wt / "result.txt").write_text("compatible")
                return success(
                    {"schema_version": 1, "summary": "Implemented", "decisions": ["Retain the adapter"]}
                )
            assert kw["sandbox"] == "read-only"
            return success(
                {
                    "schema_version": 1,
                    "summary": "Explore " + tid,
                    "constraints": [
                        {
                            "t1": "Keep return type",
                            "t2": "Legacy caller",
                            "t3": "UNRELATED",
                            "t5": "Reviewed",
                        }[tid]
                    ],
                }
            )

        orch.agy.execute_step = orch.codex.execute_step = reply
        rid = (await orch.launch_run(str(repo), "Preserve compatibility"))["id"]
        assert (await settle(orch, rid))["status"] == "AWAITING_APPROVAL"
        await orch.approve_run(rid, approved_commands=[command])
        final = await settle(orch, rid)
        assert final["status"] == "SUCCEEDED", final["error"]
        assert "Keep return type" in outbound["t4"] and "UNRELATED" not in outbound["t4"]
        assert ("Legacy caller" in outbound["t4"]) == multiple
        assert "Retain the adapter" in outbound["t5"] and "Keep return type" not in outbound["t5"]
        writer = orch.db.get_step(rid + ":t4")
        assert writer["verification_status"] == "PASSED" and len(writer["supplied"]) == len(deps)
        assert orch.agy.run_structured_plan.await_count == 1
        assert len(orch.db.revisions(rid)) == 1
        prompt = outbound["t4"].encode()
        size = len(prompt.split(b"\nUPSTREAM DEPENDENCY")[0])
        with orch.db.read() as conn:
            storage = conn.execute(
                "SELECT sum(length(cast(handoff_json as blob))) FROM steps WHERE run_id=? AND task_id IN ('t1','t2')",
                (rid,),
            ).fetchone()[0]
        print("dependencies / before / after / stored bytes", len(deps), size, len(prompt), storage)

    asyncio.run(case())


def configure_revision(orch, repo, monkeypatch):
    command = configure(orch, repo, monkeypatch)
    calls = []
    tasks = [
        task(),
        task(id="t2", role="core_logic", depends_on=["t1"]),
        task(id="t3", role="security_review", depends_on=["t2"]),
    ]

    async def planner(*args, **kwargs):
        calls.append("planner")
        if calls.count("planner") == 1:
            return success({"summary": "Goal", "tasks": tasks})
        assert "Shared interface" in args[4] and "Keep compatibility" in args[4]
        assert "replaces" in Path(args[5]).read_text()
        return success(
            {
                "summary": "Adapt for compatibility",
                "tasks": [
                    dict(tasks[1], id="t4", replaces=["t2"], reason="Adapt", verify_cmd="studio-test"),
                    dict(tasks[2], id="t5", replaces=["t3"], reason="Review", depends_on=["t4"]),
                ],
            }
        )

    async def reply(**kwargs):
        wt = Path(kwargs["worktree_path"])
        step = orch.db.get_step(kwargs["step_id"])
        tid = step["task_id"]
        calls.append(tid)
        if tid == "t2":
            (wt / "partial.txt").write_text("partial")
            return success(discovery(step))
        if tid == "t4":
            assert "Keep compatibility" in kwargs["prompt"]
            assert (wt / "partial.txt").read_text() == "partial"
            (wt / "result.txt").write_text("compatible")
        return success({"schema_version": 1, "summary": "Keep compatibility"})

    orch.agy.run_structured_plan = planner
    orch.agy.execute_step = orch.codex.execute_step = reply
    return command, calls


async def launch_revision(orch, repo):
    rid = (await orch.launch_run(str(repo), "Goal"))["id"]
    await settle(orch, rid)
    await orch.approve_run(rid)
    run = await settle(orch, rid)
    assert run["status"] == adaptive.WAITING, run["error"]
    return rid


def test_revision_git_and_approval(orch, repo, monkeypatch):
    """E2E-03/09/10. Partial changes, superseded proposal, stale tab, fresh host authorization."""
    command, calls = configure_revision(orch, repo, monkeypatch)

    async def case():
        base = git(repo, "rev-parse", "HEAD")
        rid = await launch_revision(orch, repo)
        assert calls == ["planner", "t1", "t2"]
        run = await act(orch, rid)
        assert run["status"] == adaptive.PROPOSED, run["error"]
        wt = Path(run["worktree_path"])
        assert git(wt, "show", "HEAD:partial.txt") == "partial"
        row = orch.db.revisions(rid)[-1]
        assert row["payload"]["tasks"][0]["verify_cmd"] == command
        assert calls == ["planner", "t1", "t2", "planner"]
        (wt / "unexpected").touch()
        with pytest.raises(ValueError, match="snapshot|dirty|changes|clean"):
            await act(orch, rid, "approve")
        (wt / "unexpected").unlink()
        with pytest.raises(ValueError, match="commands"):
            await orch.workflow.act(rid, "approve", 2, row["binding"], [])
        assert (await act(orch, rid, "reject"))["status"] == adaptive.REJECTED
        await act(orch, rid)
        with pytest.raises(ValueError):
            await orch.workflow.act(rid, "approve", 2, row["binding"], [command])
        assert calls[-2:] == ["planner", "planner"]
        final = await act(orch, rid, "approve")
        assert final["status"] == "SUCCEEDED", final["error"]
        assert calls == ["planner", "t1", "t2", "planner", "planner", "t4", "t5"]
        assert [r["decision"] for r in orch.db.revisions(rid)] == ["activated", "rejected", "activated"]
        assert orch.db.get_step(rid + ":v3:t4")["verification_status"] == "PASSED"
        assert git(wt, "diff", "--name-only", base, "HEAD").splitlines() == [
            "partial.txt",
            "result.txt",
        ]
        assert git(wt, "rev-list", "--count", base + "..HEAD") == "2"
        assert (
            git(repo, "branch", "--show-current") == "main" and git(repo, "rev-parse", "HEAD") == base
        )
        inspection = await orch.acceptance.inspect(rid)
        assert inspection["summary"]["merge_allowed"], inspection["summary"]

    asyncio.run(case())


async def restart(app):
    await app.shutdown()
    db = StateDB(app.db.db_path)
    fresh = engine.OrchestratorEngine(app.cfg, db, app.quota, AsyncMock())
    fresh.agy.execute_step = app.agy.execute_step
    fresh.agy.run_structured_plan = app.agy.run_structured_plan
    fresh.codex.execute_step = app.codex.execute_step
    await fresh.recover_on_boot()
    assert not fresh._run_tasks
    return fresh


def test_rejected_restart_and_cancel(orch, repo, monkeypatch):
    _, calls = configure_revision(orch, repo, monkeypatch)

    async def case():
        rid = await launch_revision(orch, repo)
        await act(orch, rid)
        run = await act(orch, rid, "reject")
        fresh = await restart(orch)
        assert (await fresh.resume_run(rid))["status"] == adaptive.REJECTED
        assert fresh.db.revisions(rid)[-1]["decision"] == "rejected"
        assert (await fresh.cancel_run(rid))["status"] == "FAILED"
        assert git(run["worktree_path"], "show", "HEAD:partial.txt") == "partial"
        assert calls == ["planner", "t1", "t2", "planner"]
        fresh.db.close()

    asyncio.run(case())


@pytest.mark.parametrize(
    "boundary", ["request", "checkpoint", "authorize", "planning", "proposal", "activated", "executing"]
)
def test_restart_boundaries(orch, repo, monkeypatch, boundary):
    _, calls = configure_revision(orch, repo, monkeypatch)

    async def case():
        blocked = asyncio.Event()

        async def stop(*args, **kwargs):
            blocked.set()
            await asyncio.Event().wait()

        if boundary in {"request", "checkpoint"}:
            if boundary == "request":
                orch.workflow.settle = stop
            else:
                original = orch._checkpoint

                async def checkpoint(run, message):
                    if "before replanning" in message:
                        await stop()
                    return await original(run, message)

                orch._checkpoint = checkpoint
            rid = (await orch.launch_run(str(repo), "goal", require_approval=False))["id"]
            await asyncio.wait_for(blocked.wait(), 4)
        else:
            rid = await launch_revision(orch, repo)
            if boundary == "planning":
                orch.agy.run_structured_plan = stop
                await act(orch, rid, wait=False)
                await asyncio.wait_for(blocked.wait(), 4)
            elif boundary != "authorize":
                await act(orch, rid)
                if boundary == "activated":
                    orch._schedule = lambda *a, **kw: None
                    await act(orch, rid, "approve", wait=False)
                if boundary == "executing":
                    orig = orch.codex.execute_step
                    orch.codex.execute_step = stop
                    await act(orch, rid, "approve", wait=False)
                    await asyncio.wait_for(blocked.wait(), 4)
                    orch.codex.execute_step = orig
        record = orch.db.get_step(rid + ":t1")["handoff"]
        fresh = await restart(orch)
        run = fresh.db.get_run(rid)
        assert record and fresh.db.get_step(rid + ":t1")["handoff"] == record
        assert git(run["worktree_path"], "show", "HEAD:partial.txt") == "partial"
        assert "t3" not in calls and "t4" not in calls
        if boundary in {"activated", "executing"}:
            assert (
                run["status"] == "RECOVERED" and fresh.db.revisions(rid)[-1]["decision"] == "activated"
            )
            await asyncio.gather(fresh.resume_run(rid), fresh.resume_run(rid))
            assert (await settle(fresh, rid))["status"] == "SUCCEEDED"
            assert calls.count("t4") == calls.count("t5") == 1
        else:
            expected = {"planning": adaptive.FAILED, "proposal": adaptive.PROPOSED}.get(
                boundary, adaptive.WAITING
            )
            assert run["status"] == expected, run["error"]
            assert (await fresh.resume_run(rid))["status"] == expected
            if expected != adaptive.PROPOSED:
                if boundary == "planning":
                    _, retry_calls = configure_revision(fresh, repo, monkeypatch)
                    retry_calls.append("planner")
                assert (await act(fresh, rid))["status"] == adaptive.PROPOSED
            assert (await act(fresh, rid, "approve"))["status"] == "SUCCEEDED"
        assert calls.count("t1") == 1
        fresh.db.close()

    asyncio.run(case())


def test_planner_headroom_and_resume(orch, repo, monkeypatch):
    _, calls = configure_revision(orch, repo, monkeypatch)

    async def case():
        rid = await launch_revision(orch, repo)
        planner = orch.agy.run_structured_plan

        async def limited(*args, **kwargs):
            await args[7]("conversation-1", None, None)
            return WorkerOutcome("QUOTA_EXHAUSTED", external_session_id="conversation-1", exit_code=3)

        orch.agy.run_structured_plan = limited
        assert (await act(orch, rid))["status"] == adaptive.QUOTA
        fresh = await restart(orch)
        fresh.quota.get_quota.return_value = report(0)
        assert (await fresh.resume_run(rid))["status"] == adaptive.QUOTA
        fresh.quota.get_quota.return_value = report(0.8)
        fresh.quota.get_quota.return_value.provider = "openai"
        fresh.agy.run_structured_plan = AsyncMock(side_effect=planner)
        await asyncio.gather(fresh.resume_run(rid), fresh.resume_run(rid))
        run = await settle(fresh, rid)
        assert run["status"] == adaptive.PROPOSED and run["adaptive"]["pass"] == 1, run["error"]
        assert (
            fresh.agy.run_structured_plan.await_args.kwargs["resume_conversation_id"]
            == "conversation-1"
        )
        assert "t4" not in calls
        assert (await act(fresh, rid, "approve"))["status"] == "SUCCEEDED"
        fresh.db.close()

    asyncio.run(case())


@pytest.mark.parametrize(
    "mode", ["prose", "nested", "invalid", "stale", "denied", "failed", "reviewer", "planner"]
)
def test_controls_are_never_derived_from_text(mode):
    step = {"id": "r:t1", "task_id": "t1", "dispatch_count": 1, "reviewer": False}
    run = {"steps": [step]}
    request = discovery(step)
    outcome = success(request)
    if mode == "prose":
        outcome.structured_output = None
        outcome.response_text = "Example request " + json.dumps(request)
    elif mode == "nested":
        outcome.structured_output = {"summary": json.dumps(request), "schema_version": 1}
    elif mode == "invalid":
        request["approve"] = True
    elif mode == "stale":
        step["dispatch_count"] = 2
    elif mode == "failed":
        outcome.status = "HARD_ERROR"
    elif mode == "denied":
        outcome.denied_actions = [{"command": "write"}]
    elif mode == "reviewer":
        step["reviewer"] = True
    elif mode == "planner":
        step["task_id"] = "plan"
    if mode in {"denied", "stale", "invalid"}:
        with pytest.raises(ValueError):
            adaptive.discovery(run, step, outcome)
    else:
        assert adaptive.discovery(run, step, outcome) is None


def test_atomic_activation_rollback(orch, monkeypatch):
    async def case():
        rid = await dry(orch)
        await act(orch, rid)
        with monkeypatch.context() as patch:

            def interrupt(*args):
                raise RuntimeError("interrupted write")

            patch.setattr(orch.db, "decide_revision", interrupt)
            with pytest.raises(RuntimeError):
                await act(orch, rid, "approve")
        assert orch.db.get_run(rid)["status"] == adaptive.PROPOSED
        assert not orch.db.get_step(rid + ":v2:t11")
        assert not orch.db.get_step(rid + ":t2")["retired"]
        results = await asyncio.gather(
            act(orch, rid, "approve"), act(orch, rid, "reject"), return_exceptions=True
        )
        assert sum(isinstance(result, ValueError) for result in results) == 1
        assert len(orch.db.revisions(rid)) == 2

    asyncio.run(case())


def test_checkpoint_failure(orch, repo, monkeypatch):
    configure_revision(orch, repo, monkeypatch)
    original = orch._checkpoint

    async def fail(run, message):
        if "before replanning" in message:
            raise RuntimeError("unavailable")
        return await original(run, message)

    orch._checkpoint = fail

    async def case():
        rid = (await orch.launch_run(str(repo), "goal", require_approval=False))["id"]
        run = await settle(orch, rid)
        assert run["status"] == "REPLAN_CHECKPOINT_FAILED"
        assert (Path(run["worktree_path"]) / "partial.txt").read_text() == "partial"
        with pytest.raises(ValueError):
            await act(orch, rid)
        await orch.cancel_run(rid)

    asyncio.run(case())


def test_cancel_planner_and_late_completion(orch):
    async def case():
        rid = await dry(orch)
        started = asyncio.Event()
        late = []

        async def block(run, step, *args):
            late.append((run, step))
            started.set()
            await asyncio.Event().wait()

        orch._run_simulated_worker = block
        await act(orch, rid, wait=False)
        await asyncio.wait_for(started.wait(), 3)
        await orch.cancel_run(rid)
        run, step = late[0]
        with pytest.raises(ValueError):
            await orch.workflow.propose(run, step, adaptive.simulate(run, step).structured_output)
        assert (await orch.resume_run(rid))["status"] == "FAILED"
        assert len(orch.db.revisions(rid)) == 1

    asyncio.run(case())


def test_bad_planner_and_duplicate_discovery(orch):
    async def case():
        rid = await dry(orch, "budget")
        original = orch._run_simulated_worker

        async def reply(run, step, *args):
            if step["retired"] and run["adaptive"]["pass"] == 1:
                return success(discovery(step))
            if step["task_id"] == "t21":
                return success(discovery(step, "Caller group 1 requires the previous return type."))
            return await original(run, step, *args)

        orch._run_simulated_worker = reply
        assert (await act(orch, rid))["status"] == adaptive.FAILED
        assert (await act(orch, rid))["status"] == adaptive.PROPOSED
        run = await act(orch, rid, "approve")
        assert run["status"] == adaptive.LIMIT and "Repeated" in run["error"]

    asyncio.run(case())


def test_knowledge_dry_run(orch, repo, monkeypatch):
    async def case():
        orch._run_live_worker = AsyncMock(side_effect=AssertionError())
        monkeypatch.setattr(engine, "capture", AsyncMock(side_effect=AssertionError()))
        rid = (
            await orch.launch_run(
                str(repo), "Goal", simulate=True, scenario="knowledge", require_approval=False
            )
        )["id"]
        result = await settle(orch, rid)
        assert result["status"] == "SUCCEEDED" and len(result["steps"][-1]["supplied"]) == 2
        assert all(s["handoff"]["validation"] == "validated" for s in result["steps"])
        assert not git(repo, "status", "--porcelain")
        assert len(git(repo, "worktree", "list").splitlines()) == 1
        for call in orch.broadcast.await_args_list:
            assert "Three call sites" not in json.dumps(call.args)
        orch._run_live_worker.assert_not_called()
        engine.capture.assert_not_called()

    asyncio.run(case())


@pytest.mark.parametrize("partial", [False, True])
def test_additive_migration_and_legacy_history(orch, partial):
    db = orch.db
    for run_id, status in [("past", "SUCCEEDED"), ("paused", "PAUSED_QUOTA")]:
        db.create_run(run_id, ".", "goal", True, False, profile=orch.cfg.snapshot())
        orch._insert_plan_steps(run_id, [task(role="security_review")], False)
        sid = run_id + ":t1"
        for st in [
            "PREFLIGHT",
            "RUNNING",
            *(["VERIFICATION_GATE"] if status == "SUCCEEDED" else []),
            status,
        ]:
            db.transition_step(sid, st, output_text="legacy report", execution_status=status)
        db.update_run(run_id, status=status)
        db.record_event(run_id, "plan_approved", {"commands": {sid: "pytest"}})
        db.upsert_worker_session(
            run_id, sid, "openai", "gpt-6.3-astra", "high", ".", status, external_session_id="sid"
        )
    with db.tx() as conn:
        conn.execute("DROP TABLE plan_revisions")
        conn.execute("ALTER TABLE runs DROP COLUMN adaptive_json")
        for key in ["retired", "plan_version", "handoff_json", "supplied_json"]:
            conn.execute(f"ALTER TABLE steps DROP COLUMN {key}")
        if partial:
            conn.execute("ALTER TABLE runs ADD COLUMN adaptive_json TEXT")
            conn.execute("ALTER TABLE steps ADD COLUMN plan_version INTEGER NOT NULL DEFAULT 1")
    for _ in range(2):
        upgraded = StateDB(db.db_path)
        assert upgraded.get_run("paused")["status"] == "PAUSED_QUOTA"
        assert upgraded.command_approved("past", "past:t1", "pytest")
        assert upgraded.get_worker_session("paused", "paused:t1")["external_session_id"] == "sid"
        run = upgraded.get_run("past")
        assert not run["steps"][0]["handoff"] and not upgraded.revisions("past")
        assert "legacy report" in engine.knowledge.dependencies(run, {"depends_on": ["t1"]})[0]
        upgraded.close()
    assert db.delete_history("past") and db.get_run("paused")


def test_completion_and_handoff_are_atomic(orch, monkeypatch):
    db = orch.db
    db.create_run("r", ".", "goal", True, False)
    orch._insert_plan_steps("r", [task()], False)
    for status in ["PREFLIGHT", "RUNNING", "VERIFICATION_GATE"]:
        db.transition_step("r:t1", status, output_text="legacy text")
    with monkeypatch.context() as patch:
        patch.setattr(engine.knowledge, "build", lambda *args: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            db.complete_worker("r:t1")
    assert db.get_step("r:t1")["status"] == "VERIFICATION_GATE"
    db.complete_worker("r:t1")
    first = db.get_step("r:t1")["handoff"]
    assert first["validation"] == "fallback"
    db.complete_worker("r:t1", output_text="duplicate")
    assert db.get_step("r:t1")["handoff"] == first


def test_barrier_during_preflight_prevents_spawn(orch, repo):
    async def case():
        orch.cfg.roles["boilerplate"].sandbox = "read-only"
        other_preflight = asyncio.Event()
        barrier = asyncio.Event()

        async def quota(provider, force):
            if provider == "openai":
                other_preflight.set()
                await barrier.wait()
            quota_report = report(0.8)
            quota_report.provider = "openai"
            return quota_report

        async def broadcast(message):
            if message.get("event", {}).get("kind") == "replan_requested":
                barrier.set()

        orch.quota.get_quota = quota
        orch.broadcast = broadcast
        orch.agy.run_structured_plan = AsyncMock(
            return_value=success(
                {"summary": "Readers", "tasks": [task(), task(id="t2", role="security_review")]}
            )
        )

        async def explorer(**kwargs):
            await other_preflight.wait()
            return success(discovery(orch.db.get_step(kwargs["step_id"])))

        orch.agy.execute_step = explorer
        orch.codex.execute_step = AsyncMock(side_effect=AssertionError("Dispatched after barrier"))
        rid = (await orch.launch_run(str(repo), "goal", require_approval=False))["id"]
        assert (await settle(orch, rid))["status"] == adaptive.WAITING
        orch.codex.execute_step.assert_not_called()
        assert not orch.db.get_step(rid + ":t2")["dispatch_count"]

    asyncio.run(case())


@pytest.mark.parametrize("point", ["approval", "dispatch", "verification"])
def test_reject_executable_drift(orch, repo, monkeypatch, point):
    _, calls = configure_revision(orch, repo, monkeypatch)

    async def case():
        rid = await launch_revision(orch, repo)
        await act(orch, rid)

        def alter(step_id):
            with orch.db.tx() as conn:
                conn.execute("UPDATE steps SET goal='changed' WHERE id=?", (step_id,))

        if point == "approval":
            alter(rid + ":t2")
            with pytest.raises(ValueError):
                await act(orch, rid, "approve")
        elif point == "dispatch":
            original = orch._schedule
            orch._schedule = lambda *a, **kw: None
            await act(orch, rid, "approve", wait=False)
            alter(rid + ":v2:t4")
            original(rid)
            assert (await settle(orch, rid))["status"] == "FAILED"
        else:

            async def tamper(event):
                if event.get("event", {}).get("kind") == "verification_started":
                    alter(rid + ":v2:t4")

            orch.broadcast = tamper
            monkeypatch.setattr(engine, "capture", AsyncMock(side_effect=AssertionError("unapproved")))
            run = await act(orch, rid, "approve")
            assert run["status"] == "FAILED"
            engine.capture.assert_not_called()
        assert "t5" not in calls
        if point != "verification":
            assert "t4" not in calls

    asyncio.run(case())


def test_bounded_planner_quota_and_overload(orch):
    async def case():
        rid = await dry(orch)
        orch._run_simulated_worker = AsyncMock(return_value=WorkerOutcome("QUOTA_EXHAUSTED"))
        assert (await act(orch, rid))["status"] == adaptive.QUOTA
        for _ in range(3):
            await orch.resume_run(rid)
            await settle(orch, rid)
        assert orch.db.get_run(rid)["status"] == adaptive.FAILED
        assert orch._run_simulated_worker.await_count == 3
        orch.cfg.policy.max_overload_retries = 0
        orch._run_simulated_worker.return_value = WorkerOutcome("OVERLOAD")
        assert (await act(orch, rid))["status"] == adaptive.FAILED
        with pytest.raises(ValueError):
            await act(orch, rid)

    asyncio.run(case())


def test_effort_override_survives_activation(orch):
    async def case():
        rid = (await orch.launch_run(".", "inspect", simulate=True, scenario="replan"))["id"]
        await settle(orch, rid)
        await orch.approve_run(rid, effort_overrides={"t2": "medium"})
        await settle(orch, rid)
        await act(orch, rid)
        assert (await act(orch, rid, "approve"))["status"] == "SUCCEEDED"
        assert orch.db.get_step(rid + ":v2:t11")["effort"] == "medium"

    asyncio.run(case())


def test_cancel_proposal_disables_approval(orch):
    async def case():
        rid = await dry(orch)
        await act(orch, rid)
        await orch.cancel_run(rid)
        assert orch.db.revisions(rid)[-1]["decision"] == "cancelled"
        with pytest.raises(ValueError):
            await act(orch, rid, "approve")
        assert orch.db.get_step(rid + ":t3")["dispatch_count"] == 0

    asyncio.run(case())


def test_live_path_stops_at_budget_without_another_planner(orch, repo, monkeypatch):
    """E2E-07 with a real worktree and an adapter fixture that finds a new constraint each time."""
    _, calls = configure_revision(orch, repo, monkeypatch)
    initial = orch.agy.run_structured_plan
    worker = orch.codex.execute_step

    async def planner(*args, **kwargs):
        if not calls:
            return await initial(*args, **kwargs)
        calls.append("planner")
        run = orch.db.get_run(args[0])
        version = run["adaptive"]["pass"] + 1
        before = [s["task_id"] for s in revisions.work(run) if s["status"] != "SUCCEEDED"]
        return success(
            {
                "summary": "Preserve the interface",
                "tasks": [
                    task(
                        id=f"t{version}1",
                        role="core_logic",
                        depends_on=["t1"],
                        replaces=[before[0]],
                        reason="Handle the new constraint",
                    ),
                    task(
                        id=f"t{version}2",
                        role="security_review",
                        depends_on=[f"t{version}1"],
                        replaces=[before[1]],
                        reason="Review updated interface",
                    ),
                ],
            }
        )

    async def constraint(**kwargs):
        step = orch.db.get_step(kwargs["step_id"])
        if step["plan_version"] == 1:
            return await worker(**kwargs)
        calls.append(step["task_id"])
        assert step["role"] == "core_logic"
        (Path(kwargs["worktree_path"]) / step["task_id"]).write_text("partial")
        return success(discovery(step, "Compatibility conflict for " + step["task_id"]))

    async def case():
        orch.agy.run_structured_plan = planner
        orch.codex.execute_step = constraint
        rid = await launch_revision(orch, repo)
        for expected in (adaptive.WAITING, adaptive.LIMIT):
            assert (await act(orch, rid))["status"] == adaptive.PROPOSED
            result = await act(orch, rid, "approve")
            assert result["status"] == expected, result["error"]
        with pytest.raises(ValueError):
            await act(orch, rid)
        assert (await orch.resume_run(rid))["status"] == adaptive.LIMIT
        assert calls == ["planner", "t1", "t2", "planner", "t21", "planner", "t31"]
        assert git(result["worktree_path"], "ls-tree", "--name-only", "HEAD").splitlines() == [
            "partial.txt",
            "t21",
            "t31",
        ]
        assert len(orch.db.revisions(rid)) == 3

    asyncio.run(case())
