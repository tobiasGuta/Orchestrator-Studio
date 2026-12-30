"""Dashboard and Office must see other Studio processes even with a healthy socket."""

import shutil
import subprocess
from pathlib import Path

import pytest

from backend.db import StateDB


def test_external_progress_visible_in_history(tmp_path):
    path = tmp_path / "shared.sqlite3"
    server, writer = StateDB(path), StateDB(path)
    try:
        writer.create_run("external", ".", "test", True, False)
        writer.update_run("external", status="RUNNING")
        before = server.list_runs()[0]
        event = writer.record_event("external", "item_event", {"message": "progress"})
        after = server.list_runs()[0]
        assert before["last_event_id"] is None
        assert after["last_event_id"] == event["id"]
        assert before["updated_at"] == after["updated_at"]
        writer.update_run("external", status="SUCCEEDED")
        assert server.list_runs()[0]["status"] == "SUCCEEDED"
    finally:
        writer.close()
        server.close()


def test_dashboard_reconciles_saved_runs_without_losing_newer_updates():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js required for dashboard regression test")
    ui = Path(__file__).parents[1] / "ui"
    source = (ui / "index.html").read_text()
    refresh = source[source.index("let refreshingRuns"):source.index("function statusPillClass")]
    select = source[source.index("async function selectRun"):source.index("async function launchRun")]
    navigation = (ui / "assets/office/navigation.js").read_text()
    connection = navigation[navigation.index("function officeOffline"):navigation.index("function openMonitor")]
    harness = r"""
    const assert = require('node:assert/strict');
    const document = {hidden: false};
    const a = {id:'a', status:'RUNNING'}, b = {id:'b', status:'RUNNING'};
    const done = {...a, status:'SUCCEEDED'};
    const state = {runs:[a,b], activeRunId:'a', activeRun:a, events:[],
      approvalOverrides:{task:'high'}, assignments:{task:'reviewer'}, autoReplan:true};
    let focusStep='task', officeDisconnected=false, officeNeedsRefresh=false;
    let office, monitor, history, stream, notified=0, reads=0;
    function showRunSetup() {}
    function syncOffice() { office=state.activeRun?.status; }
    function renderActiveRun() { monitor=state.activeRun.status; syncOffice(); }
    function renderRunList() { history=state.runs[0]?.status; }
    function renderStream() { stream=state.events.at(-1)?.id; }
    function notifyRun() { notified++; }
    function removeHistory(id) { assert.equal(id,state.activeRunId); state.activeRunId=null; }
    let list = [done,b], detail=async id=>({run:done,events:[{id:1,run_id:id}]});
    async function api(url) {
      if(url==='/api/runs') return {runs:list};
      reads++;
      return detail(url.split('/').pop());
    }
    const tick = () => new Promise(resolve=>setImmediate(resolve));
    (async()=>{
      await loadRuns(false);
      assert.deepEqual([office,monitor,history,stream,notified],['SUCCEEDED','SUCCEEDED','SUCCEEDED',1,1]);
      assert.deepEqual([focusStep,state.autoReplan,state.approvalOverrides.task,state.assignments.task],
        ['task',true,'high','reviewer']);
      await loadRuns(false);
      assert.equal(reads,1);
      document.hidden=true;
      refreshVisibleRuns(true);
      await tick();
      assert.equal(reads,1);
      document.hidden=false;

      // A reconnect while on the dashboard must recover even with unchanged summaries.
      detail=async()=>({run:done,events:[{id:2,run_id:'a'}]});
      officeOffline(); officeConnected(); await tick();
      assert.equal(stream,2);
      assert.equal(officeNeedsRefresh,false);

      // An event-only change must be retried if the detail request fails.
      list=[{...done,last_event_id:3},b];
      detail=async()=>{ throw Error('temporary'); };
      await assert.rejects(loadRuns(false), /temporary/);
      detail=async()=>({run:done,events:[{id:3,run_id:'a'}]});
      await loadRuns(false);
      assert.equal(stream,3);

      // An older in-flight response cannot undo socket updates or change selection.
      let finish;
      detail=()=>new Promise(resolve=>{finish=resolve});
      let pending=loadRuns(); await tick();
      state.activeRun={...done,display_name:'newer'};
      state.events.push({id:4,run_id:'a'});
      finish({run:done,events:[{id:3,run_id:'a'}]});
      await pending;
      assert.equal(state.activeRun.display_name,'newer');
      assert.deepEqual(state.events.map(e=>e.id),[3,4]);
      pending=loadRuns(); await tick();
      detail=async()=>({run:b,events:[]});
      await selectRun('b');
      finish({run:done,events:[]});
      await pending;
      assert.equal(state.activeRun.id,'b');
      assert.equal(office,'RUNNING');

      // Falling out of the 30-run window is not a deletion.
      list=[done]; await loadRuns(false);
      assert.equal(state.activeRunId,'b');
      detail=async()=>{throw Object.assign(Error('deleted'),{status:404})};
      await loadRuns();
      assert.equal(state.activeRunId,null);
    })().catch(error=>{console.error(error);process.exitCode=1});
    """
    subprocess.run([node, "-"], input=refresh + select + connection + harness, text=True, check=True, timeout=10)


