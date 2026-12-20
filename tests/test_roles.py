"""Role library integration with disposable YAML, SQLite and browser storage."""

import base64
import importlib.util
import json
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import uvicorn

from backend import config, engine
from backend.db import StateDB

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def registry(tmp_path, monkeypatch):
    # Redirect configuration and discovery caches before loading even the example.
    monkeypatch.setattr(config, "get_project_root", lambda: tmp_path)
    monkeypatch.setattr(engine, "get_project_root", lambda: tmp_path)
    cfg = config.load_config(ROOT / "examples/hybrid.yaml")
    roles = cfg.roles
    roles["security_review"].reviewer = True
    roles["security_review"].instructions = "Consult core_logic & <check> before accepting."
    roles["audit"] = roles["security_review"].model_copy(update={"name": "Quality review"})
    roles["reserve"] = roles["boilerplate"].model_copy(
        update={"name": "Backup writer", "enabled": False}
    )
    roles["lead"] = roles["planner"].model_copy(update={"name": "Design lead"})
    roles["implementation_copy"] = roles["boilerplate"].model_copy(update={"name": "Integration tests"})
    cfg.profiles = {
        "build": config.Profile(
            name="Build",
            planner="planner",
            workers=["core_logic", "security_review", "audit", "reserve"],
            require_review=True,
            verification_mode="external",
            external_scopes=["smoke"],
        ),
        "inspect": config.Profile(name="Inspection", planner="lead", workers=["security_review"]),
        "daily": config.Profile(
            name="Daily checks", planner="planner", workers=["boilerplate", "core_logic"]
        ),
    }
    cfg.default_profile = "build"
    config.save_config(cfg)
    return config.load_config()


def test_shared_registry_snapshot(registry, tmp_path):
    db = StateDB(tmp_path / "snapshot.db")
    original = registry.snapshot("build")
    try:
        db.create_run("saved", ".", "original", True, False, original)
        registry.roles["security_review"].instructions = "Updated for future work."
        config.save_config(registry)
        loaded = config.load_config()
        assert (
            loaded.snapshot("build")["roles"]["security_review"]
            == loaded.snapshot("inspect")["roles"]["security_review"]
        )
        assert loaded.snapshot("build")["workers"] == ["core_logic", "security_review", "audit"]
        assert db.run_profile("saved") == original
        assert db.run_profile("saved") != loaded.snapshot("build")
        assert loaded.profiles["build"].workers[-1] == "reserve"
    finally:
        db.close()


