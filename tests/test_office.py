"""Use RC1's disposable server and CDP driver. No live workers or provider probes."""

import base64
import json
import os
import time
from pathlib import Path

import httpx
import pytest
import yaml
from test_roles import wait_for

pytest_plugins = ["test_adaptive_ui"]


def coding(m, review=False):
    path = m.get_config_path()
    data = yaml.safe_load(path.read_text())
    data["profiles"]["default"]["name"] = "Coding"
    data["roles"]["security_review"]["reviewer"] = review
    data["roles"]["boilerplate"].update(sandbox="read-only", name="Explorer")
    path.write_text(yaml.safe_dump(data, sort_keys=False))


class Office:
    def __init__(self, browser, url, width=1440, height=960):
        self.browser = browser
        self.width = width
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
            window.errors = [];
            window.addEventListener("error", e => errors.push(e.message));
            window.addEventListener("unhandledrejection", e => errors.push(String(e.reason)));
            const error = console.error;
            console.error = (...args) => { errors.push(JSON.stringify(args)); error(...args); };
            window.sockets = 0;
            window.WebSocket = class extends WebSocket {
              constructor(...args) { super(...args); window.socket = this; sockets++; }
            };
            window.posts = [];
            const send = fetch;
            window.fetch = (url,opts) => {
              if (opts?.method && opts.method !== 'GET') posts.push(url);
              return send(url,opts);
            };
            window.blits = 0;
            window.packets = 0;
            const draw = CanvasRenderingContext2D.prototype.drawImage;
            CanvasRenderingContext2D.prototype.drawImage = function(source,...args) {
              if (this.canvas.id === 'officeCanvas') blits++;
              if (args.length === 8 && args[0] === 64 && args[2] === 16 && args[3] === 16 && this.canvas.width === 384 && !this.canvas.id) packets++;
              return draw.call(this,source,...args);
            };
            window.seen = new Set();
            new MutationObserver(() => {
              for (const b of document.querySelectorAll('#officeRoster button')) seen.add(b.dataset.state);
            }).observe(document, {subtree:true,childList:true});
        """,
        )
        browser("Page.navigate", url=url)
        self.until(
            "window.socket?.readyState===1 && document.querySelector('#rolesContainer button')"
        )

    def js(self, code):
        result = self.browser(
            "Runtime.evaluate", expression=code, awaitPromise=True, returnByValue=True
        )
        assert "exceptionDetails" not in result, result
        return result["result"].get("value")

    def until(self, code):
        def check():
            result = self.js(f"Boolean({code})")
            if not result:
                assert not self.js("window.errors?.length"), self.js("errors")
                assert not self.js(
                    "document.getElementById('officeError')?.textContent"
                ), self.js("$('officeError').textContent")
            return result

        wait_for(check)

    def click(self, selector):
        self.until(f"document.querySelector({selector!r})?.offsetWidth")
        self.js(f"document.querySelector({selector!r}).click()")

    def open(self):
        self.click("#officeTab")
        self.until("document.querySelector('#officeRoster button') && blits > 0")

    def launch(self, scenario="standard", approval=True, pause=False):
        self.js(f"""$('goalInput').value='Preserve the parser interface for existing clients';
            $('scenario').value='{scenario}';
            $('chkApproval').checked={json.dumps(approval)};
            $('chkSimPause').checked={json.dumps(pause)};
            window.beforeRun=state.activeRunId;""")
        self.click('[data-action="launchRun"]')
        self.until("state.activeRunId && state.activeRunId!==beforeRun")
        self.open()

    def status(self, status):
        self.until(f"$('officeStatus').dataset.status==='{status}'")

    def check(self, label):
        assert self.js("errors") == []
        assert self.js("document.documentElement.scrollWidth<=innerWidth")
        assert self.js(
            "!performance.getEntriesByType('resource').some(r=>new URL(r.name).origin!==location.origin)"
        )
        if dest := os.getenv("STUDIO_OFFICE_SCREENSHOTS"):
            self.js("window.scrollTo(0,0)")
            data = self.browser("Page.captureScreenshot", format="png")["data"]
            (Path(dest) / f"{label}-{self.width}.png").write_bytes(
                base64.b64decode(data)
            )


def test_office_standard(studio, browser):
    m, url = studio
    coding(m, review=True)
    o = Office(browser, url)
    o.open()
    o.check("idle")
    # Select the second idle role on the lounge rug using actual canvas coordinates.
    o.js("""(() => {
      const r=$('officeCanvas').getBoundingClientRect();
      $('officeCanvas').dispatchEvent(new MouseEvent('click',{clientX:r.x+r.width*5.5/24,clientY:r.y+r.height*11/15}));
    })()""")
    assert o.js("$('agentRole').textContent==='Explorer'")
    assert o.js("posts") == []
    assert (
        o.js("document.querySelectorAll('#officeRoster [data-state=IDLE]').length") == 4
    )
    o.click("#dashboardTab")
    o.launch()
    o.status("PLANNING")
    o.status("AWAITING_APPROVAL")
    o.check("approval")
    o.click("#officeMonitor")
    o.click('[data-action="approveRun"]')
    o.open()
    o.status("RUNNING")
    o.until("document.querySelector('#officeRoster [data-state=RUNNING]')")
    o.click("#officeRoster [data-state=RUNNING]")
    o.check("running")
    o.status("SUCCEEDED")
    o.check("complete")
    assert o.js("sockets") == 1
    assert o.js(
        "seen.has('PLANNING') && seen.has('APPROVAL') && seen.has('REVIEWING') && seen.has('SUCCEEDED')"
    )
    assert m.db.get_run(o.js("state.activeRunId"))["simulate"]


def test_office_handoff(studio, browser):
    m, url = studio
    coding(m)
    o = Office(browser, url)
    o.launch("knowledge")
    o.status("AWAITING_APPROVAL")
    o.click("#officeRoster [data-role=core_logic]")
    o.js("""api('/api/runs/'+state.activeRunId+'/approve',
      {method:'POST',body:'{}'}).then(()=>true)""")
    o.status("SUCCEEDED")
    o.until("document.querySelectorAll('.receipt').length===2")
    o.click(".receipt summary")
    o.until("packets>0")
    o.until("$('agentData').innerText.includes('Preserve the existing return type.')")
    assert o.js("$('agentData').innerText.includes('t2 → t3')")
    # Catch both delivered folders in flight for the optional documentation capture.
    if os.getenv("STUDIO_OFFICE_SCREENSHOTS"):
        time.sleep(0.58)
    o.check("handoff")
    o.click("#officeTask")
    assert o.js("document.querySelector('.step-card.selected').dataset.taskId==='t3'")
    assert o.js("state.activeRun.steps[2].supplied.length===2")
    o.open()
    o.js("window.prior=packets")
    time.sleep(0.25)
    assert o.js("packets===prior")


def test_office_revision_recovery(studio, browser):
    m, url = studio
    coding(m)
    o = Office(browser, url)
    o.launch("replan", False)
    o.status("AWAITING_REPLAN")
    o.click("[data-state=REPLAN_REQUESTED]")
    o.until("$('officeNotice').textContent.includes('previous return type')")
    assert o.js("$('officeNotice').textContent.includes('Preserved t1')")
    o.check("discovery")
    # Simulate a genuine missed transition during disconnection.
    o.js("socket.close()")
    o.until("!$('officeStale').hidden")
    o.js("window.prior=packets")
    rid = o.js("state.activeRunId")
    with httpx.Client(base_url=url, trust_env=False) as client:
        path = "/api/runs/" + rid + "/adaptive"

        def details():
            return client.get(path).json()

        assert (
            client.post(
                path,
                json={
                    "action": "generate",
                    "version": 1,
                    "binding": details()["authorization"],
                },
            ).status_code
            == 200
        )
        o.status("AWAITING_REPLAN_APPROVAL")
        o.until(
            "$('officeStale').hidden && $('officeNotice').textContent.includes('Proposal v2')"
        )
        assert o.js("!!document.querySelector('[data-state=REVISED]')")
        assert o.js("packets===prior && sockets===2")
        assert (
            client.post(
                path, json={"action": "approve", "version": 2, "binding": "0" * 64}
            ).status_code
            == 409
        )
        assert client.post("/api/runs/" + rid + "/approve", json={}).status_code == 400
        o.check("proposal")
        o.click("#officeMonitor")
        o.click("[data-replan=reject]")
        o.open()
        o.status("REPLAN_REJECTED")
        assert o.js("$('officeNotice').textContent.includes('rejected')")
        # Authorization comes from the persisted snapshot after rejection. The
        # compact run_state can arrive before the monitor finishes its GET.
        authorization = details()["authorization"]
        assert (
            client.post(
                path,
                json={
                    "action": "generate",
                    "version": 2,
                    "binding": authorization,
                },
            ).status_code
            == 200
        )
        o.status("AWAITING_REPLAN_APPROVAL")
        o.until("$('officeNotice').textContent.includes('Proposal v3')")
        assert o.js("seen.has('REPLANNING')")
        o.click("#officeMonitor")
        o.click("[data-replan=approve]")
        o.open()
        o.until(
            "['SUCCEEDED','PAUSED_QUOTA','FAILED'].includes(state.activeRun.status)"
        )
        assert o.js("state.activeRun.status==='SUCCEEDED'"), o.js(
            "[state.activeRun.error,state.activeRun.steps.map(s=>[s.status,s.pause_reason]) ]"
        )
        o.status("SUCCEEDED")
        assert o.js("state.activeRun.adaptive.active===3")
        assert o.js("document.querySelectorAll('#officeRoster button').length===4")
        o.click("#officeRoster [data-role=core_logic]")
        o.until("document.querySelector('.receipt')?.textContent.includes('t1 → t21')")
        o.until("document.querySelector('.receipt').textContent.includes('v1')")
        o.check("revision")


@pytest.mark.parametrize("width,height", [(375, 812), (820, 1100)])
def test_office_quota_and_customization(studio, browser, width, height):
    m, url = studio
    from backend.quota import ProviderQuotaReport, QuotaBucket

    m.quota_monitor.get_all.return_value = {
        "openai": ProviderQuotaReport(
            "openai",
            True,
            time.time(),
            [
                QuotaBucket("openai", "Codex", "primary", "5h", 0.63),
                QuotaBucket(
                    "openai",
                    "Codex",
                    "secondary",
                    "weekly",
                    0.42,
                    reset_time="2027-01-01T02:00:00Z",
                ),
            ],
        ).to_dict()
    }
    browser(
        "Emulation.setEmulatedMedia",
        features=[{"name": "prefers-reduced-motion", "value": "reduce"}],
    )
    o = Office(browser, url, width, height)
    o.launch(approval=False, pause=True)
    o.status("PAUSED_QUOTA")
    o.click("[data-state=PAUSED_QUOTA]")
    assert o.js(
        "$('agentData').textContent.includes('63% left') && $('agentData').textContent.includes('42% left')"
    )
    o.check("quota")
    o.js(
        "window.saved=JSON.stringify(state.activeRun);window.requestCount=posts.length"
    )
    o.click("#customize")
    o.js("""for (const [k,v] of Object.entries({name:'Kai <img>',preset:'quinn',hair:'Honey',shirt:'Ocean',accessory:'both',station:'qa'}))
        $('costume').elements[k].value=v;""")
    o.click("#costume .primary")
    assert o.js(
        "JSON.stringify(state.activeRun)===saved && requestCount===posts.length"
    )
    assert o.js(
        "$('agentName').textContent==='Kai <img>' && !$('office').querySelector('img')"
    )
    rid = o.js("state.activeRunId")
    old = browser("Page.getFrameTree")["frameTree"]["frame"]["loaderId"]
    browser("Page.reload")
    wait_for(
        lambda: browser("Page.getFrameTree")["frameTree"]["frame"]["loaderId"] != old
    )
    o.until("document.querySelector('[data-state=PAUSED_QUOTA]')")
    assert o.js(
        f"state.activeRunId==='{rid}' && $('agentName').textContent==='Kai <img>'"
    )
    o.js("window.n=blits")
    time.sleep(0.3)
    assert o.js(
        "blits-n<=1 && $('officeMotion').getAttribute('aria-pressed')==='false'"
    )
    o.js("api('/api/runs/'+state.activeRunId+'/resume',{method:'POST'}).then(()=>true)")
    o.status("SUCCEEDED")
    assert o.js("!document.querySelector('[data-state=PAUSED_QUOTA]')")
    o.check("resumed")


def test_office_live_contract(studio, browser, tmp_path, monkeypatch):
    """The live transport boundary is replaced; use actual approval, Git and host runner."""
    import asyncio
    import subprocess
    import sys
    from unittest.mock import AsyncMock

    from test_safety import report, task

    from backend import runners
    from backend.adapters.base import WorkerOutcome

    m, url = studio
    coding(m)
    repo = tmp_path / "project"
    repo.mkdir()
    for args in (
        ["init", "-b", "main"],
        ["config", "user.name", "Fixture"],
        ["config", "user.email", "example@example.invalid"],
        ["commit", "--allow-empty", "-m", "base"],
    ):
        subprocess.run(["git", *args], cwd=repo, capture_output=True, check=True)
    cmd = [
        sys.executable,
        "-c",
        "from pathlib import Path; import time; time.sleep(.3); assert Path('ok').read_text()=='done'",
    ]
    o = Office(browser, url)

    writer_capacity = 0.0

    def quota_report(provider, force):
        assert force
        rep = report(writer_capacity if provider == "openai" else 0.9)
        rep.provider = provider
        return rep

    m.engine.quota.get_quota = AsyncMock(side_effect=quota_report)

    async def worker(run, step, prompt, sid):
        if step["task_id"] == "plan":
            return WorkerOutcome(
                "SUCCESS",
                exit_code=0,
                structured_output={
                    "summary": "Plan",
                    "tasks": [
                        task(title="Read inputs"),
                        task(
                            id="t2",
                            role="core_logic",
                            title="Implement",
                            verify_cmd="studio-test",
                            depends_on=["t1"],
                        ),
                    ],
                },
            )
        if step["task_id"] == "t1":
            await m.engine.emit(
                run["id"],
                "step_update",
                {"state": "RUNNING", "tool_name": "view_file"},
                step["id"],
            )
            await asyncio.sleep(0.32)
            return WorkerOutcome(
                "SUCCESS",
                exit_code=0,
                structured_output={
                    "schema_version": 1,
                    "summary": "<img src=x onerror=alert(1)>",
                    "findings": ["Evidence only"],
                },
            )
        assert "Evidence only" in prompt
        await m.engine.emit(
            run["id"],
            "item_event",
            {"event_type": "item.started", "item_type": "file_change"},
            step["id"],
        )
        await asyncio.sleep(0.35)
        (Path(run["worktree_path"]) / "ok").write_text("done")
        return WorkerOutcome("SUCCESS", exit_code=0, response_text="Implemented")

    with (
        monkeypatch.context() as patch,
        httpx.Client(base_url=url, trust_env=False) as c,
    ):
        patch.setattr(m.engine, "_run_live_worker", worker)
        patch.setattr(
            runners, "project_runner", lambda path: cmd if path == str(repo) else None
        )
        rid = c.post(
            "/api/runs",
            json={
                "repo_path": str(repo),
                "goal": "Check worker evidence",
                "simulate": False,
            },
        ).json()["run"]["id"]
        o.open()
        o.until(f"$('officeRun').querySelector('option[value={rid}]')")
        o.js(f"$('officeRun').value='{rid}';$('officeRun').onchange()")
        o.status("AWAITING_APPROVAL")
        assert o.js("$('officeStatus').innerText.includes('LIVE')")
        path = "/api/runs/" + rid + "/approve"
        assert c.post(path, json={}).status_code == 400
        assert c.post(path, json={"approved_commands": ["pytest"]}).status_code == 400
        assert (
            c.post(path, json={"approved_commands": [runners.label(cmd)]}).status_code
            == 200
        )
        o.status("PAUSED_QUOTA")
        o.click("#officeRoster [data-role=core_logic]")
        wait_for(lambda: rid not in m.engine._run_tasks)
        checkpoint = m.db.get_run(rid)["wip_commit_sha"]
        assert checkpoint and checkpoint in o.js("$('agentData').textContent")
        resume = "/api/runs/" + rid + "/resume"
        assert c.post(resume).json()["run"]["status"] == "PAUSED_QUOTA"
        assert o.js(
            "document.querySelector('[data-role=core_logic]').dataset.state==='PAUSED_QUOTA'"
        )
        writer_capacity = 0.85
        c.post(resume).raise_for_status()
        o.status("SUCCEEDED")
        o.click("#officeRoster [data-role=core_logic]")
        o.click(".receipt summary")
        o.until(
            "$('agentData').innerText.includes('<img') && !$('agentData').querySelector('img')"
        )
        assert o.js("['READING','CODING','VERIFYING'].every(k=>seen.has(k))"), o.js(
            "[...seen]"
        )
        assert o.js("$('agentData').textContent.includes('passed') && posts.length===0")
        assert not (repo / "ok").exists()
        assert m.db.get_run(rid)["wip_commit_sha"]
        assert "instructions" not in json.dumps(m.db.get_run(rid)["team"])
        o.check("fixture")


def test_office_lifecycle(studio, browser):
    m, url = studio
    path = m.get_config_path()
    data = yaml.safe_load(path.read_text())
    data["profiles"]["solo"] = {
        "name": "Small",
        "planner": "planner",
        "workers": ["core_logic"],
    }
    for i in range(12):
        role = "extra" + str(i)
        data["roles"][role] = dict(data["roles"]["boilerplate"])
        data["profiles"]["default"]["workers"].append(role)
    path.write_text(yaml.safe_dump(data, sort_keys=False))
    o = Office(browser, url)
    o.open()
    o.until("document.querySelectorAll('#officeRoster button').length===10")
    o.js(
        "$('officeFloor').value='1';$('officeFloor').dispatchEvent(new Event('change'))"
    )
    assert o.js("document.querySelectorAll('#officeRoster button').length===6")
    o.click("#dashboardTab")
    with httpx.Client(base_url=url, trust_env=False) as c:

        def launch(profile):
            return c.post(
                "/api/runs",
                json={
                    "profile": profile,
                    "goal": "Inspect " + profile,
                    "simulate": True,
                },
            ).json()["run"]["id"]

        left = launch("solo")
        right = launch("default")

        def choose(rid):
            o.until(f"$('officeRun').querySelector('option[value={rid}]')")
            o.js(f"$('officeRun').value='{rid}';$('officeRun').onchange()")
            o.until(f"state.activeRunId==='{rid}'")

        o.open()
        choose(left)
        o.status("AWAITING_APPROVAL")
        assert o.js("document.querySelectorAll('#officeRoster button').length===2")
        assert o.js("!$('office').querySelector('[data-action],[data-replan]')")
        o.js("""window.snapshot=$('officeRoster').innerText;
          const msg = run=>socket.dispatchEvent(new MessageEvent('message',{data:JSON.stringify({type:'run_state',run})}));
          msg({...state.activeRun,updated_at:'2000',steps:[],status:'FAILED'});
          const ev = state.events.at(-1);
          window.count=state.events.length;
          socket.dispatchEvent(new MessageEvent('message',{data:JSON.stringify({type:'event',event:ev})}));""")
        assert o.js(
            "state.events.length===count && state.activeRun.status==='AWAITING_APPROVAL'"
        )
        c.post("/api/runs/" + right + "/cancel").raise_for_status()
        o.until(f"state.runs.find(r=>r.id==='{right}').status==='FAILED'")
        assert o.js("snapshot===$('officeRoster').innerText")
        choose(right)
        o.status("CANCELLED")
        o.click("#officeCrt")
        o.js(
            "$('officeWeather').value='rain';$('officeWeather').dispatchEvent(new Event('change'))"
        )
        o.check("rain")
        choose(left)
        o.js(
            "$('officeWeather').value='night';$('officeWeather').dispatchEvent(new Event('change'))"
        )
        o.check("night")

        def heap():
            browser("HeapProfiler.collectGarbage")
            return browser("Runtime.getHeapUsage")["usedSize"]

        samples = [heap()]
        for _ in range(3):
            for _ in range(10):
                o.click("#dashboardTab")
                o.open()
                choose(right)
                choose(left)
            samples.append(heap())
        assert o.js("sockets===1 && posts.length===0 && !errors.length")
        o.js("window.start=performance.now();window.at=blits")
        time.sleep(2)
        frames, elapsed = o.js("[blits-at,performance.now()-start]")
        assert 0 < frames <= elapsed / 1000 * 22
        o.click("#dashboardTab")
        o.js("window.at=blits")
        time.sleep(0.3)
        assert o.js("blits===at")
        print(
            f"Office lifecycle: {frames} blits / {elapsed:.1f} ms. JS heap {samples} bytes"
        )
        o.open()
        choose(right)
        c.delete("/api/runs/" + right).raise_for_status()
        o.status("NONE")
        assert o.js(f"![...$('officeRun').options].some(o=>o.value==='{right}')")
        assert o.js("!errors.length")


def test_refresh_during_execution(studio, browser):
    m, url = studio
    o = Office(browser, url)
    o.launch(approval=False)
    o.status("RUNNING")
    rid = o.js("state.activeRunId")
    # Reload an active selection while another, newer run exists.
    with httpx.Client(base_url=url, trust_env=False) as client:
        other = client.post(
            "/api/runs", json={"simulate": True, "goal": "Other project"}
        ).json()["run"]["id"]
        o.until(f"state.runs.some(r=>r.id==='{other}')")
        old = browser("Page.getFrameTree")["frameTree"]["frame"]["loaderId"]
        browser("Page.reload")
        wait_for(
            lambda: (
                browser("Page.getFrameTree")["frameTree"]["frame"]["loaderId"] != old
            )
        )
        o.until("document.querySelector('#officeRoster [data-state=RUNNING]')")
        assert o.js(f"state.activeRunId==='{rid}' && $('officeRun').value==='{rid}'")
        assert o.js("!$('office').hidden && sockets===1 && posts.length===0")
        o.status("SUCCEEDED")
        assert o.js("!errors.length")
        assert m.db.get_run(other)["status"] == "AWAITING_APPROVAL"


def test_restart_during_work(studio_service, browser):
    """Keep the page open while Uvicorn stops and a fresh engine reopens SQLite."""
    import asyncio
    from unittest.mock import AsyncMock

    from backend.adapters.base import WorkerOutcome

    async def wait_for_shutdown(*args):
        await asyncio.Future()

    with studio_service() as (first, url):
        first.engine._run_simulated_worker = wait_for_shutdown
        o = Office(browser, url)
        o.launch(approval=False)
        o.until("document.querySelector('#officeRoster [data-state=RUNNING]')")
        rid = o.js("state.activeRunId")
        o.js("window.sent=posts.length")
    o.until("!$('officeStale').hidden")
    assert o.js("$('officeStatus').dataset.status==='RUNNING'")
    with studio_service(httpx.URL(url).port) as (second, address):
        assert address == url
        second.engine._run_simulated_worker = AsyncMock(
            return_value=WorkerOutcome("HARD_ERROR", error_message="Fixture failure")
        )
        o.status("RECOVERED")
        o.until(
            "$('officeStale').hidden && $('officeNotice').innerText.includes('Recovered')"
        )
        assert o.js(f"state.activeRunId==='{rid}' && posts.length===sent")
        second.engine._run_simulated_worker.assert_not_awaited()
        with httpx.Client(base_url=url, trust_env=False) as client:
            client.post(f"/api/runs/{rid}/resume").raise_for_status()
        o.status("FAILED")
        o.until("document.querySelector('#officeRoster [data-state=FAILED]')")
        assert o.js(
            "$('officeNotice').innerText.includes('Run failed') && !errors.length"
        )
        second.engine._run_simulated_worker.assert_awaited()


def test_office_projection(tmp_path):
    import shutil
    import subprocess

    if not shutil.which("node"):
        pytest.skip("Node is required to exercise the standalone ES modules")
    root = Path(__file__).resolve().parents[1]
    (tmp_path / "package.json").write_text('{"type":"module"}')
    for name in ("adapter", "layout", "palette"):
        shutil.copy(root / "ui" / "assets" / "office" / (name + ".js"), tmp_path)
    shutil.copy(root / "tests" / "office.mjs", tmp_path)
    subprocess.run(["node", "office.mjs"], cwd=tmp_path, check=True, timeout=15)
