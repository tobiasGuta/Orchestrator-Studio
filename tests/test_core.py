from __future__ import annotations

import asyncio
import pathlib
import subprocess
import pytest
from fastapi.testclient import TestClient

from backend.adapters.antigravity import (
    classify_agy_stderr_error,
    parse_agy_reset_duration_seconds,
)
from backend.adapters.codex import CodexAdapter, classify_codex_error
from backend.config import (
    PolicyConfig,
    RoleConfig,
    build_sanitized_env,
    load_config,
)
from backend.db import StateDB
from backend.proc import iter_ndjson_safe
from backend.quota import (
    parse_antigravity_usage_json,
    parse_codex_ratelimits_response,
)
from backend.worktree import (
    checkpoint_wip,
    create_peer_worktree,
    get_unified_diff,
    list_deleted_test_files,
)


def test_strict_pinning_policy_rejects_fallback_and_downgrade():
    with pytest.raises(ValueError, match="allow_model_fallback"):
        PolicyConfig(allow_model_fallback=True)
    with pytest.raises(ValueError, match="allow_effort_downgrade"):
        PolicyConfig(allow_effort_downgrade=True)


def test_astra_rejects_none_effort():
    with pytest.raises(ValueError):
        RoleConfig(provider="openai", model="gpt-6.3-astra", effort="none")
    ok = RoleConfig(provider="openai", model="gpt-6.3-astra", effort="xhigh", escalate_to=["max"])
    assert ok.effort == "xhigh"


def test_sanitized_env_strips_api_keys(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "secret1")
    monkeypatch.setenv("OPENAI_API_KEY", "secret2")
    monkeypatch.setenv("CODEX_API_KEY", "secret3")
    monkeypatch.setenv("AGY_ADC_AUTH", "1")
    env = build_sanitized_env()
    for key in ("GEMINI_API_KEY", "OPENAI_API_KEY", "CODEX_API_KEY", "AGY_ADC_AUTH"):
        assert key not in env
    assert env["AGY_CLI_DISABLE_AUTO_UPDATE"] == "true"


def test_antigravity_quota_parser_disabled_5h_and_sentinel():
    payload = {
        "command": {
            "name": "usage",
            "data": {
                "groups": [
                    {
                        "name": "Gemini Models",
                        "buckets": [
                            {
                                "id": "gemini-weekly",
                                "window": "weekly",
                                "remaining_fraction": 0.88,
                                "reset_time": "2026-12-23T08:01:16Z",
                            },
                            {
                                "id": "gemini-5h",
                                "window": "5h",
                                "remaining_fraction": 1.0,
                                "reset_time": "1970-01-01T00:00:00Z",
                            },
                        ],
                    },
                    {
                        "name": "Claude and GPT models",
                        "buckets": [
                            {
                                "id": "3p-weekly",
                                "window": "weekly",
                                "remaining_fraction": 0.0,
                                "reset_time": "2026-12-23T08:46:20Z",
                            },
                            {"id": "3p-5h", "window": "5h", "disabled": True, "remaining_fraction": 1.0},
                        ],
                    },
                ]
            },
        }
    }
    rep = parse_antigravity_usage_json(payload)
    headroom, reset_iso, bid = rep.effective_headroom_for_model("gemini-4-neon")
    assert headroom == pytest.approx(0.88)
    assert bid == "gemini-weekly"
    assert reset_iso == "2026-12-23T08:01:16Z"
    b5h = [b for b in rep.buckets if b.bucket_id == "gemini-5h"][0]
    assert b5h.reset_time is None

    h3p, r3p, b3p = rep.effective_headroom_for_model("claude-opus-5-5")
    assert h3p == 0.0
    assert b3p == "3p-weekly"
    assert r3p == "2026-12-23T08:46:20Z"


