import asyncio
import subprocess
import time
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from backend import engine, worktree
from backend.acceptance import Evidence, Requirements, ReviewRequest
from backend.adapters.base import TokenUsage, WorkerOutcome
from backend.config import get_project_root, load_config
from backend.db import StateDB
from backend.quota import ProviderQuotaReport, QuotaBucket, QuotaMonitor
from backend.results import summarize


def git(path, *args):
    return subprocess.check_output(["git", *args], cwd=path, text=True).strip()


def pin(run):
    return {"checkpoint": run["wip_commit_sha"], "revision": run["revision"]}


def report(run, **changes):
    data = dict(
        **pin(run),
        scope="default",
        procedure="isolation",
        version="1",
        outcome="PASSED",
        summary="Passed <script>throw 1</script> ; touch INJECTED",
        environment="private environment",
        verifier="local operator",
        limitations="limited",
        references=["file:///never/open", "https://invalid.invalid/private"],
    )
    return Evidence.model_validate({**data, **changes})


def request(run, **changes):
    return ReviewRequest.model_validate(
        {**pin(run), "share_summaries": True, "reviewers": run["reviewers"], **changes}
    )


def adopt(run, **changes):
    return Requirements.model_validate(
        {
            **pin(run),
            **run["summary"]["policy"],
            "verification_mode": "external",
            "require_review": True,
            "reason": "require separate verification",
            **changes,
        }
    )


def headroom(remaining):
    return ProviderQuotaReport(
        "openai", True, time.time(), [QuotaBucket("openai", "codex", "c", "5h", remaining)]
    )


def vote(verdict):
    return WorkerOutcome(
        "SUCCESS",
        structured_output={"verdict": verdict, "findings": "reviewed all prior concerns"},
        exit_code=0,
        usage=TokenUsage(input_tokens=10, total_tokens=10),
    )


@pytest.fixture
def studio(tmp_path, monkeypatch):
    cfg = load_config(get_project_root() / "examples/hybrid.yaml")
    cfg.roles["security_review"].reviewer = True
    db = StateDB(tmp_path / "studio.sqlite")
    monkeypatch.setattr(engine, "get_project_root", lambda: tmp_path)
    monitor = QuotaMonitor(cfg)
    monitor.get_quota = AsyncMock(return_value=headroom(0.9))
    app = engine.OrchestratorEngine(cfg, db, monitor, AsyncMock())
    app.agy.execute_step = AsyncMock(side_effect=AssertionError("writer repeated"))
    app.agy.run_structured_plan = AsyncMock(side_effect=AssertionError("planner repeated"))
    app.codex.execute_step = AsyncMock(return_value=vote("ACCEPTED"))
    root = tmp_path / "project"
    root.mkdir()
    git(root, "init", "-b", "main")
    git(root, "config", "user.name", "Test")
    git(root, "config", "user.email", "test@example.org")
    (root / "code").write_text("baseline")
    git(root, "add", ".")
    git(root, "commit", "-m", "A")
    info = asyncio.run(worktree.create_peer_worktree(str(root), "parent"))
    peer = Path(info.worktree_path)
    (peer / "code").write_text("implementation B")
    sha = asyncio.run(worktree.checkpoint_wip(str(peer), "B"))
    db.create_run("parent", str(root), "original acceptance criteria", False, False, cfg.snapshot())
    db.record_event("parent", "worktree_ready", vars(info))
    db.update_run(
        "parent",
        worktree_path=str(peer),
        branch_name=info.branch_name,
        base_sha=info.base_sha,
        wip_commit_sha=sha,
        status="SUCCEEDED",
        source_changes=True,
    )
    app._insert_plan_steps(
        "parent",
        [
            {"id": "t1", "role": "boilerplate", "title": "implement", "goal": "implement"},
            {
                "id": "t2",
                "role": "security_review",
                "title": "review",
                "goal": "review",
                "depends_on": ["t1"],
            },
        ],
        False,
    )
    for i in (1, 2):
        sid = f"parent:t{i}"
        for status in ("PREFLIGHT", "RUNNING", "VERIFICATION_GATE", "SUCCEEDED"):
            db.transition_step(sid, status)
        db.update_step_fields(sid, execution_status="SUCCEEDED", checkpoint_sha=sha)
    db.update_step_fields(
        "parent:t2", review_verdict="ACCEPT_FOR_CONFINED_VERIFICATION", output_text="check isolation"
    )
    yield app
    db.close()


