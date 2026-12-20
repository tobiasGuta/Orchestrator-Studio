import asyncio
import json
from copy import deepcopy
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import HTTPException
from test_acceptance import adopt, git, headroom, pin, report, request, vote
from test_acceptance import studio as studio  # noqa: PLC0414 - export pytest fixture
from test_core import isolated_client as isolated_client  # noqa: PLC0414 - export pytest fixture
from test_safety import report as agy_quota
from test_safety import task

from backend import corrections, engine, worktree
from backend.acceptance import MISSION_LIMIT, BoundRequest
from backend.adapters.base import WorkerOutcome
from backend.config import get_project_root
from backend.db import StateDB


def setup_workers(app):
    async def available(provider, force):
        return headroom(0.8) if provider == "openai" else agy_quota(0.8)

    async def edit(**kwargs):
        path = Path(kwargs["worktree_path"]) / "code"
        path.write_text(
            "implementation B" if path.read_text() == "baseline" else path.read_text() + "\nfixed"
        )
        return WorkerOutcome("SUCCESS", "bounded edit", exit_code=0)

    app.quota.get_quota.side_effect = available
    app.agy.execute_step = AsyncMock(side_effect=edit)
    app.agy.run_structured_plan = AsyncMock(
        return_value=WorkerOutcome(
            "SUCCESS",
            structured_output={
                "summary": "address reported defect",
                "tasks": [task(), task(id="t2", role="security_review", depends_on=["t1"])],
            },
            exit_code=0,
        )
    )

    async def review(*args, output_schema_path, **kwargs):
        response = deepcopy(app.codex.execute_step.return_value)
        schema = json.loads(output_schema_path.read_text())
        if (
            "resolved_findings" in schema["properties"]
            and response.structured_output["verdict"] == "ACCEPTED"
        ):
            response.structured_output["resolved_findings"] = schema["properties"]["resolved_findings"][
                "items"
            ]["enum"]
        return response

    app.codex.execute_step = AsyncMock(return_value=vote("ACCEPTED"), side_effect=review)


@pytest.fixture
def app(studio, tmp_path):
    (tmp_path / "plan.schema.json").write_bytes((get_project_root() / "plan.schema.json").read_bytes())
    setup_workers(studio)
    return studio


def command(parent, **changes):
    option = parent["correction_offer"]["options"][0]
    return corrections.CorrectionRequest.model_validate(
        {
            **pin(parent),
            "objective": "Correct only the reported finding",
            "require_approval": True,
            "profile": option["profile"],
            "option": option["option"],
            "confirm_live": True,
            **changes,
        }
    )


async def reject(app, rid):
    run = await app.acceptance.inspect(rid)
    run = await app.acceptance.submit(rid, report(run))
    app.codex.execute_step.return_value = vote("CHANGES_REQUIRED")
    return await finish_for(app, rid, await app.acceptance.submit(rid, request(run)))


async def finish_for(app, rid, parent):
    review = parent["acceptance_history"][-1]["child"]
    await wait(app, review)
    return await app.acceptance.inspect(rid)


async def wait(app, rid):
    if rid in app._run_tasks:
        await app._run_tasks[rid]
    return app.db.get_run(rid)


async def begin(app, parent):
    child = await corrections.start(app, parent["id"], command(parent))
    run = await wait(app, child["id"])
    assert run["status"] == "AWAITING_APPROVAL", run["error"]
    assert git(run["worktree_path"], "rev-parse", "HEAD") == parent["wip_commit_sha"]
    assert run["base_sha"] == parent["base_sha"]
    assert run["worktree_path"] != parent["worktree_path"]
    assert run["summary"]["policy"]["require_review"]
    return run


async def simple_parent(app, **extra):
    app.db.update_step_fields("parent:t2", review_verdict="CHANGES_REQUIRED", **extra)
    return await app.acceptance.inspect("parent")