def test_codex_ratelimits_parser_classifies_by_window_duration():
    payload = {
        "id": 2,
        "result": {
            "rateLimits": {
                "limitId": "codex",
                "primary": {"usedPercent": 25, "windowDurationMins": 300, "resetsAt": 1779459394},
                "secondary": {"usedPercent": 100, "windowDurationMins": 10080, "resetsAt": 1779826837},
            }
        },
    }
    rep = parse_codex_ratelimits_response(payload)
    by_id = {b.bucket_id: b for b in rep.buckets}
    assert by_id["codex-5h"].remaining_fraction == pytest.approx(0.75)
    assert by_id["codex-weekly"].remaining_fraction == pytest.approx(0.0)
    h, r, bid = rep.effective_headroom_for_model("gpt-6.3-astra")
    assert h == 0.0
    assert bid == "codex-weekly"
    assert r is not None and r.endswith("Z")


def test_agy_exit3_ignores_retryable_true_on_quota_exhausted():
    agy_err = [
        {
            "short_error": "RESOURCE_EXHAUSTED (code 429): Individual quota reached. Resets in 1h1m35s.",
            "status": "RESOURCE_EXHAUSTED",
            "error_code": 429,
            "retryable": True,
        }
    ]
    status, msg, sec = classify_agy_stderr_error(agy_err, [], exit_code=3)
    assert status == "QUOTA_EXHAUSTED"
    assert sec == 3695
    assert parse_agy_reset_duration_seconds("Resets in 2d3h4m5s") == (2 * 86400 + 3 * 3600 + 4 * 60 + 5)


def test_codex_argv_places_overrides_before_resume():
    cfg = load_config()
    adapter = CodexAdapter(cfg)
    cmd = adapter.build_command(
        worktree_path=".",
        model="gpt-6.3-astra",
        effort="high",
        sandbox="workspace-write",
        resume_thread_id="0199a213-81c0-7800-8aa1-bbab2a035a53",
    )
    resume_idx = cmd.index("resume")
    assert cmd.index("--json") < resume_idx
    assert cmd.index("-m") < resume_idx
    assert cmd.index("-c") < resume_idx
    assert cmd[cmd.index("-c") + 1] == 'model_reasoning_effort="high"'
    assert cmd[-1] == "-"


def test_codex_error_classification():
    assert classify_codex_error("Error: usageLimitExceeded for 5h bucket") == "QUOTA_EXHAUSTED"
    assert classify_codex_error("JSON-RPC -32001: Selected model is at capacity") == "OVERLOAD"
    assert classify_codex_error("Invalid flag --foo") == "HARD_ERROR"


def test_iter_ndjson_safe_handles_oversized_lines():
    async def _run():
        reader = asyncio.StreamReader(limit=64)
        huge = b'{"big":"' + (b"x" * 300) + b'"}\n'
        normal = b'{"event":"result","ok":true}\n'
        reader.feed_data(huge + normal)
        reader.feed_eof()
        return [item async for item in iter_ndjson_safe(reader)]

    items = asyncio.run(_run())
    assert items[0] == {"_orchestrator_warning": "oversized_ndjson_line_dropped"}
    assert items[1] == {"event": "result", "ok": True}


def test_sqlite_wal_state_machine_and_session_persistence(tmp_path: pathlib.Path):
    db = StateDB(tmp_path / "state.sqlite3")
    db.create_run("run-1", ".", "test goal", simulate=True, require_approval=False)
    db.create_step(
        {
            "id": "run-1:t1",
            "run_id": "run-1",
            "task_id": "t1",
            "title": "Step 1",
            "role": "core_logic",
            "provider": "openai",
            "model": "gpt-6.3-astra",
            "effort": "medium",
            "base_effort": "medium",
            "sandbox": "workspace-write",
            "goal": "Do work",
        }
    )
    db.transition_step("run-1:t1", "PREFLIGHT")
    db.transition_step("run-1:t1", "RUNNING")
    db.upsert_worker_session(
        run_id="run-1",
        step_id="run-1:t1",
        engine="openai",
        model="gpt-6.3-astra",
        effort="medium",
        worktree_path="/tmp/wt",
        status="RUNNING",
        external_session_id="thread-abc-123",
        pid=1234,
        pgid=1234,
    )
    sess = db.get_worker_session("run-1", "run-1:t1")
    assert sess is not None and sess["external_session_id"] == "thread-abc-123"
    db.transition_step("run-1:t1", "PAUSED_QUOTA", wake_at="2026-12-19T00:00:00Z")
    with pytest.raises(ValueError, match="Illegal step state transition"):
        db.transition_step("run-1:t1", "SUCCEEDED")