async def finish(app, run):
    rid = run["acceptance_history"][-1]["child"]
    if rid in app._run_tasks:
        await app._run_tasks[rid]
    return await app.acceptance.inspect("parent")


@pytest.mark.parametrize("legacy", [False, True])
def test_round_trip(studio, legacy):
    async def scenario():
        db, flow = studio.db, studio.acceptance
        if legacy:
            with db.tx() as conn:
                conn.execute("DELETE FROM run_profiles WHERE run_id='parent'")
                conn.execute(
                    "UPDATE steps SET reviewer=0,review_verdict=NULL,output_text='Example ACCEPTED' WHERE id='parent:t2'"
                )
        run = await flow.inspect("parent")
        original = run["steps"]
        assert run["summary"]["verification_status"] == "NOT_CONFIGURED"
        if legacy:
            assert run["summary"]["review_verdict"] is None
            run = await flow.submit("parent", adopt(run))
            assert db.run_profile("parent") is None
        assert not run["summary"]["merge_allowed"], run
        run = await flow.submit("parent", report(run))
        assert run["summary"]["external_status"] == "PASSED"
        assert not run["summary"]["merge_allowed"]
        run = await finish(studio, await flow.submit("parent", request(run)))
        assert run["summary"]["merge_allowed"], run["acceptance_history"]
        assert run["summary"]["acceptance"] == "ACCEPTED"
        assert run["steps"] == original
        call = studio.codex.execute_step.await_args
        assert call.args[5] == "read-only" and call.kwargs["evidence_only"]
        prompt = call.args[6]
        assert "original acceptance criteria" in prompt and "implementation B" in prompt
        assert "private environment" not in prompt and "file:///never" not in prompt
        assert "check isolation" in prompt if not legacy else "Example ACCEPTED" in prompt
        assert not (Path(run["worktree_path"]) / "INJECTED").exists()
        assert not db.delete_history("parent") and not db.delete_history(
            run["acceptance_history"][-1]["child"]
        )
        peer = Path(run["worktree_path"])
        (peer / "code").write_text("C")
        await worktree.checkpoint_wip(str(peer), "C")
        stale = await flow.inspect("parent")
        assert stale["summary"]["external_status"] == "STALE"
        assert stale["summary"]["review_status"] == "STALE"
        assert not stale["summary"]["merge_allowed"]
        assert stale["acceptance_history"] == run["acceptance_history"]
        with pytest.raises(ValueError):
            await flow.submit("parent", report(stale, scope="additional"))

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "invalid",
    [
        {"scope": "../x"},
        {"version": ""},
        {"verifier": None},
        {"outcome": "ok"},
        {"procedure": "a" * 161},
        {"references": ["ref"] * 9},
        {"summary": "x" * 1601},
        {"sha256": "z" * 64},
        {"baseline": "override"},
        {"executed_at": "bad"},
        {"executed_at": 1700000000},
        {"executed_at": "2026-10-01T12:00:00"},
        {"reason": "no previous"},
        {"revision": True},
        {"checkpoint": "HEAD"},
    ],
)
def test_bounded_metadata(invalid):
    with pytest.raises(ValidationError):
        report({"wip_commit_sha": "a" * 40, "revision": 0}, **invalid)


