import {roleProvider, human} from './adapter.js';
import {safe} from './inspector.js';

const text = value => esc(safe(value));
const titles = {tasks:'Whiteboard', activity:'Activity log', links:'Meeting table', checks:'QA desk', capacity:'Server room', runs:'Project floors'};
const phrases = {
  PLANNING:'MAKING A PLAN', APPROVAL:'PLAN READY', WAITING:'WAITING ON TASKS', READING:'READING FILES',
  CODING:'EDITING FILES', REVIEWING:'REVIEWING', RUNNING_TOOL:'USING A TOOL', RUNNING:'WORKING',
  VERIFYING:'CHECKING', GATE:'CHECKPOINT', VERIFY_APPROVAL:'REVIEW THE DIFF', PAUSED_QUOTA:'QUOTA PAUSE',
  FROZEN:'WAITING ON QUOTA', OVERLOAD_BACKOFF:'RETRYING SOON', CRASH_RECOVERY:'RECOVERING',
  FAILED:'TASK FAILED', DENIED:'TOOL BLOCKED', SETUP_ERROR:'CHECK SETUP', SUCCEEDED:'TASK DONE',
  IDLE:'ON BREAK', CANCELLED:'CANCELLED', PREFLIGHT:'CHECKING QUOTA', QUEUED:'IN QUEUE', HELD:'STOPPED'
};

export function speech(agent, view) {
  if (agent.state === 'RUNNING' && view.dispatches.get(agent.step.id)>1) return 'TRYING AGAIN';
  return phrases[agent.state];
}

export function signal(report) {
  const values = report?.ok ? (report.buckets || []).filter(b=>!b.disabled).map(b=>b.remaining_pct) : [];
  if (!values.length || !values.every(Number.isFinite)) return 'unknown';
  const min = Math.min(...values);
  return min === 0 ? 'empty' : min<15 ? 'low' : 'ok';
}

function assignmentMenu(run, t) {
  if (run.replay || run.status!=='AWAITING_APPROVAL' || t.status!=='AWAITING_APPROVAL') return '';
  const choices = (run.team || []).filter(m=>!m.planner && m.sandbox === t.sandbox);
  if (choices.length < 2) return '';
  const current = state.assignments[t.task_id] || t.role;
  return '<select data-assign="'+esc(t.task_id)+'" aria-label="Assign '+esc(t.task_id)+'">'+choices.map(m=>
    '<option value="'+esc(m.role)+'" '+(current===m.role?'selected':'')+'>'+text(m.role_name)+' · '+
    text(m.model)+' · '+text(m.effort)+'</option>').join('')+'</select>';
}

function capacity(reports) {
  return ['antigravity','openai'].map(key=>{
    const report = reports[key];
    const lines = report?.ok && report.buckets?.length ? report.buckets.map(b=>{
      const valid = !b.disabled && Number.isFinite(b.remaining_pct);
      return '<div class="officeMeter"><span>'+text(b.pool_name)+' · '+text(b.window_type)+'</span>'+
        '<b>'+text(b.disabled?'Off':valid?percent(b):'Unknown')+'</b>'+
        (valid ? '<meter max="100" value="'+b.remaining_pct+'"></meter>' : '')+
        (b.reset_time && valid ? '<small data-until="'+Date.parse(b.reset_time)+'"></small>' : '')+'</div>';
    }).join('') : '<small>Quota unavailable</small>';
    return '<div class="providerStats"><b>'+roleProvider(key)+'</b>'+lines+'</div>';
  }).join('');
}

