"""Studio, WebSocket, HTTP and CDP, all confined to a disposable project."""

import asyncio
import base64
import importlib.util
import os
import shutil
import socket
import threading
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import uvicorn
from fastapi.testclient import TestClient
from test_roles import ROOT, wait_for

from backend import config, engine

pytest_plugins = ["test_roles"]


@pytest.fixture
def studio(studio_service):
    with studio_service() as running:
        yield running


@pytest.fixture
def studio_service(tmp_path, monkeypatch):
    """Allow a second server to reopen the same disposable database and address."""
    monkeypatch.setattr(config, "get_project_root", lambda: tmp_path)
    monkeypatch.setattr(engine, "get_project_root", lambda: tmp_path)
    shutil.copytree(ROOT / "ui", tmp_path / "ui")
    for source in [ROOT / "examples/hybrid.yaml", ROOT / "plan.schema.json"]:
        shutil.copy(
            source, tmp_path / ("orchestrator.yaml" if source.suffix == ".yaml" else source.name)
        )
    return serve_studio


@contextmanager
def serve_studio(port=0):
    spec = importlib.util.spec_from_file_location("backend.adaptive_fixture", ROOT / "backend/main.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    m.quota_monitor.get_all = AsyncMock(return_value={})
    m.engine._run_live_worker = AsyncMock(side_effect=AssertionError("No live workers"))
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", port))
        if port:
            asyncio.run(m.engine.recover_on_boot())
        host = "127.0.0.1:" + str(sock.getsockname()[1])
        url = "http://" + host
        m.cfg.server.allowed_hosts.append(host)
        m.cfg.server.allowed_origins.append(url)
        server = uvicorn.Server(
            uvicorn.Config(m.app, lifespan="off", log_level="error", loop="asyncio")
        )
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            wait_for(lambda: server.started)
            yield m, url
            m.engine._run_live_worker.assert_not_called()
        finally:
            server.should_exit = True
            thread.join(timeout=5)
            m.db.close()


def test_revision_api(studio):
    m, url = studio
    client = TestClient(m.app, base_url=url, client=("127.0.0.1", 50000))
    assert client.get("/api/runs/missing/adaptive").status_code == 404
    assert client.post("/api/runs/missing/adaptive", json={"action": "force"}).status_code == 422
    assert client.post("/api/runs", json={"goal": "inspect", "scenario": "replan"}).status_code == 400
    import httpx

    with httpx.Client(base_url=url, trust_env=False) as http:
        rid = http.post(
            "/api/runs",
            json={"goal": "inspect", "scenario": "replan", "simulate": True, "require_approval": False},
        ).json()["run"]["id"]
        path = "/api/runs/" + rid + "/adaptive"

        def details():
            return http.get(path).json()

        wait_for(lambda: details()["status"] == "AWAITING_REPLAN")
        generate = {"action": "generate", "version": 1, "binding": details()["authorization"]}
        assert http.post(path, json=generate).status_code == 200
        assert http.post(path, json=generate).status_code == 409
        wait_for(lambda: details()["status"] == "AWAITING_REPLAN_APPROVAL")
        reject = {"action": "reject", "version": 2, "binding": details()["revisions"][-1]["binding"]}
        assert http.post(path, json=dict(reject, action="approve", binding="0" * 64)).status_code == 409
        assert http.post(path, json=reject).status_code == 200
        assert http.post(path, json=dict(reject, action="approve")).status_code == 409
        assert details()["status"] == "REPLAN_REJECTED"


@pytest.mark.parametrize("width,height", [(1440, 960), (375, 812)])
def test_adaptive_browser(studio, browser, width, height):
    _, url = studio

    def js(code):
        result = browser("Runtime.evaluate", expression=code, awaitPromise=True, returnByValue=True)
        assert "exceptionDetails" not in result, result
        return result["result"].get("value")

    def until(code):
        wait_for(lambda: js(code))

    def click(selector):
        until(f"document.querySelector({selector!r})?.getClientRects().length > 0")
        js(f"document.querySelector({selector!r}).click()")

    def inspect(label):
        js("$('adaptive').scrollIntoView({block:'start',behavior:'instant'})")
        assert js(
            "document.documentElement.scrollWidth <= innerWidth && $('adaptive').scrollWidth <= $('adaptive').clientWidth + 1"
        )
        if dest := os.getenv("STUDIO_ADAPTIVE_SCREENSHOTS"):
            raw = browser("Page.captureScreenshot", format="png")["data"]
            (Path(dest) / f"{label}-{width}.png").write_bytes(base64.b64decode(raw))

    browser(
        "Emulation.setDeviceMetricsOverride",
        width=width,
        height=height,
        deviceScaleFactor=1,
        mobile=False,
    )
    browser(
        "Page.addScriptToEvaluateOnNewDocument",
        source="""
        window.WebSocket=class extends WebSocket {constructor(...args) { super(...args);window.testSocket=this; }};
        window.errors=[];window.addEventListener('error',e=>errors.push(e.message));
    """,
    )
    browser("Page.navigate", url=url)
    until(
        "document.querySelectorAll('#rolesContainer button').length > 0 && window.testSocket?.readyState===1"
    )
    js("""$('goalInput').value='Check <img src=x onerror=alert(1)> compatibility';
          $('scenario').value='replan';$('scenario').dispatchEvent(new Event('change',{bubbles:true}))""")
    click('[data-action="launchRun"]')
    click('[data-action="approveRun"]')
    until("document.querySelector('[data-replan=generate]')?.offsetWidth")
    assert not js("document.querySelector('[data-replan=approve]')!==null")
    inspect("discovery")
    # Miss the proposal notification deliberately, then rebuild from the persisted state.
    js("""testSocket.close();(async()=>{
        const path='/api/runs/'+state.activeRunId+'/adaptive';
        const data=await api(path);
        await api(path,{method:'POST',body:JSON.stringify({action:'generate',version:1,binding:data.authorization})});
    })()""")
    until(
        "window.testSocket?.readyState===1 && document.querySelector('[data-replan=approve]')?.offsetWidth"
    )

    def document_id():
        return browser("Page.getFrameTree")["frameTree"]["frame"]["loaderId"]

    old = document_id()
    browser("Page.reload")
    wait_for(lambda: document_id() != old)
    until("document.querySelector('[data-replan=approve]')?.offsetWidth")
    assert js(
        "document.querySelectorAll('#adaptive > .change .compare').length===2 && $('adaptive').innerText.includes('Preserved')"
    )
    assert js("!$('adaptive').querySelector('img') && $('adaptive').textContent.includes('<img')")
    inspect("proposal")
    if width == 375:
        click("[data-replan=reject]")
        until("state.activeRun?.status==='REPLAN_REJECTED'")
        click("[data-replan=generate]")
    click("[data-replan=approve]")
    until(
        "state.activeRun?.status==='SUCCEEDED' && !!document.querySelector('.knowledge') && !$('adaptive').hidden"
    )
    assert js(
        "!document.querySelector('[data-replan]') && $('adaptive').textContent.includes('activated')"
    )
    assert js("document.querySelector('#dagGrid').textContent.includes('Reports supplied')")
    inspect("complete")
    js("""$('scenario').value='knowledge';$('scenario').dispatchEvent(new Event('change',{bubbles:true}));
          $('goalInput').value='Inspect two different dependencies';$('chkApproval').checked=false;window.lastRun=state.activeRunId""")
    click('[data-action="launchRun"]')
    until(
        "state.activeRunId!==lastRun && state.activeRun?.status==='SUCCEEDED' && document.querySelectorAll('.knowledge').length===3"
    )
    assert js("$('dagGrid').textContent.includes('Reports supplied · t1, t2')")
    assert js("!document.querySelector('[data-replan]')")
    js("""const report = document.querySelector('.knowledge');
        report.open=true;report.scrollIntoView({block:'center',behavior:'instant'})""")
    assert js(
        "document.querySelector('.knowledge').innerText.includes('Preserve the existing return type.')"
    )
    if dest := os.getenv("STUDIO_ADAPTIVE_SCREENSHOTS"):
        raw = browser("Page.captureScreenshot", format="png")["data"]
        (Path(dest) / f"handoff-{width}.png").write_bytes(base64.b64decode(raw))
    assert js("window.errors") == []