def test_peer_worktree_checkpoint_and_tamper_detection(tmp_path: pathlib.Path):
    repo = tmp_path / "demo_repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
    (repo / "app.py").write_text("x = 1\n")
    (repo / "test_app.py").write_text("def test_ok(): assert True\n")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)

    async def _run():
        wt = await create_peer_worktree(str(repo), "run-wt1")
        wt_path = pathlib.Path(wt.worktree_path)
        assert wt_path.exists()
        assert not str(wt_path).startswith(str(repo))
        (wt_path / "app.py").write_text("x = 2\n")
        stat, diff = await get_unified_diff(str(wt_path), wt.base_sha)
        assert "app.py" in stat and "+x = 2" in diff
        sha = await checkpoint_wip(str(wt_path), "WIP quota pause")
        assert sha and sha != wt.base_sha
        (wt_path / "test_app.py").unlink()
        deleted = await list_deleted_test_files(str(wt_path), wt.base_sha)
        assert "test_app.py" in deleted

    asyncio.run(_run())


@pytest.fixture
def isolated_client(tmp_path, monkeypatch):
    import backend.config as config
    import shutil

    shutil.copy(config.get_config_path(), tmp_path / "orchestrator.yaml")
    monkeypatch.setattr(config, "get_project_root", lambda: tmp_path)
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "backend.isolated_main", pathlib.Path(__file__).parents[1] / "backend/main.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.app.state.test_db = module.db
    module.app.state.test_module = module
    yield TestClient(module.app, client=("127.0.0.1", 50000))
    module.db.close()


def test_folder_browser(tmp_path, isolated_client):
    headers = {"host": "localhost:8765", "origin": "http://localhost:8765"}
    repo = tmp_path / "Sample repo"
    repo.mkdir()
    (repo / ".git").write_text("gitdir: ../metadata")
    (repo / "private.txt").write_text("not a directory")
    path = {"path": str(repo)}
    assert isolated_client.post("/api/folders", headers={"host": headers["host"]}, json=path).status_code == 403
    result = isolated_client.post("/api/folders", headers=headers, json=path)
    assert result.status_code == 200
    assert result.json() == {"path": str(repo), "parent": str(tmp_path), "repository": True, "folders": []}
    listing = isolated_client.post("/api/folders", headers=headers, json={"path": str(tmp_path)}).json()
    assert not listing["repository"]
    assert {"name": repo.name, "path": str(repo)} in listing["folders"]
    missing = {"path": str(tmp_path / "missing")}
    assert isolated_client.post("/api/folders", headers=headers, json=missing).status_code == 400


def test_fastapi_loopback_security_and_config_endpoint(isolated_client):
    client = isolated_client
    r_ok = client.get("/api/config", headers={"host": "127.0.0.1:8765"})
    assert r_ok.status_code == 200
    assert r_ok.json()["config"]["policy"]["allow_model_fallback"] is False

    r_bad_host = client.get("/api/config", headers={"host": "evil.example.com"})
    assert r_bad_host.status_code == 403

    r_bad_origin = client.get(
        "/api/config",
        headers={"host": "127.0.0.1:8765", "origin": "https://attacker.example"},
    )
    assert r_bad_origin.status_code == 403

    from starlette.websockets import WebSocketDisconnect

    host = "localhost:8765"
    origin = "http://" + host
    config = r_ok.json()["config"]
    config["policy"]["require_plan_approval"] = False
    assert client.put("/api/config", headers={"host": host, "origin": "null"}, json=config).status_code == 403
    assert client.put("/api/config", headers={"host": host, "If-Match": r_ok.json()["revision"]}, json=config).status_code == 200
    config["providers"]["openai"]["binary"] = "other"
    assert client.put("/api/config", headers={"host": host}, json=config).status_code == 403
    assert client.get("/api/config", headers={"host": host.upper()}).status_code == 200
    for headers in [
        {"host": "evil.example", "origin": origin},
        {"host": host},
        {"host": host, "origin": "null"},
    ]:
        with pytest.raises(WebSocketDisconnect), client.websocket_connect("/ws", headers=headers):
            pass
    with client.websocket_connect("/ws", headers={"host": host, "origin": origin}) as ws:
        assert ws.receive_json()["type"] == "hello"


