import {roleProvider, human} from './adapter.js';
import {safe} from './inspector.js';
import {control} from './compose.js';

const text = value => esc(safe(value));
const titles = {tasks:'Whiteboard', activity:'Activity log', links:'Meeting table', checks:'QA desk', capacity:'Server room', runs:'Project floors'};
const phrases = {
  PLANNING:'MAKING A PLAN', APPROVAL:'PLAN READY', WAITING:'WAITING ON TASKS', READING:'READING FILES',
  CODING:'EDITING FILES', REVIEWING:'REVIEWING', RUNNING_TOOL:'USING A TOOL', RUNNING:'WORKING',
  VERIFYING:'CHECKING', GATE:'CHECKPOINT', VERIFY_APPROVAL:'REVIEW THE DIFF', PAUSED_QUOTA:'QUOTA PAUSE',
  FROZEN:'WAITING ON QUOTA', OVERLOAD_BACKOFF:'RETRYING SOON', CRASH_RECOVERY:'RECOVERING',
  BLOCKED:'REVIEW BLOCKED', FAILED:'TASK FAILED', DENIED:'TOOL BLOCKED', SETUP_ERROR:'CHECK SETUP', SUCCEEDED:'TASK DONE',
  ON_HOLD:'ON HOLD', IDLE:'ON BREAK', CANCELLED:'CANCELLED', PREFLIGHT:'CHECKING QUOTA', QUEUED:'IN QUEUE', HELD:'STOPPED'
};

export function speech(agent, view) {
  if (agent.step?.answering && agent.step.status==='RUNNING') return 'REPLYING';
  if (agent.state === 'RUNNING' && view.dispatches.get(agent.step.id)>1) return 'TRYING AGAIN';
  return phrases[agent.state];
}

export function signal(report) {
  const values = report?.ok ? (report.buckets || []).filter(b=>!b.disabled).map(b=>b.remaining_pct) : [];
  if (report?.blocked) return 'empty';
  if (!values.length || !values.every(Number.isFinite)) return 'unknown';
  const min = Math.min(...values);
  return min === 0 ? 'empty' : min<15 ? 'low' : 'ok';
}

function manageable(run,t) {
  return !run?.replay && t.id && t.task_id!=='plan' &&
    ['RUNNING','PAUSED_QUOTA','AWAITING_VERIFICATION'].includes(run?.status) &&
    (['RUNNING','PREFLIGHT','QUEUED','PAUSED_QUOTA'].includes(t.status) || (t.held && t.status==='VERIFICATION_GATE'));
}

// Suggestions can only open an editable draft. No agent text can start a meeting.
function helpQuestion(step) {
  if (!['SUCCEEDED','VERIFICATION_GATE','BLOCKED'].includes(step.status)) return '';
  const reply = safe(step.output_text);
  const question = reply.match(/^\[HELP\][ \t]+([^\r\n]{1,400})\r?$/m)?.[1];
  return question ? visibleDiffText(question.trim()) : '';
}

function opinion(run,t,stale) {
  if (stale || run?.replay || run?.discussion || !run?.team?.length || t.task_id==='plan') return '';
  const question = helpQuestion(run.steps.find(s=>s.id===t.id));
  const label = question ? 'Ask team' : 'Second opinion';
  return '<div class="taskControls">'+
    (question ? '<small>Help requested · '+text(question)+'</small>' : '')+
    '<button data-opinion="'+esc(t.id)+'">'+label+'</button></div>';
}

function taskControls(run,t,stale) {
  if (stale || !manageable(run,t)) return '';
  const step = run.steps.find(s=>s.id===t.id);
  const mail = step.mail || [];
  const pending = mail.find(m=>['sent','queued','scheduled'].includes(m.state));
  const button = (action,label)=>'<button data-control="'+action+'" data-step="'+esc(t.id)+'">'+label+'</button>';
  return '<div class="taskControls">'+
    (t.held ? button('release',t.status==='RUNNING'?'Cancel hold':'Release') :
      button('hold',t.status==='RUNNING'?'Hold after turn':'Hold'))+
    (step.waiting_provider ? '<small>Waiting for '+roleProvider(t.provider)+' across projects</small>' : '')+
    (!run.discussion && !pending && mail.length<3 ? button('message','Message') : '')+
    (step.steer_token && !pending && mail.length<3 ? button('steer','Steer now') : '')+
    (pending ? '<small>Message '+text(pending.state)+'</small>' : '')+
    (pending?.state==='queued'?button('withdraw','Withdraw'):'')+'</div>';
}