@pytest.mark.parametrize("generations", [1, 2])
def test_corrective_merge(app, isolated_client, monkeypatch, generations):
    module = isolated_client.app.state.test_module
    monkeypatch.setattr(module, "engine", app)
    monkeypatch.setattr(module, "db", app.db)

    async def scenario():
        flow = app.acceptance
        repo = app.db.get_run("parent")["repo_path"]
        base = git(repo, "rev-parse", "HEAD")
        app.codex.execute_step.return_value = vote("ACCEPT_FOR_CONFINED_VERIFICATION")
        launched = await app.launch_run(repo, "original acceptance criteria", require_approval=False)
        root_id = launched["id"]
        root = await wait(app, root_id)
        assert root["status"] == "SUCCEEDED" and root["wip_commit_sha"] != base
        assert root["base_sha"] == base and git(repo, "rev-parse", "HEAD") == base
        original = root["steps"]
        await flow.submit(root_id, adopt(root))
        parent = await reject(app, root_id)
        assert not parent["summary"]["merge_allowed"]
        assert parent["summary"]["external_status"] == "PASSED"
        for generation in range(1, generations + 1):
            child = await begin(app, parent)
            rid = child["id"]
            assert not app.db.delete_history(parent["id"])
            assert child["lineage"]["root"] == root_id and child["lineage"]["generation"] == generation
            assert child["summary"]["policy"]["verification_mode"] == "external"
            assert child["lineage"]["context"][-1]["findings"][0]["review_verdict"] == "CHANGES_REQUIRED"
            planner = app.agy.run_structured_plan.await_args.args[4]
            assert "original acceptance criteria" in planner and "private environment" not in planner
            assert "file:///never" not in planner and "limited" in planner
            app.codex.execute_step.return_value = vote("ACCEPT_FOR_CONFINED_VERIFICATION")
            await app.approve_run(rid)
            await wait(app, rid)
            run = await flow.inspect(rid)
            assert run["status"] == "SUCCEEDED", run["error"]
            assert run["summary"]["external_status"] == "MISSING"
            assert run["summary"]["review_verdict"] == "ACCEPT_FOR_CONFINED_VERIFICATION"
            assert run["wip_commit_sha"] != parent["wip_commit_sha"]
            assert git(repo, "rev-parse", "HEAD") == base
            assert git(parent["worktree_path"], "rev-parse", "HEAD") == parent["wip_commit_sha"]
            assert not git(parent["worktree_path"], "status", "--porcelain")
            delta = (await module.get_run_diff(rid, "correction"))["diff"]
            cumulative = (await module.get_run_diff(rid))["diff"]
            assert "-baseline" in cumulative and "-baseline" not in delta and "+fixed" in delta
            assert not run["summary"]["merge_allowed"]
            with pytest.raises(HTTPException, match="409"):
                await module.merge_run(parent["id"], BoundRequest(**pin(parent)))
            if generation < generations:
                parent = await reject(app, rid)
        pending = await flow.submit(rid, report(run))
        assert not pending["summary"]["merge_allowed"]
        app.codex.execute_step.return_value = vote("ACCEPTED")
        final = await finish_for(app, rid, await flow.submit(rid, request(pending)))
        assert final["summary"]["merge_allowed"], final["summary"]
        prompt = app.codex.execute_step.await_args.args[6]
        assert (
            "correction_diff" in prompt
            and "CHANGES_REQUIRED" in prompt
            and "original acceptance criteria" in prompt
        )
        assert len(final["acceptance_history"][-1]["results"][0]["resolved_findings"]) == generations

        async def drift(*args, **kwargs):
            (Path(repo) / "destination-drift").write_text("before merge")
            return await worktree.merge_worktree_to_main(*args, **kwargs)

        monkeypatch.setattr(module, "merge_worktree_to_main", drift)
        with pytest.raises(HTTPException, match="409"):
            await module.merge_run(rid, BoundRequest(**pin(final)))
        assert git(repo, "rev-parse", "HEAD") == base
        (Path(repo) / "destination-drift").unlink()
        monkeypatch.setattr(module, "merge_worktree_to_main", worktree.merge_worktree_to_main)
        assert (await module.merge_run(rid, BoundRequest(**pin(final))))["ok"]
        assert (Path(repo) / "code").read_text() == "implementation B" + "\nfixed" * generations
        assert git(repo, "rev-parse", "HEAD^2") == final["wip_commit_sha"]
        assert app.db.get_run(root_id)["steps"] == original
        assert len(app.db.get_run(root_id)["acceptance_history"]) == 3
        with pytest.raises(HTTPException, match="409"):
            await module.merge_run(rid, BoundRequest(**pin(final)))
        assert not app.db.delete_history(rid)

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "kind", [None, "UNSPECIFIED", "AUTHORITY", "SAFETY", "EVIDENCE", "IMPLEMENTATION"]
)
def test_blockers(app, kind):
    app.db.update_step_fields("parent:t2", review_verdict="BLOCKED", blocker_kind=kind)
    run = asyncio.run(app.acceptance.inspect("parent"))
    assert ("correction_offer" in run) == (kind == "IMPLEMENTATION")
    assert not run["summary"]["merge_allowed"]