def test_selected_run_setup_uses_recorded_roles_and_preserves_new_run_draft():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js required for dashboard regression test")
    ui = Path(__file__).parents[1] / "ui"
    source = (ui / "index.html").read_text()
    setup = (ui / "assets/run-setup.js").read_text()
    team = source[source.index("function renderTeam"):source.index('$("editTeam").onclick')]
    harness = r"""
    const assert = require('node:assert/strict');
    const fields = new Map();
    function $(id) {
      if (!fields.has(id)) fields.set(id, {
        querySelectorAll:()=>[], removeAttribute(){}, classList:{toggle(){}},
        replaceChildren(option){this.value=option.value},
      });
      return fields.get(id);
    }
    const document={getElementById:$,querySelectorAll:()=>[],querySelector:key=>key==='dialog[open]'?null:$(key)};
    class Option {constructor(name,value){this.value=value}}
    const logo=()=>'', esc=String, roleLabel=(id,r)=>r.name || id, inOffice=()=>false, launching=false;
    const remembered=()=> 'saved';
    let selectedProfile='saved';
    const planner={role:'planner',planner:true,provider:'antigravity',model:'a',effort:'high',sandbox:'read-only'};
    const worker={role:'writer',provider:'openai',model:'b',effort:'medium',sandbox:'workspace-write'};
    const audit={...planner,role:'audit',planner:false};
    const savedConfig={default_profile:'saved', profiles:{saved:{name:'Saved',planner:'planner',workers:['writer']}},
      roles:{planner:{...planner,enabled:true},writer:{...worker,enabled:true}}};
    const run={id:'external',profile:'scratch',profile_name:'Unregistered',repo_path:'/copy',simulate:false,
      team:[planner,worker,audit],steps:[{...worker,task_id:'t1',effort:'high'},{...worker,task_id:'t2'}],
      created_at:'1',status:'SUCCEEDED'};
    const state={activeRun:run,activeRunId:run.id,config:structuredClone(savedConfig)};
    const original=structuredClone(run);
    function renderRoles(){renderTeam(false)}
    """
    checks = r"""
    $('repoPath').value='/draft';
    $('chkSimulate').checked=true;
    draftTouched=true;
    showRunSetup();
    assert.equal($('profileSelect').value,'scratch');
    assert.equal($('repoPath').value,'/copy');
    assert.equal($('chkSimulate').checked,false);
    assert.equal($('rememberProfile').disabled,true);
    assert.equal($('launchFields').hidden,true);
    assert.equal(($('teamTree').innerHTML.match(/data-member=/g)||[]).length,3);
    assert.match($('teamSummary').textContent,/1 planner · 2 workers/);
    assert.match($('rolesContainer').innerHTML,/t1 · b · high/);
    assert.match($('rolesContainer').innerHTML,/t2 · b · medium/);
    assert.deepEqual(run,original);
    assert.deepEqual(savedConfig,state.config);
    assert.ok(shouldFollowRun({id:'latest',created_at:'2'}));
    run.status='AWAITING_APPROVAL';
    assert.ok(!shouldFollowRun({id:'latest',created_at:'2'}));
    state.activeRun={...run,profile:'saved',profile_name:'Saved',team:[planner,worker],simulate:true};
    showRunSetup();
    assert.equal($('rememberProfile').checked,true);
    assert.equal($('rememberProfile').disabled,false);
    assert.equal($('chkSimulate').checked,true);
    assert.doesNotMatch($('rolesContainer').innerHTML,/audit/);
    state.activeRun.steps[0].effort='xhigh';
    showRunSetup();
    assert.match($('rolesContainer').innerHTML,/t1 · b · xhigh/);
    showNewRun();
    assert.equal($('repoPath').value,'/draft');
    assert.equal($('chkSimulate').checked,true);
    assert.equal($('launchFields').hidden,false);
    assert.equal(recordedSetup({team:[audit]},savedConfig).profile.planner,undefined);
    assert.equal(recordedSetup({steps:[{...worker,task_id:'t1'}]},savedConfig).roles.writer.model,'b');
    """
    subprocess.run([node, "-"], input=harness + setup + team + checks, text=True, check=True, timeout=10)