@pytest.fixture
def local_studio(registry, tmp_path):
    # No application lifespan, provider discovery or quota probes.
    shutil.copytree(ROOT / "ui", tmp_path / "ui")
    spec = importlib.util.spec_from_file_location("backend.role_fixture", ROOT / "backend/main.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.quota_monitor.get_all = AsyncMock(return_value={})
    module.engine.launch_run = AsyncMock(side_effect=AssertionError("Unexpected execution"))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        host = "127.0.0.1:" + str(sock.getsockname()[1])
        url = "http://" + host
        module.cfg.server.allowed_hosts.append(host)
        module.cfg.server.allowed_origins.append(url)
        server = uvicorn.Server(
            uvicorn.Config(module.app, lifespan="off", log_level="error", loop="asyncio")
        )
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            wait_for(lambda: server.started)
            yield url
            module.engine.launch_run.assert_not_called()
        finally:
            server.should_exit = True
            thread.join(timeout=5)
            module.db.close()


def wait_for(check):
    for _ in range(200):
        if check():
            return
        time.sleep(0.05)
    pytest.fail("Timed out waiting for the disposable Studio or browser")


@pytest.fixture
def browser():
    chrome = os.getenv("STUDIO_TEST_CHROME")
    if not chrome:
        pytest.skip("Set STUDIO_TEST_CHROME to a local Chrome or Chromium executable")
    ws = pytest.importorskip("websockets.sync.client")
    with tempfile.TemporaryDirectory(dir="/tmp") as folder:
        port_file = Path(folder) / "profile/DevToolsActivePort"
        args = [
            chrome,
            "--headless",
            "--no-first-run",
            "--disable-background-networking",
            "--disable-component-update",
            "--disable-sync",
            "--disable-default-apps",
            "--remote-debugging-port=0",
            f"--user-data-dir={port_file.parent}",
            "about:blank",
        ]
        with subprocess.Popen(
            args, env={**os.environ, "TMPDIR": folder}, stderr=subprocess.DEVNULL
        ) as proc:
            try:
                wait_for(port_file.exists)
                port, path = port_file.read_text().splitlines()
                with ws.connect(f"ws://127.0.0.1:{port}{path}", max_size=8 * 1024 * 1024) as client:
                    session = {}

                    def send(method, **params):
                        client.send(json.dumps({"id": 1, "method": method, "params": params, **session}))
                        while True:
                            msg = json.loads(client.recv(timeout=10))
                            if msg.get("method") == "Page.javascriptDialogOpening":
                                pytest.fail(msg["params"]["message"])
                            if "id" in msg:
                                assert "error" not in msg, msg
                                return msg["result"]

                    target = send("Target.createTarget", url="about:blank")
                    session.update(send("Target.attachToTarget", **target, flatten=True))
                    send("Page.enable")
                    try:
                        yield send
                    finally:
                        session.clear()
                        send("Browser.close")
            finally:
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.terminate()
                    proc.wait(timeout=5)


@pytest.mark.parametrize(("mode", "width", "height"), [("light", 1440, 960), ("dark", 375, 812)])
def test_roles_browser(browser, local_studio, mode, width, height):
    def js(expression):
        result = browser(
            "Runtime.evaluate", expression=expression, awaitPromise=True, returnByValue=True
        )
        assert "exceptionDetails" not in result, result.get("result", {}).get("description")
        return result["result"].get("value")

    def screenshot(label):
        if folder := os.getenv("STUDIO_ROLE_SCREENSHOTS"):
            js("Promise.all(document.getAnimations().map(a=>a.finished)).then(()=>true)")
            png = browser("Page.captureScreenshot", format="png")["data"]
            (Path(folder) / f"{label}-{mode}.png").write_bytes(base64.b64decode(png))

    browser(
        "Emulation.setDeviceMetricsOverride",
        width=width,
        height=height,
        deviceScaleFactor=1,
        mobile=False,
    )
    browser("Page.navigate", url=local_studio)
    ready = "document.querySelectorAll('#rolesContainer button').length > 0"
    wait_for(lambda: js(ready))
    js(f"""document.querySelector('[data-mode="{mode}"]').click();
            document.querySelector('.roles').scrollIntoView({{block:'start'}}); document.fonts.ready.then(()=>true)""")
    screenshot("profile")
    js("$('manageRoles').focus();$('manageRoles').click()")
    assert js("document.activeElement === $('roleSearch')")
    for kind in ("keyDown", "keyUp"):
        browser(
            "Input.dispatchKeyEvent", type=kind, key="Escape", code="Escape", windowsVirtualKeyCode=27
        )
    wait_for(lambda: js("!$('roleLibrary').open"))
    assert js("document.activeElement === $('manageRoles')")
    js("$('manageRoles').click()")
    screenshot("library")
    js("document.querySelector('[data-id=security_review] [data-edit]').click()")
    screenshot("shared")
    js("$('replaceRole').click()")
    screenshot("duplicate")
    js("$('cancelRole').click();document.querySelector('[data-id=security_review] [data-edit]').click()")
    js(Path(__file__).with_name("roles.js").read_text())
    assert config.load_config().profiles["build"].workers[0] == "implementation_copy_2"
    js("window.wasLoaded=true")
    browser("Page.reload")
    wait_for(lambda: js("!window.wasLoaded && " + ready))
    assert js("selectedProfile === 'daily' && !hasRoleDraft()")
    assert js("state.config.roles.security_review.name === 'Shared review'")
    assert js("state.config.profiles.build.workers[0] === 'implementation_copy_2'")


def test_shared_reviewer_invariant(registry, tmp_path):
    import yaml
    from pydantic import ValidationError

    cfg = registry.model_dump()
    cfg["profiles"]["inspect"]["require_review"] = True
    cfg["profiles"]["build"]["workers"].remove("audit")
    cfg["profiles"]["inspect"]["workers"].append("core_logic")
    cfg["profiles"]["daily"]["workers"].append("security_review")
    reviewer = cfg["roles"]["security_review"]
    for change in (
        {"enabled": False},
        {"reviewer": False},
        {"reviewer": False, "sandbox": "workspace-write"},
    ):
        with pytest.raises(ValidationError, match="Build.*Inspection"):
            config.OrchestratorConfig.model_validate(
                {**cfg, "roles": {**cfg["roles"], "security_review": {**reviewer, **change}}}
            )
    reviewer["reviewer"] = False
    path = tmp_path / "legacy.yaml"
    path.write_text(yaml.safe_dump(cfg))
    loaded = config.load_config(path)
    assert set(loaded.missing_reviewers()) == {"build", "inspect"}
    with pytest.raises(ValueError, match="Build"):
        config.save_config(loaded, path)
    for key in ("build", "inspect"):
        loaded.profiles[key].workers.append("audit")
    config.save_config(loaded, path)
    assert not config.load_config(path).missing_reviewers()


def test_conditional_save(local_studio, tmp_path):
    import concurrent.futures

    import httpx

    with httpx.Client(base_url=local_studio, trust_env=False) as client:
        data = client.get("/api/config").json()
        draft = data["config"]
        headers = {"If-Match": data["revision"]}
        assert client.put("/api/config", json=draft).status_code == 428
        draft["roles"]["audit"]["reviewer"] = False
        draft["roles"]["security_review"]["reviewer"] = False
        assert client.put("/api/config", headers=headers, json=draft).status_code == 422
        draft["roles"]["security_review"]["reviewer"] = True
        for override in ({"sandbox": "workspace-write"}, {"enabled": False}):
            invalid = {
                **draft,
                "roles": {
                    **draft["roles"],
                    "security_review": {**draft["roles"]["security_review"], **override},
                },
            }
            assert client.put("/api/config", headers=headers, json=invalid).status_code == 422
        # Remove the original and assign a replacement in one conditional write.
        draft["profiles"]["build"]["workers"].remove("security_review")
        assert client.put("/api/config", headers=headers, json=draft).status_code == 422
        draft["roles"]["audit"]["reviewer"] = True

        def submit(name):
            return client.put("/api/config", headers=headers, json={**draft, "default_profile": name})

        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            results = list(pool.map(submit, ["daily", "inspect"]))
        assert sorted(r.status_code for r in results) == [200, 412]
        latest = client.get("/api/config").json()
        assert latest["config"] == next(r.json()["config"] for r in results if r.status_code == 200)
        path = tmp_path / "orchestrator.yaml"
        path.write_text(latest["yaml"] + "# external edit\n")
        headers["If-Match"] = latest["revision"]
        assert submit("build").status_code == 412
        assert client.get("/api/config").json()["revision"] != latest["revision"]
        assert path.read_text().endswith("# external edit\n")
        assert (
            client.post("/api/runs", json={"goal": "x" * (data["mission_limit"] + 1)}).status_code == 422
        )


def seed_monitor(root, cfg):
    db = StateDB(root / "data/orchestrator.sqlite3")
    goal = "Make the import queue safe to resume\n" + (
        "Keep existing records intact. Test restarts, invalid input, and concurrent updates.\n" * 280
    )
    report = """## Recovery behavior

**Completed** the retry path. Each import now stores its cursor alongside the batch.

- Restarts skip committed rows.
- Invalid records remain visible in the rejection report.
- Duplicate submissions reuse the previous job identifier.

### Verification

| Scenario | Result |
| --- | --- |
| Interrupted write | Passed |
| Repeated request | Passed |
| Empty batch | Passed |

### Limitations

The concurrency tests use a local database. No production workloads were executed.
"""
    try:
        db.create_run("earlier", ".", "Inspect existing queue", False, True, cfg.snapshot())
        db.update_run("earlier", status="FAILED", error="Cancelled by operator")
        db.create_run("queue", ".", goal, False, True, cfg.snapshot())
        db.update_run(
            "queue",
            status="PAUSED_QUOTA",
            branch_name="jobs/import-recovery",
            base_sha="1" * 40,
            wip_commit_sha="b" * 40,
            plan_summary="Inspect, implement and review.",
        )
        for index, (key, title) in enumerate(
            [
                ("planner", "Plan safe recovery"),
                ("core_logic", "Persist import progress"),
                ("security_review", "Check restart safety"),
                ("audit", "Audit transaction boundaries"),
            ]
        ):
            role = cfg.roles[key].model_dump()
            tid = f"t{index}" if index else "plan"
            sid = "queue:" + tid
            db.create_step(
                {
                    **role,
                    "id": sid,
                    "run_id": "queue",
                    "task_id": tid,
                    "title": title,
                    "role": key,
                    "base_effort": role["effort"],
                    "goal": goal,
                    "target_files": ["queue.py", "test_queue.py"],
                    "depends_on": ["t1"] if index > 1 else [],
                    "verify_cmd": "pytest -q" if index == 1 else None,
                    "status": "SUCCEEDED" if index < 3 else "PAUSED_QUOTA",
                }
            )
            db.update_step_fields(
                sid,
                dispatch_count=2 if index == 1 else 1,
                execution_status="SUCCEEDED" if index < 3 else "PAUSED_QUOTA",
                token_usage={"total_tokens": 4012, "input_tokens": 3200, "cache_read_tokens": 2400},
            )
        db.update_step_fields("queue:plan", output_text='{"summary":"Inspect, implement and review."}')
        db.update_step_fields(
            "queue:t1",
            output_text=report + "\n" + goal,
            verification_status="PASSED",
            checkpoint_sha="b" * 40,
            verify_output="$ pytest -q (exit 0)\n54 passed",
        )
        db.update_step_fields(
            "queue:t2",
            review_verdict="CHANGES_REQUIRED",
            output_text="**Recheck** the rollback path. <script>throw 1</script>",
            structured_json=json.dumps(
                {"response": "original response", "structured": {"findings": "Review"}}
            ),
        )
        with db.tx():
            for i in range(1250):
                db.record_event("queue", "item_event", {"text": f"Batch {i} checked"}, "queue:t1")
            db.record_event("queue", "paused_quota", {"reason": "Quota pause"}, "queue:t3")
    finally:
        db.close()


@pytest.mark.parametrize("width", [1440, 375])
@pytest.mark.parametrize("mode", ["light", "dark"])
def test_monitor_browser(browser, local_studio, registry, tmp_path, mode, width):
    seed_monitor(tmp_path, registry)

    def js(expr):
        result = browser("Runtime.evaluate", expression=expr, awaitPromise=True, returnByValue=True)
        assert "exceptionDetails" not in result, result.get("result", {}).get("description")
        return result["result"].get("value")

    def click(selector):
        x, y = js(f"""(()=>{{const el=document.querySelector({json.dumps(selector)});
          el.scrollIntoView({{block:'center'}});const b=el.getBoundingClientRect();
          return [b.x+b.width/2,b.y+b.height/2]}})()""")
        for kind in ["mousePressed", "mouseReleased"]:
            browser("Input.dispatchMouseEvent", type=kind, x=x, y=y, button="left", clickCount=1)

    def capture(name, selector):
        if folder := os.getenv("STUDIO_MONITOR_SCREENSHOTS"):
            js(f"""document.querySelector('{selector}').scrollIntoView({{block:'start'}});
                document.fonts.ready.then(()=>true)""")
            time.sleep(0.25)
            png = browser("Page.captureScreenshot", format="png")["data"]
            (Path(folder) / f"{name}-{mode}-{width}.png").write_bytes(base64.b64decode(png))

    browser(
        "Emulation.setDeviceMetricsOverride", width=width, height=960, deviceScaleFactor=1, mobile=False
    )
    browser("Page.navigate", url=local_studio)
    wait_for(lambda: js("document.querySelectorAll('.historyEntry').length === 2"))
    js(f"""document.querySelector('[data-mode="{mode}"]').click();selectRun('queue').then(()=>true)""")
    wait_for(lambda: js("stream.matches.length === 1251"))
    assert js(
        "!document.querySelector('.instructions[open]') && $('activeRunTitle').innerText.length < 240"
    )
    assert js("$('activeRunTitle').querySelector('pre').textContent === state.activeRun.goal")
    assert js("document.body.scrollWidth<=innerWidth")
    capture("monitor", "#activeRunCard")
    click('[data-node="t1"]')
    assert js("document.activeElement.classList.contains('selected')")
    click(".selected .taskResults summary")
    wait_for(lambda: js("!!document.querySelector('.selected table')"))
    capture("result", ".selected")
    click(".selected [data-read-result]")
    assert js("$('resultReader').open && $('readerBody').scrollWidth <= $('readerBody').clientWidth")
    capture("reader", "#resultReader")
    for kind in ("keyDown", "keyUp"):
        browser("Input.dispatchKeyEvent", type=kind, key="Escape", code="Escape", windowsVirtualKeyCode=27)
    wait_for(lambda: js("!$('resultReader').open"))
    assert js("document.activeElement.matches('[data-read-result]')")
    outcome = js(Path(__file__).with_name("monitor.js").read_text() + ".catch(e=>e.stack)")
    assert outcome is True, outcome
    capture("stream", "#logFilters")
    click("#logSearch")
    browser("Input.insertText", text="Batch 0 checked")
    wait_for(lambda: js("stream.matches.length === 1"))
    click("#copyFiltered")
    wait_for(
        lambda: js(
            "window.copied?.includes('Batch 0 checked') && !window.copied.includes('Batch 1 checked')"
        )
    )
    click("#copyLog")
    wait_for(lambda: js("window.copied.split('\\n').length === 1251"))
    js("selectRun('earlier').then(()=>true)")
    assert js("!$('logSearch').value && !$('dagGrid').querySelector('article') && !focusStep")
    click("#goalInput")
    browser("Input.insertText", text="a" * 32001)
    assert js("$('goalInput').value.length===32001 && !$('goalInput').checkValidity()")
    assert js("$('goalInput-count').innerText.includes('Remove')")
    assert js("document.body.scrollWidth<=innerWidth")

    # An editor on disk changed the saved file without sending a WebSocket event.
    path = tmp_path / "orchestrator.yaml"
    path.write_text(path.read_text() + "# other editor\n")
    js("state.config.roles.audit.name='Unsaved reviewer'; renderRoles();saveRoleConfig()")
    assert js("roleConflict && state.config.roles.audit.name==='Unsaved reviewer'")
    assert js(
        "$('configChanges').textContent.includes('Unsaved reviewer') && !$('configConflict').hidden"
    )
    assert path.read_text().endswith("# other editor\n")
    js("window.confirm=()=>true; $('reloadSettings').click()")
    wait_for(lambda: js("!roleConflict && !hasRoleDraft()"))
    assert js("state.config.roles.audit.name!=='Unsaved reviewer'")