def test_duplicate_cancel_legacy(app):
    async def scenario():
        with app.db.tx() as conn:
            conn.execute("DELETE FROM run_profiles WHERE run_id='parent'")
        parent = await simple_parent(app)
        req = command(parent)
        for change in ({"require_approval": False}, {"confirm_live": False}, {"checkpoint": "a" * 40}):
            with pytest.raises(ValueError):
                await corrections.start(app, "parent", command(parent, **change))
        results = await asyncio.gather(
            *(corrections.start(app, "parent", req) for _ in range(2)), return_exceptions=True
        )
        assert sum(isinstance(x, ValueError) for x in results) == 1
        rid = next(x["id"] for x in results if isinstance(x, dict))
        await wait(app, rid)
        await app.cancel_run(rid)
        assert app.db.get_run(rid)["status"] == "FAILED"
        with pytest.raises(ValueError):
            await corrections.start(app, "parent", req)
        fresh = await app.acceptance.inspect("parent")
        child = await begin(app, fresh)
        assert child["lineage"]["attempt"] == 2 and not app.db.run_profile("parent")
        assert app.agy.execute_step.await_count == 0

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "drift",
    [
        "dirty",
        "branch",
        "missing",
        "repository",
        "checkpoint",
        "destination",
        "target_dirty",
        "target_branch",
        "cycle",
        "generation",
        "ancestry",
    ],
)
def test_lineage_drift(app, drift):
    async def scenario():
        parent = await simple_parent(app)
        child = await begin(app, parent)
        rid = child["id"]
        await app.approve_run(rid)
        await wait(app, rid)
        assert (await app.acceptance.inspect(rid))["summary"]["merge_allowed"]
        wt, repo = Path(parent["worktree_path"]), Path(parent["repo_path"])
        if drift == "dirty":
            (wt / "extra").write_text("drift")
        elif drift == "branch":
            git(wt, "switch", "-c", "wrong")
        elif drift == "missing":
            wt.rename(wt.with_name("moved"))
        elif drift == "repository":
            app.db.update_run("parent", repo_path=str(wt))
        elif drift == "checkpoint":
            app.db.update_run("parent", wip_commit_sha=None)
        elif drift == "destination":
            git(repo, "commit", "--allow-empty", "-m", "advance")
        elif drift == "target_dirty":
            (repo / "extra").write_text("drift")
        elif drift == "target_branch":
            git(repo, "switch", "-c", "other")
        elif drift == "cycle":
            with app.db.tx() as conn:
                conn.execute(
                    """INSERT INTO corrections SELECT parent,child,child,1,1,start_sha,0,details
                    FROM corrections WHERE child=?""",
                    (rid,),
                )
            with pytest.raises(ValueError):
                await corrections.validate_chain(app.db, app.db.get_run(rid))
        elif drift == "generation":
            with app.db.tx() as conn:
                conn.execute("UPDATE corrections SET generation=2 WHERE child=?", (rid,))
        elif drift == "ancestry":
            peer = Path(child["worktree_path"])
            git(peer, "reset", "--hard", parent["base_sha"])
            (peer / "code").write_text("unrelated C")
            unrelated = await worktree.checkpoint_wip(str(peer), "unrelated")
            app.db.update_run(rid, wip_commit_sha=unrelated)
        assert not (await app.acceptance.inspect(rid))["summary"]["merge_allowed"]

    asyncio.run(scenario())


def test_quota_recovery(app):
    async def scenario():
        parent = await simple_parent(app)
        child = await begin(app, parent)
        rid = child["id"]
        app.agy.execute_step.side_effect = [WorkerOutcome("QUOTA_EXHAUSTED")]
        await app.approve_run(rid)
        paused = await wait(app, rid)
        assert paused["status"] == "PAUSED_QUOTA", paused["error"]
        db = StateDB(app.db.db_path)
        try:
            restarted = engine.OrchestratorEngine(app.cfg, db, app.quota, AsyncMock())
            setup_workers(restarted)
            await restarted.recover_on_boot()
            await asyncio.gather(restarted.resume_run(rid), restarted.resume_run(rid))
            await wait(restarted, rid)
            final = await restarted.acceptance.inspect(rid)
            assert final["summary"]["merge_allowed"], final["summary"]
            assert final["lineage"] == paused["lineage"]
            restarted.agy.run_structured_plan.assert_not_called()
            restarted.agy.execute_step.assert_awaited_once()
        finally:
            db.close()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "failure", ["no_ack", "no_change", "no_reviewer", "stale_profile", "missing_gate"]
)
def test_fresh_gates(app, failure):
    async def scenario():
        if failure == "missing_gate":
            app.cfg.profiles["default"].require_verification = True
        if failure == "no_reviewer":
            app.agy.run_structured_plan.return_value.structured_output["tasks"].pop()
        parent = await simple_parent(app)
        if failure == "stale_profile":
            app.cfg.roles["boilerplate"].instructions += " new instructions"
            with pytest.raises(ValueError):
                await corrections.start(app, "parent", command(parent))
            return
        if failure == "no_reviewer":
            run = await corrections.start(app, "parent", command(parent))
            failed = await wait(app, run["id"])
            assert failed["status"] == "FAILED" and not failed["summary"]["merge_allowed"]
            app.agy.execute_step.assert_not_called()
            return
        child = await begin(app, parent)
        if failure == "no_ack":
            app.codex.execute_step.side_effect = None
        if failure == "no_change":
            app.agy.execute_step = AsyncMock(
                return_value=WorkerOutcome("SUCCESS", "no edits", exit_code=0)
            )
        rid = child["id"]
        await app.approve_run(rid)
        await wait(app, rid)
        final = await app.acceptance.inspect(rid)
        assert not final["summary"]["merge_allowed"]
        if failure == "no_ack":
            assert final["summary"]["review_verdict"] == "INCONCLUSIVE"
        elif failure == "missing_gate":
            assert final["summary"]["verification_status"] == "NOT_CONFIGURED"
        else:
            assert (
                final["status"] == "FAILED"
                and (await app.acceptance.inspect("parent"))["correction_offer"]
            )

    asyncio.run(scenario())