def test_correction_and_policy(studio):
    async def scenario():
        flow = studio.acceptance
        run = await flow.inspect("parent")
        run = await flow.submit("parent", adopt(run, external_scopes=["alpha", "beta"]))
        with pytest.raises(ValueError):
            await flow.submit("parent", adopt(run, verification_mode="none"))
        req = report(run, scope="alpha")
        run = await flow.submit("parent", req)
        assert run["summary"]["external_status"] == "MISSING_SCOPES"
        with pytest.raises(ValueError):
            await flow.submit("parent", req)
        with pytest.raises(ValueError):
            await flow.submit("parent", report(run, scope="alpha"))
        run = await flow.submit("parent", report(run, scope="beta"))
        run = await finish(studio, await flow.submit("parent", request(run)))
        assert run["summary"]["merge_allowed"]
        prior = run["acceptance_history"][2]["id"]
        for outcome in ("FAILED", "INCONCLUSIVE", "CANCELLED", "PASSED"):
            run = await flow.submit(
                "parent",
                report(
                    run,
                    scope="beta",
                    outcome=outcome,
                    supersedes=prior,
                    reason="repeat after correction",
                ),
            )
            prior = run["acceptance_history"][-1]["id"]
            assert run["summary"]["external_status"] == outcome
            assert not run["summary"]["merge_allowed"]
        assert len(run["acceptance_history"]) == 8
        run = await finish(studio, await flow.submit("parent", request(run)))
        assert run["summary"]["merge_allowed"]

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "drift", ["branch", "baseline", "repo", "head", "tree", "untracked", "staged", "unstaged", "missing"]
)
def test_drift(studio, drift):
    flow = studio.acceptance
    run = asyncio.run(flow.inspect("parent"))
    run = asyncio.run(flow.submit("parent", report(run)))
    wt = Path(run["worktree_path"])
    if drift == "branch":
        git(wt, "switch", "-c", "other")
    elif drift == "baseline":
        studio.db.update_run("parent", base_sha=run["wip_commit_sha"])
    elif drift == "repo":
        studio.db.update_run("parent", repo_path=str(wt))
    elif drift == "head":
        studio.db.update_run("parent", wip_commit_sha=run["base_sha"])
    elif drift == "tree":
        with studio.db.tx() as conn:
            conn.execute("UPDATE acceptance SET identity=json_set(identity,'$.tree','wrong')")
    elif drift == "missing":
        wt.rename(wt.with_name("moved"))
    else:
        (wt / ("new" if drift == "untracked" else "code")).write_text("edits")
        if drift == "staged":
            git(wt, "add", ".")
    invalid = asyncio.run(flow.inspect("parent"))
    assert invalid["summary"]["external_status"] == "STALE"
    assert not invalid["summary"]["can_record"]
    with pytest.raises(ValueError):
        asyncio.run(flow.submit("parent", request(run)))


@pytest.mark.parametrize("verdict", ["CHANGES_REQUIRED", "BLOCKED", "INCONCLUSIVE", "malformed"])
def test_unresolved(studio, verdict):
    async def scenario():
        flow = studio.acceptance
        run = await flow.inspect("parent")
        run = await flow.submit("parent", report(run))
        studio.codex.execute_step.return_value = vote(verdict)
        run = await finish(studio, await flow.submit("parent", request(run)))
        assert not run["summary"]["merge_allowed"]
        if verdict in ("BLOCKED", "CHANGES_REQUIRED"):
            with pytest.raises(ValueError):
                await flow.submit("parent", request(run))
        else:
            assert run["summary"]["review_verdict"] == "INCONCLUSIVE"

    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["none", "studio", "external", "either", "both"])
@pytest.mark.parametrize(
    "studio_pass,external_pass", [(False, False), (False, True), (True, False), (True, True)]
)
def test_merge_matrix(mode, studio_pass, external_pass):
    run = {
        "simulate": False,
        "status": "SUCCEEDED",
        "base_sha": "a",
        "wip_commit_sha": "b",
        "worktree_path": "wt",
        "branch_name": "branch",
        "source_changes": True,
    }
    step = {
        "task_id": "t1",
        "status": "SUCCEEDED",
        "execution_status": "SUCCEEDED",
        "sandbox": "workspace-write",
        "reviewer": False,
        "verify_cmd": "pytest" if studio_pass else None,
        "verification_status": "PASSED" if studio_pass else "NOT_CONFIGURED",
        "checkpoint_sha": "b",
    }
    if external_pass:
        run["acceptance_history"] = [
            {
                "kind": "evidence",
                "identity": {"checkpoint": "b"},
                "scope": "default",
                "outcome": "PASSED",
                "references": ["id"],
            }
        ]
    expected = {
        "none": True,
        "studio": studio_pass,
        "external": external_pass,
        "either": studio_pass or external_pass,
        "both": studio_pass and external_pass,
    }
    summary = summarize(run, [step], {"verification_mode": mode})
    assert summary["merge_allowed"] == expected[mode]
    if external_pass and not studio_pass:
        assert not summarize(run, [step], {"require_verification": True, "verification_mode": mode})[
            "merge_allowed"
        ]
    if mode == "external" and external_pass:
        assert not summarize(
            run, [step], {"verification_mode": mode, "external_assurance": "authenticated"}
        )["merge_allowed"]
    step.update(verify_cmd="pytest", verification_status="FAILED")
    assert not summarize(run, [step], {"verification_mode": mode})["merge_allowed"]