def test_history_actions(isolated_client, tmp_path):
    client = isolated_client
    client.headers["host"] = "localhost:8765"
    db = client.app.state.test_db
    repo = tmp_path / "worktree"
    repo.mkdir()
    marker = repo / "keep.txt"
    marker.write_text("unchanged")
    db.create_run("sample", str(repo), "Original goal", True, True)
    db.update_run("sample", status="RUNNING", worktree_path=str(repo))
    db.record_event("sample", "example", {})
    url = "/api/runs/sample"
    assert client.delete(url).status_code == 409
    assert client.patch(url, json={"name": " "}).status_code == 400
    result = client.patch(url, json={"name": "First draft"}).json()["run"]
    assert result["display_name"] == "First draft"
    assert result["goal"] == "Original goal"
    db.update_run("sample", status="SUCCEEDED")
    assert client.delete(url).status_code == 200
    assert client.get(url).status_code == 404
    assert not db.list_events("sample")
    assert marker.read_text() == "unchanged"


def test_history_migration(tmp_path):
    import sqlite3

    path = tmp_path / "old.sqlite"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE runs (id TEXT PRIMARY KEY, goal TEXT, simulate INTEGER, require_approval INTEGER)")
        conn.execute("INSERT INTO runs VALUES ('existing', 'Keep this', 1, 1)")
    conn.close()
    for _ in range(2):
        db = StateDB(path)
        try:
            previous = db.get_run("existing")
            assert previous["display_name"] is None
            assert previous["goal"] == "Keep this"
        finally:
            db.close()