def test_policy_intersection():
    original = {
        "verification_mode": "external",
        "external_scopes": ["alpha"],
        "external_assurance": "authenticated",
        "require_review": True,
    }
    selected = {"verification_mode": "either", "external_scopes": ["beta"], "require_verification": True}
    policy = corrections.combined_policy(original, selected)
    assert policy == {**original, "verification_mode": "both"}
    selected["require_verification"] = False
    assert corrections.combined_policy(original, selected) == {
        **original,
        "external_scopes": ["alpha", "beta"],
    }


def test_restart_interrupted_writer(app):
    async def scenario():
        entered = asyncio.Event()

        async def interrupt(**kwargs):
            (Path(kwargs["worktree_path"]) / "code").write_text("interrupted edit")
            entered.set()
            await asyncio.Event().wait()

        child = await begin(app, await simple_parent(app))
        rid = child["id"]
        app.agy.execute_step.side_effect = interrupt
        await app.approve_run(rid)
        await asyncio.wait_for(entered.wait(), timeout=10)
        await app.shutdown()
        db = StateDB(app.db.db_path)
        try:
            restarted = engine.OrchestratorEngine(app.cfg, db, app.quota, AsyncMock())
            setup_workers(restarted)
            await restarted.recover_on_boot()
            recovered = db.get_run(rid)
            assert recovered["status"] == "RECOVERED"
            assert recovered["lineage"] == child["lineage"]
            assert recovered["wip_commit_sha"] != child["wip_commit_sha"]
            await restarted.resume_run(rid)
            await wait(restarted, rid)
            final = await restarted.acceptance.inspect(rid)
            assert final["summary"]["merge_allowed"], final["error"]
            restarted.agy.run_structured_plan.assert_not_called()
            assert git(child["repo_path"], "rev-parse", "HEAD") == child["base_sha"]
        finally:
            db.close()

    asyncio.run(scenario())


def test_correction_endpoint(app, isolated_client, monkeypatch):
    module = isolated_client.app.state.test_module
    monkeypatch.setattr(module, "engine", app)
    monkeypatch.setattr(module, "db", app.db)

    async def scenario():
        await simple_parent(app)
        base = "/api/runs/parent"
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=module.app), base_url="http://localhost:8765"
        ) as client:
            parent = (await client.get(base)).json()["run"]
            payload = command(parent, objective="x" * MISSION_LIMIT).model_dump()
            path = base + "/corrections"
            for invalid in (
                {"repo_path": "override"},
                {"objective": " "},
                {"objective": "x" * (MISSION_LIMIT + 1)},
                {"confirm_live": 1},
                {"parent": "other"},
            ):
                assert (await client.post(path, json={**payload, **invalid})).status_code == 422
            assert (
                await client.post(path, json=payload, headers={"origin": "https://invalid.invalid"})
            ).status_code == 403
            result = await client.post(path, json=payload)
            assert result.status_code == 200, result.text
            rid = result.json()["run"]["id"]
            assert (await wait(app, rid))["status"] == "AWAITING_APPROVAL"
            assert (await client.post(path, json=payload)).status_code == 409
            assert (await client.delete(base)).status_code == 409
            assert (await client.get(base + "/diff?scope=correction")).status_code == 409
            assert (await client.get("/api/runs/" + rid + "/diff?scope=correction")).json()["diff"] == ""

    asyncio.run(scenario())