export function rooms({run, view, looks, reports, select, switchRun}) {
  const body = $('roomBody');
  const mode = document.querySelector('[data-room][aria-pressed=true]').dataset.room;
  $('roomTitle').textContent = titles[mode];
  const names = new Map(looks.map(a=>[a.id, text(a.name)]));
  const tasks = view.members.flatMap(a=>a.tasks);
  const dependencies = view.members.flatMap(a=>a.dependencies);
  const active = view.members.filter(a=>a.step?.status==='RUNNING').length;
  const task = t => '<button data-inspect="'+esc(t.role)+'"><b>'+text(t.task_id)+'</b><span>'+
    text(t.title)+'</span><small>'+names.get(t.role)+' · '+text(human(t.status))+'</small></button>';
  let markup = '', summary = '';
  if (mode === 'tasks') {
    summary = tasks.length ? tasks.filter(t=>t.status==='SUCCEEDED').length+' / '+tasks.length+' complete · '+active+' active' : 'Idle';
    markup = tasks.map(t=>'<div class="officeTaskRow" draggable="'+!!assignmentMenu(run,t)+'" data-job="'+esc(t.task_id)+'">'+
      task(t)+(t.depends_on?.length ? '<small>After '+text(t.depends_on.join(', '))+'</small>' : '')+
      assignmentMenu(run,t)+'</div>').join('');
    if (run?.status==='AWAITING_APPROVAL' && !run.replay && !markup.includes('data-assign'))
      markup += '<small>To enable reassignment, include two workers with matching sandbox permissions in the profile before launch.</small>';
    if (markup.includes('data-assign')) markup += '<small>Drag a task onto a compatible team member or use its menu. Review the changes in Run monitor before approval.</small>';
    if (!run?.replay && run?.status==='AWAITING_APPROVAL' && run.team?.some(m=>m.planner) && tasks.some(t=>t.hasCheck)) {
      markup += '<label class="officeReplanChoice"><input type="checkbox" id="autoReplan" '+(state.autoReplan?'checked':'')+
        '> Request one new plan if verification retries run out. '+(run.simulate?'Simulated.':'Uses subscription quota.')+'</label>';
    }
    if (!tasks.length) markup = '<small>Start a run on the dashboard or select a project floor to follow its tasks.</small>';
  } else if (mode === 'activity') {
    summary = 'Recent events · UTC';
    const events = view.members.flatMap(a=>a.recent.map(e=>({...e,role:a.id})));
    events.sort((a,b)=>String(b.time).localeCompare(a.time));
    markup = events.map(e=>'<button data-inspect="'+esc(e.role)+'"><b>'+text(e.time?.slice(11,19))+'</b>'+
      text(e.label)+'<small>'+names.get(e.role)+' · '+text(e.task)+'</small></button>').join('') ||
      '<small>Activity will appear when work starts.</small>';
  } else if (mode === 'links') {
    summary = active ? active+' active' : dependencies.length+(dependencies.length===1?' handoff':' handoffs');
    markup = dependencies.map(({source,dest,report,recorded,truncated}) =>
      '<button data-inspect="'+esc(dest.role)+'"><span>'+names.get(source.role)+' · '+text(source.task_id)+
      ' → '+names.get(dest.role)+' · '+text(dest.task_id)+'</span><small>'+
      (recorded ? 'Report in prompt'+(truncated?' · excerpt':'') : report?'Report available':'Dependency')+'</small></button>').join('');
    if (!markup) markup = '<small>When a dependent task starts, its link appears here.</small>';
    if (run?.discussion) {
      markup = '<strong>'+text(run.goal)+'</strong>'+run.steps.map(step=>
        '<div class="answer"><b>'+names.get(step.role)+'</b><p>'+
        (step.status==='SUCCEEDED' ? text(visibleDiffText(step.output_text || '')) : text(human(step.status)))+'</p></div>').join('')+markup;
    }
  } else if (mode === 'checks') {
    const checks = tasks.filter(t=>t.hasCheck);
    summary = run?.simulate ? 'Simulated checks' : 'Host verification';
    markup = checks.map(t=>{
      const outcomes = run.timeline.filter(e=>e.step_id===t.id && e.kind==='verification_result');
      const outcome = outcomes.at(-1);
      const result = outcome?.passed == null ? 'No recorded result' : outcome.passed ? 'Passed' : 'Failed';
      return '<div class="officeTaskRow">'+task(t)+'<small>'+result+' · '+outcomes.length+' recorded</small></div>';
    }).join('') || '<small>No verification commands in this plan.</small>';
  } else if (mode === 'capacity') {
    summary = 'Current shared quotas';
    const paused = tasks.filter(t=>t.status==='PAUSED_QUOTA');
    markup = paused.map(t=>'<div class="officeTaskRow">'+task(t)+
      (t.wake_at && !run.replay ? '<small>Check in <span data-until="'+Date.parse(t.wake_at)+'"></span></small>':'')+
      '</div>').join('')+capacity(reports);
  } else {
    summary = 'Recent runs';
    markup = state.runs.map(r=>'<button data-floor-run="'+esc(r.id)+'" aria-pressed="'+(run?.id===r.id)+'">'+
      '<span>'+text(r.display_name || r.profile_name || r.id)+' · '+text(r.id)+'</span><small>'+
      (r.simulate?'Dry run':'Live')+' · '+text(human(r.status))+'</small></button>').join('') || '<small>No runs yet.</small>';
  }
  $('roomCount').textContent = summary;
  if (body.lastMarkup!==markup) {
    body.innerHTML = markup;
    body.lastMarkup = markup;
  }
  body.onclick = e=>{
    const target = e.target.closest('button');
    if (target?.dataset.inspect) select(target.dataset.inspect);
    if (target?.dataset.floorRun) switchRun(target.dataset.floorRun);
  };
  function assign(taskId, role) {
    const t = tasks.find(t=>t.task_id===taskId);
    if (!t || !assignmentMenu(run,t)) return;
    if (!run.team.some(m=>m.role===role && !m.planner && m.sandbox===t.sandbox))
      return officeError(new Error('Choose a worker with matching sandbox permissions.'));
    officeError(null);
    delete state.approvalOverrides[taskId];
    if (t.role===role) delete state.assignments[taskId];
    else state.assignments[taskId]=role;
    renderActiveRun();
  }
  body.onchange = e=>{
    if (e.target.dataset.assign) assign(e.target.dataset.assign,e.target.value);
    if (e.target.id==='autoReplan') {
      state.autoReplan = e.target.checked;
      renderActiveRun();
    }
  };
  body.ondragstart = e=>{
    const id = e.target.closest('[data-job]')?.dataset.job;
    if (id) e.dataTransfer.setData('application/x-studio-task', id);
  };
  $('officeRoster').ondragover = e=>{ if (e.dataTransfer.types.includes('application/x-studio-task')) e.preventDefault(); };
  $('officeRoster').ondrop = e=>{
    e.preventDefault();
    const role = e.target.closest('[data-role]')?.dataset.role;
    const id = e.dataTransfer.getData('application/x-studio-task');
    if (role && id) assign(id,role);
  };
}

export function selectRoom(mode) {
  for (const button of document.querySelectorAll('[data-room]'))
    button.setAttribute('aria-pressed', String(button.dataset.room===mode));
}

export function tickClocks(now=Date.now()) {
  for (const el of document.querySelectorAll('#office [data-elapsed]')) {
    const elapsed = Number(el.dataset.elapsed) + (el.dataset.since ? Math.max(0,now-Number(el.dataset.since)) : 0);
    el.textContent = duration(elapsed);
  }
  for (const el of document.querySelectorAll('#office [data-until]')) {
    const left = Math.ceil((Number(el.dataset.until)-Date.now())/1000);
    el.textContent = left>0 ? Math.floor(left/3600)+'h '+Math.floor(left%3600/60)+'m '+left%60+'s' : 'Awaiting next check';
  }
}