def test_no_downgrade_or_missing_proof(studio):
    async def scenario():
        flow = studio.acceptance
        run = await flow.inspect("parent")
        run = await flow.submit("parent", adopt(run, external_assurance="authenticated"))
        with pytest.raises(ValueError):
            await flow.submit("parent", adopt(run, external_assurance="operator"))
        run = await flow.submit("parent", report(run, references=[]))
        assert run["summary"]["external_status"] == "INCOMPLETE"
        run = await flow.submit(
            "parent",
            report(
                run,
                sha256="a" * 64,
                references=[],
                supersedes=run["acceptance_history"][-1]["id"],
                reason="supplied digest",
            ),
        )
        assert run["summary"]["external_status"] == "INSUFFICIENT_ASSURANCE"
        assert not run["summary"]["merge_allowed"]

    asyncio.run(scenario())


async def prepared(app):
    flow = app.acceptance
    return await flow.submit("parent", report(await flow.inspect("parent")))


@pytest.mark.parametrize("change", ["none", "evidence", "dirty"])
def test_quota_followup(studio, change):
    async def scenario():
        flow = studio.acceptance
        run = await prepared(studio)
        studio.codex.execute_step.side_effect = [
            WorkerOutcome("QUOTA_EXHAUSTED", usage=TokenUsage(input_tokens=4, total_tokens=4)),
            vote("ACCEPTED"),
        ]
        paused = await finish(studio, await flow.submit("parent", request(run)))
        rid = paused["summary"]["active_review"]
        assert studio.db.get_run(rid)["status"] == "PAUSED_QUOTA"
        assert paused["wip_commit_sha"] == run["wip_commit_sha"]
        if change == "evidence":
            await flow.submit("parent", report(paused, scope="extra"))
        elif change == "dirty":
            (Path(run["worktree_path"]) / "extra").write_text("not checkpointed")
        if change == "none":
            await asyncio.gather(studio.resume_run(rid), studio.resume_run(rid))
            current = await finish(studio, paused)
            assert current["summary"]["merge_allowed"]
            step = studio.db.get_run(rid)["steps"][0]
            assert step["dispatch_count"] == 2 and step["token_usage"]["total_tokens"] == 14
        else:
            with pytest.raises(ValueError):
                await studio.resume_run(rid)
            assert studio.codex.execute_step.await_count == 1
            assert not (await flow.inspect("parent"))["summary"]["merge_allowed"]
        assert studio.db.get_run("parent")["steps"] == run["steps"]
        assert (await worktree._run_git(run["worktree_path"], "rev-parse", "HEAD"))[1].strip() == run[
            "wip_commit_sha"
        ]

    asyncio.run(scenario())


@pytest.mark.parametrize("action", ["cancel", "restart", "drift", "evidence"])
def test_inflight_review(studio, action):
    async def scenario():
        started, proceed = asyncio.Event(), asyncio.Event()

        async def wait_for_review(*args, **kwargs):
            started.set()
            await proceed.wait()
            return vote("ACCEPTED")

        studio.codex.execute_step.side_effect = wait_for_review
        flow = studio.acceptance
        run = await prepared(studio)
        results = await asyncio.gather(
            *(flow.submit("parent", request(run)) for _ in range(2)), return_exceptions=True
        )
        assert sum(isinstance(x, ValueError) for x in results) == 1
        pending = next(x for x in results if isinstance(x, dict))
        rid = pending["summary"]["active_review"]
        await asyncio.wait_for(started.wait(), 3)
        with pytest.raises(ValueError):
            await flow.submit("parent", request(pending))
        if action == "cancel":
            await studio.cancel_run(rid)
        elif action == "restart":
            await studio.shutdown()
            db = StateDB(studio.db.db_path)
            try:
                new = engine.OrchestratorEngine(studio.cfg, db, studio.quota, AsyncMock())
                new.codex.execute_step = AsyncMock(return_value=vote("ACCEPTED"))
                await new.recover_on_boot()
                assert db.get_run(rid)["status"] == "RECOVERED"
                await new.resume_run(rid)
                await finish(new, pending)
                assert db.get_run(rid)["steps"][0]["dispatch_count"] == 2
                new.codex.execute_step.assert_awaited_once()
            finally:
                db.close()
        else:
            if action == "drift":
                (Path(run["worktree_path"]) / "code").write_text("unexpected")
            else:
                await flow.submit("parent", report(pending, scope="extra"))
            proceed.set()
            await finish(studio, pending)
        final = await flow.inspect("parent")
        assert final["summary"]["merge_allowed"] == (action == "restart")
        assert final["steps"] == run["steps"]
        studio.codex.execute_step.assert_awaited_once()

    asyncio.run(scenario())