def test_launch_expands_bare_tilde(isolated_client, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    response = isolated_client.post(
        "/api/runs",
        headers={"host": "localhost:8765"},
        json={"goal": "review", "repo_path": "~", "simulate": True},
    )
    assert response.status_code == 200
    assert response.json()["run"]["repo_path"] == str(tmp_path)


def test_config_save_responses_match_each_request(isolated_client, monkeypatch):
    import yaml

    module = isolated_client.app.state.test_module
    first = module.cfg.model_copy(deep=True)
    second = first.model_copy(deep=True)
    first.policy.require_plan_approval = True
    second.policy.require_plan_approval = False
    broadcasts = []

    async def delayed_broadcast(message):
        await asyncio.sleep(0)
        broadcasts.append(message["config"])

    monkeypatch.setattr(module.ws_hub, "broadcast", delayed_broadcast)

    async def run():
        revision = (await module.get_config())["revision"]
        one = await module.update_config(first, revision)
        two = await module.update_config(second, one["revision"])
        return one, two

    replies = asyncio.run(run())
    assert broadcasts == [first.model_dump(mode="json"), second.model_dump(mode="json")]
    for reply, expected in zip(replies, broadcasts, strict=True):
        assert reply["config"] == expected == yaml.safe_load(reply["yaml"])
    assert module.engine.cfg == load_config() == second


def test_dashboard_revalidates_styles(isolated_client):
    isolated_client.headers["host"] = "localhost:8765"
    css = isolated_client.get("/assets/team.css")
    assert css.status_code == 200 and ".teamTree" in css.text
    assert css.headers["cache-control"] == "no-cache"
    cached = isolated_client.get("/assets/team.css", headers={"If-None-Match": css.headers["etag"]})
    assert cached.status_code == 304
    assert cached.headers["cache-control"] == "no-cache"


def test_remote_access(isolated_client):
    from starlette.websockets import WebSocketDisconnect

    app = isolated_client.app
    app.state.test_module.cfg.server.host = "0.0.0.0"
    app.state.remote_password = "test-password"
    remote = TestClient(app, base_url="http://192.0.2.1:8765", client=("192.0.2.2", 50000))
    assert remote.get("/api/config").status_code == 401
    assert remote.get("/api/config", auth=("studio", "wrong")).status_code == 401
    assert remote.get("/api/config", auth=("studio", "test-password")).status_code == 200
    headers = {"origin": "http://192.0.2.1:8765"}
    with pytest.raises(WebSocketDisconnect), remote.websocket_connect("ws://192.0.2.1:8765/ws", headers=headers):
        pass


@pytest.mark.parametrize("case", ["dry", "unchanged", "review", "verification", "conditional", "manual"])
def test_merge_endpoint_enforces_snapshot_gates(isolated_client, tmp_path, monkeypatch, case):
    from unittest.mock import AsyncMock

    module = isolated_client.app.state.test_module
    db = module.db
    isolated_client.headers["host"] = "localhost:8765"
    profile = module.cfg.snapshot()
    profile["verification_mode"] = "none"
    profile["require_review"] = case == "review"
    profile["require_verification"] = case == "verification"
    db.create_run("sample", str(tmp_path), "goal", case == "dry", False, profile)
    db.create_step(
        {
            "id": "sample:t1",
            "task_id": "t1",
            "run_id": "sample",
            "role": "worker",
            "title": "work",
            "goal": "goal",
            "model": "gpt-6.3-astra",
            "provider": "openai",
            "effort": "high",
            "base_effort": "high",
            "sandbox": "read-only" if case == "conditional" else "workspace-write",
            "reviewer": case == "conditional",
            "status": "SUCCEEDED",
        }
    )
    if case == "conditional":
        db.update_step_fields(
            "sample:t1", review_verdict="ACCEPT_FOR_CONFINED_VERIFICATION", checkpoint_sha="end"
        )
    db.update_run(
        "sample",
        status="SUCCEEDED",
        source_changes=True,
        worktree_path=str(tmp_path),
        base_sha="start",
        branch_name="orch/sample",
        base_branch="main",
        wip_commit_sha="end",
    )
    compare = AsyncMock(return_value=case != "unchanged")
    merge = AsyncMock(return_value=(True, "done"))
    from backend import followup

    identity = {"baseline": "start", "checkpoint": "end"}
    monkeypatch.setattr(followup, "checkpoint_identity", AsyncMock(return_value=identity))
    monkeypatch.setattr(followup, "source_changes", compare)
    monkeypatch.setattr(module, "merge_worktree_to_main", merge)
    response = isolated_client.post("/api/runs/sample/merge")
    if case == "manual":
        assert response.status_code == 200
        merge.assert_awaited_once_with(
            str(tmp_path),
            "orch/sample",
            str(tmp_path),
            "end",
            identity=identity,
            base_branch="main",
            squash=False,
        )
    else:
        assert response.status_code == 409
        merge.assert_not_called()
        assert db.list_events("sample") == []
    if case == "dry":
        compare.assert_not_called()


def test_full_stream_includes_events_outside_monitor_window(isolated_client):
    client = isolated_client
    client.headers["host"] = "localhost:8765"
    db = client.app.state.test_db
    db.create_run("log", ".", "sample", True, False)
    db.create_run("other", ".", "separate", True, False)
    with db.tx():
        for index in range(305):
            db.record_event("log", "step_update", {"text_delta": str(index)}, "log:t1")
        db.record_event("other", "step_update", {"text_delta": "unrelated"})
    assert len(client.get("/api/runs/log").json()["events"]) == 300
    events = client.get("/api/runs/log/events").json()["events"]
    assert [event["payload"]["text_delta"] for event in events] == [str(i) for i in range(305)]
    assert client.get("/api/runs/missing/events").status_code == 404


def test_external_api_rechecks_at_merge(isolated_client, tmp_path, monkeypatch):
    from backend import worktree

    client = isolated_client
    module = client.app.state.test_module
    db = module.db
    client.headers["host"] = "localhost:8765"
    repo = tmp_path / "original"
    repo.mkdir()
    for args in (
        ["init", "-b", "main"],
        ["config", "user.name", "Test"],
        ["config", "user.email", "test@example.org"],
        ["commit", "--allow-empty", "-m", "A"],
    ):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
    info = asyncio.run(create_peer_worktree(str(repo), "audit"))
    path = pathlib.Path(info.worktree_path)
    (path / "code").write_text("B")
    checkpoint = asyncio.run(checkpoint_wip(str(path), "implementation"))
    db.create_run("audit", str(repo), "goal", False, False)
    db.create_step(
        {
            "id": "audit:t1",
            "run_id": "audit",
            "task_id": "t1",
            "title": "implement",
            "role": "writer",
            "provider": "openai",
            "model": "gpt-6.3-astra",
            "base_effort": "high",
            "effort": "high",
            "sandbox": "workspace-write",
            "status": "SUCCEEDED",
            "goal": "implement",
        }
    )
    db.update_run(
        "audit",
        status="SUCCEEDED",
        worktree_path=str(path),
        branch_name=info.branch_name,
        base_branch=info.base_branch,
        base_sha=info.base_sha,
        wip_commit_sha=checkpoint,
    )
    base = "/api/runs/audit"
    bound = {"checkpoint": checkpoint, "revision": 0}
    policy = {
        **bound,
        "verification_mode": "external",
        "external_assurance": "operator",
        "external_scopes": ["lab"],
        "require_review": False,
        "reason": "lab only",
    }
    assert client.post(base + "/requirements", json=policy).status_code == 200
    assert client.post(base + "/merge").status_code == 409
    evidence = {
        **bound,
        "revision": 1,
        "scope": "lab",
        "outcome": "PASSED",
        "procedure": "manual",
        "version": "1",
        "summary": "observed",
        "environment": "lab",
        "limitations": "local",
        "verifier": "operator",
        "references": ["opaque"],
    }
    assert client.post(base + "/evidence", json={**evidence, "tree": "spoof"}).status_code == 422
    assert (
        client.post(
            base + "/evidence", headers={"origin": "https://invalid.invalid"}, json=evidence
        ).status_code
        == 403
    )
    assert client.post(base + "/evidence", json=evidence).json()["run"]["summary"]["merge_allowed"]
    assert client.post(base + "/evidence", json=evidence).status_code == 409
    assert client.post(base + "/merge", json=bound).status_code == 409
    assert client.delete(base).status_code == 409

    async def drift(*args, **kwargs):
        (path / "unexpected").write_text("drift before merge")
        return await worktree.merge_worktree_to_main(*args, **kwargs)

    monkeypatch.setattr(module, "merge_worktree_to_main", drift)
    bound["revision"] = 2
    assert client.post(base + "/merge", json=bound).status_code == 409
    assert not (repo / "code").exists()
    assert client.get(base).json()["run"]["summary"]["external_status"] == "STALE"
    (path / "unexpected").unlink()
    monkeypatch.setattr(module, "merge_worktree_to_main", worktree.merge_worktree_to_main)
    assert client.post(base + "/merge", json=bound).status_code == 200
    assert (repo / "code").read_text() == "B"
    assert client.post(base + "/merge", json=bound).status_code == 409


def test_merge_api_pins_branch_and_squashes(isolated_client, tmp_path):
    client = isolated_client
    client.headers["host"] = "localhost:8765"
    db = client.app.state.test_db
    repo = tmp_path / "source"
    repo.mkdir()

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=repo).decode().strip()

    git("init", "-b", "main")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.org")
    git("commit", "--allow-empty", "-m", "initial")
    info = asyncio.run(create_peer_worktree(str(repo), "feature"))
    (pathlib.Path(info.worktree_path) / "result").write_text("ready")
    sha = asyncio.run(checkpoint_wip(info.worktree_path, "checkpoint"))
    db.create_run("feature", str(repo), "implement", False, False, base_branch=info.base_branch)
    db.create_step(
        dict(
            id="feature:t1",
            run_id="feature",
            task_id="t1",
            title="write",
            role="writer",
            provider="openai",
            model="gpt-6.3-astra",
            effort="high",
            base_effort="high",
            sandbox="workspace-write",
            status="SUCCEEDED",
            goal="write",
        )
    )
    db.update_run(
        "feature",
        status="SUCCEEDED",
        base_sha=info.base_sha,
        wip_commit_sha=sha,
        worktree_path=info.worktree_path,
        branch_name=info.branch_name,
    )
    db.record_event("feature", "file_warning", {"message": "Check result"})
    url = "/api/runs/feature"
    diff = client.get(url + "/diff").json()
    assert "Check result" in diff["stat"] and diff["warnings"]
    git("switch", "-c", "other")
    assert client.post(url + "/merge").status_code == 409
    git("switch", "main")
    assert client.post(url + "/merge?squash=true").status_code == 200
    assert (repo / "result").read_text() == "ready"
    assert sha not in git("rev-list", "HEAD").splitlines()