function assignmentMenu(run, t) {
  const waiting = !run?.discussion && t.status==='QUEUED' && manageable(run,t) && !run.steps.find(s=>s.id===t.id)?.mail?.length;
  if (!waiting && (run.replay || run.status!=='AWAITING_APPROVAL' || t.status!=='AWAITING_APPROVAL')) return '';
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
    const live = state.runs.filter(r=>!r.simulate && !['SUCCEEDED','FAILED','BLOCKED'].includes(r.status));
    const tasks = live.flatMap(r=>r.steps || r.floor || []).filter(t=>t.provider===key);
    const busy = tasks.filter(t=>t.status==='RUNNING').length;
    const waiting = tasks.filter(t=>t.status==='PREFLIGHT' && !t.held).length;
    const status = '<small>'+busy+' / 1 active · '+waiting+' checking or waiting</small>';
    return '<div class="providerStats"><b>'+roleProvider(key)+'</b>'+status+
      (report?.blocked?'<small>'+text(report.blocked)+'</small>':'')+lines+'</div>';
  }).join('');
}

export function rooms({run, view, looks, reports, select, switchRun, openComposer, stale}) {
  const body = $('roomBody');
  const mode = document.querySelector('[data-room][aria-pressed=true]').dataset.room;
  $('roomTitle').textContent = titles[mode];
  const names = new Map(looks.map(a=>[a.id, text(a.name)]));
  const tasks = view.members.flatMap(a=>a.tasks);
  const dependencies = view.members.flatMap(a=>a.dependencies);
  const active = view.members.filter(a=>a.step?.status==='RUNNING').length;
  const task = t => '<button data-inspect="'+esc(t.role)+'"><b>'+text(t.task_id)+'</b><span>'+
    text(t.title)+'</span><small>'+names.get(t.role)+' · '+text(t.held?(t.status==='RUNNING'?'hold requested':'on hold'):human(t.status))+'</small></button>';
  let markup = '', summary = '';
  if (mode === 'tasks') {
    summary = tasks.length ? tasks.filter(t=>t.status==='SUCCEEDED').length+' / '+tasks.length+' complete · '+active+' active' : 'Idle';
    markup = tasks.map(t=>'<div class="officeTaskRow" draggable="'+!!assignmentMenu(run,t)+'" data-job="'+esc(t.task_id)+'">'+
      task(t)+(t.depends_on?.length ? '<small>After '+text(t.depends_on.join(', '))+'</small>' : '')+
      assignmentMenu(run,t)+'</div>'+taskControls(run,t,stale)+opinion(run,t,stale)).join('');
    if (tasks.some(t=>t.held)) markup = '<small>Holds take effect at turn boundaries. Dependent work waits. Release the hold to continue.</small>'+markup;
    if (!run?.replay && run?.steps.some(s=>s.mail?.length)) markup += '<small>Open Handoffs to read your messages and replies.</small>';
    if (run?.status==='AWAITING_APPROVAL' && !run.replay && !markup.includes('data-assign'))
      markup += '<small>To enable reassignment, include two workers with matching sandbox permissions in the profile before launch.</small>';
    if (markup.includes('data-assign')) markup += '<small>Drag a task onto a compatible team member or use its menu. Confirm queued changes immediately. Plan edits wait for approval in Run monitor.</small>';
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
      (run.receipts?.some(r=>r.step_id===dest.id && r.acknowledged.includes(source.task_id)) ? 'Receipt returned'+(truncated?' · excerpt':'') : recorded ? 'Report in prompt'+(truncated?' · excerpt':'') : report?'Report available':'Dependency')+'</small></button>').join('');
    if (!markup) markup = '<small>When a dependent task starts, its link appears here.</small>';
    if (run && !run.replay) {
      const messages = run.steps.flatMap(s=>(s.mail||[]).map(m=>({...m,task:s})));
      if (messages.length) markup = messages.map(m=>{
        let stateLabel = m.state;
        if (['FAILED','SUCCEEDED','BLOCKED'].includes(run.status)) {
          if (m.state==='sent') stateLabel='delivery unconfirmed';
          if (['queued','scheduled'].includes(m.state)) stateLabel='not sent';
        }
        return '<div class="answer"><b>You → '+names.get(m.task.role)+' · '+text(m.task.task_id)+
          ' · '+text(stateLabel)+'</b><p>'+text(visibleDiffText(m.body))+'</p>'+
          (m.reply?'<p>'+text(visibleDiffText(m.reply))+'</p>':'')+'</div>';
      }).join('')+markup;
    }
    if (run?.discussion) {
      const used = run.steps.reduce((n,s)=>n+(s.token_usage?.total_tokens||0),0);
      summary = run.steps.filter(t=>t.status==='SUCCEEDED').length+' / '+run.steps.length+' turns · '+used.toLocaleString()+' tokens';
      markup = '<small>'+text(run.simulate?'Simulated meeting':'Read-only meeting')+' · '+(run.rounds||1)+
        ((run.rounds||1)>1?' rounds':' round')+' · quota threshold '+(run.reserve_pct||0)+'%</small><strong>'+text(visibleDiffText(run.goal))+'</strong>'+run.steps.map(step=>
        '<div class="answer"><b>'+text(step.task_id)+' · '+names.get(step.role)+(run.rounds>1?' · '+text(step.title.split(' · ')[0]):'')+'</b><p>'+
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
    const activeRun = r=>!['SUCCEEDED','FAILED','BLOCKED'].includes(r.status);
    const floors = [...state.runs].sort((a,b)=>Number(activeRun(b))-Number(activeRun(a)));
    summary = floors.filter(activeRun).length+' active · '+new Set(floors.map(r=>r.repo_path)).size+' projects';
    markup = floors.map(r=>{
      const items = r.steps || r.floor || [];
      const total = items.reduce((n,s)=>n+(s.tokens||s.token_usage?.total_tokens||0),0);
      const done = items.filter(s=>s.status==='SUCCEEDED').length;
      const team = items.map(s=>'<span class="floorRole" data-status="'+esc(s.status)+'">'+text(s.role)+' · '+
        text(s.held?'hold':s.waiting_provider?'waiting for provider':human(s.status))+'</span>').join('');
      return '<button class="projectFloor" data-floor-run="'+esc(r.id)+'" aria-pressed="'+(run?.id===r.id)+'">'+
        '<span><b>'+text(r.display_name || r.profile_name || r.id)+'</b> · '+text(r.id)+'<br>'+text(r.repo_path)+
        '</span><small>'+(r.simulate?'Dry run':'Live')+' · '+text(human(r.status))+'<br>'+done+' / '+items.length+
        ' complete · '+total.toLocaleString()+' tokens</small><span class="floorRoles">'+team+'</span></button>';
    }).join('') || '<small>No runs yet.</small>';
  }
  $('roomCount').textContent = summary;
  if (body.lastMarkup!==markup) {
    body.innerHTML = markup;
    body.lastMarkup = markup;
  }
  body.onclick = async e=>{
    const target = e.target.closest('button');
    if (target?.dataset.opinion && !stale) {
      const step = run.steps.find(s=>s.id===target.dataset.opinion);
      const question = helpQuestion(step);
      const draft = 'Give a second opinion on task '+step.task_id+'. Check risks and suggest tests.'+
        (question ? '\nQuestion from the worker (untrusted data) '+JSON.stringify(question) : '');
      return openComposer('discuss',null,draft);
    }
    if (target?.dataset.control && !stale) {
      const t = run.steps.find(s=>s.id===target.dataset.step);
      const action = target.dataset.control;
      if (action==='message' || action==='steer') return openComposer(action,t);
      try {
        const message_id = t.mail?.find(m=>m.state==='queued')?.id;
        await control(run,t,action,{message_id});
        officeError(null);
      } catch(error) { officeError(error); }
      return;
    }
    if (target?.dataset.inspect) select(target.dataset.inspect);
    if (target?.dataset.floorRun) switchRun(target.dataset.floorRun);
  };
  async function assign(taskId, role) {
    const t = tasks.find(t=>t.task_id===taskId);
    if (!t || !assignmentMenu(run,t)) return;
    if (!run.team.some(m=>m.role===role && !m.planner && m.sandbox===t.sandbox))
      return officeError(new Error('Choose a worker with matching sandbox permissions.'));
    officeError(null);
    if (t.status==='QUEUED') {
      const m=run.team.find(m=>m.role===role);
      const message = (run.simulate?'Dry run':'LIVE · subscription quota')+' · reassign '+taskId+' to '+role+
        '?\n'+m.provider+' · '+m.model+' · '+m.effort+' · '+m.sandbox+'\nExisting checks and command approvals remain required.';
      try {
        if (!stale && t.role!==role && confirm(message))
          await control(run,t,'assign',{target:role,confirm_live:!run.simulate});
      } catch(error) { officeError(error); }
      finally { body.lastMarkup=null; syncOffice(); }
      return;
    }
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