def test_multiple_reviewers(studio):
    async def scenario():
        db, flow = studio.db, studio.acceptance
        studio._insert_plan_steps(
            "parent",
            [{"id": "t3", "role": "security_review", "title": "second", "goal": "review"}],
            False,
        )
        for status in ("PREFLIGHT", "RUNNING", "VERIFICATION_GATE", "SUCCEEDED"):
            db.transition_step("parent:t3", status)
        db.update_step_fields(
            "parent:t3",
            checkpoint_sha=db.get_run("parent")["wip_commit_sha"],
            execution_status="SUCCEEDED",
            review_verdict="ACCEPTED",
        )
        run = await prepared(studio)
        with pytest.raises(ValueError):
            await flow.submit("parent", request(run, reviewers=run["reviewers"][:1]))
        studio.codex.execute_step.side_effect = [vote("ACCEPTED"), vote("CHANGES_REQUIRED")]
        run = await finish(studio, await flow.submit("parent", request(run)))
        assert run["summary"]["review_verdict"] == "CHANGES_REQUIRED"
        assert not run["summary"]["merge_allowed"]

    asyncio.run(scenario())


def test_no_implicit_review(studio):
    async def scenario():
        with studio.db.tx() as conn:
            conn.execute("UPDATE steps SET reviewer=0,review_verdict=NULL")
        studio.cfg.roles["security_review"].reviewer = False
        run = await prepared(studio)
        assert run["reviewers"] == []
        with pytest.raises(ValueError):
            await studio.acceptance.submit("parent", request(run, reviewers=["unknown"]))
        studio.cfg.roles["security_review"].reviewer = True
        run = await studio.acceptance.inspect("parent")
        with pytest.raises(ValueError):
            await studio.acceptance.submit("parent", request(run, share_summaries=False))
        studio.cfg.roles["security_review"].sandbox = "workspace-write"
        with pytest.raises(ValueError):
            await studio.acceptance.submit("parent", request(run))
        studio.codex.execute_step.assert_not_called()

    asyncio.run(scenario())


@pytest.mark.parametrize(("mode", "width"), [("light", 1440), ("dark", 375)])
def test_acceptance_dashboard(studio, tmp_path, mode, width):
    """Opt-in offline browser check against real run snapshots. No Studio server or CLI."""
    import json
    import os
    import tempfile

    chrome = os.environ.get("STUDIO_TEST_CHROME")
    if not chrome:
        pytest.skip("Set STUDIO_TEST_CHROME to a Chrome or Chromium executable")

    async def snapshots():
        flow = studio.acceptance
        initial = await flow.inspect("parent")
        pending = await flow.submit("parent", report(initial))
        accepted = await finish(studio, await flow.submit("parent", request(pending)))
        corrected = await flow.submit(
            "parent",
            report(
                accepted,
                outcome="FAILED",
                supersedes=pending["acceptance_history"][0]["id"],
                reason="repeat failed",
            ),
        )
        studio.codex.execute_step.return_value = vote("CHANGES_REQUIRED")
        rejected = await finish(studio, await flow.submit("parent", request(corrected)))
        return initial, pending, accepted, corrected, rejected

    ui = get_project_root() / "ui"
    html = (ui / "index.html").read_text()
    # Replace network bootstrap with local snapshots. Keep the actual dashboard code and styles.
    prefix, marker, _ = html.rpartition("      refreshQuotas(false);")
    assert marker
    data = json.dumps(asyncio.run(snapshots())).replace("<", r"\u003c")
    page = tmp_path / "dashboard.html"
    page.write_text(
        prefix.replace('"/assets/', f'"{ui.as_uri()}/assets/')
        + f"const mode = {json.dumps(mode)}, [initial, pending, accepted, corrected, rejected] = {data};"
        + Path(__file__).with_name("dashboard.js").read_text()
        + "</script></body></html>"
    )
    # Short paths keep Chrome's private Unix socket within platform limits.
    with tempfile.TemporaryDirectory(dir="/tmp") as scratch:
        html = subprocess.check_output(
            [
                chrome,
                "--headless",
                "--no-first-run",
                "--disable-background-networking",
                "--disable-sync",
                "--disable-default-apps",
                "--disable-component-update",
                f"--user-data-dir={scratch}/profile",
                f"--window-size={width},900",
                "--dump-dom",
                page.as_uri(),
            ],
            timeout=30,
            text=True,
            env={**os.environ, "TMPDIR": scratch},
        )
    assert f'data-checked="{mode}"' in html, html.split("<body", 1)[-1][:150]
