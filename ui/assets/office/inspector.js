import {labels, quotaFor} from './adapter.js';
import {portrait} from './renderer.js';

// Untrusted labels and reports are text. Never render messages, prompts, tool
// arguments, session IDs, verification output, private thoughts or raw errors.
export function safe(value) {
  const s = String(value ?? '');
  return /authorization\s*[:=]|\bbearer\s+|(?:api[_ -]?key|password|secret|token|agy_adc_auth)["']?\s*[:=]|\b(?:sk-|ghp_|github_pat_|ya29\.)[\w.-]+|-----BEGIN .*PRIVATE KEY|<think(?:ing)?>/i.test(s) ? '[withheld]' : s;
}
const text = value => esc(safe(value));
const fields = rows => '<dl>' + rows.filter(([,v]) => v != null && v !== '').map(([k,v]) =>
  '<dt>'+k+'</dt><dd>'+text(v)+'</dd>').join('')+'</dl>';

export function tone(state) {
  if (['CANCELLED','FAILED'].includes(state)) return 'err';
  if (['SUCCEEDED','RUNNING','CODING','READING','RUNNING_TOOL','VERIFYING','REVIEWING'].includes(state)) return 'ok';
  if (['IDLE','QUEUED','WAITING','UNKNOWN'].includes(state)) return 'quiet';
  if (['PLANNING','REPLANNING'].includes(state)) return 'planning';
  return 'warn';
}

const decision = {
  AWAITING_APPROVAL:'Review the plan and approve execution in Run monitor.',
  PAUSING_FOR_REPLAN:'Discovery reported. Studio is pausing dispatch.',
  AWAITING_REPLAN:'Dispatch paused. Authorize a read-only planner pass in Run monitor.',
  REPLANNING:'Dispatch paused while the planner revises the plan.',
  AWAITING_REPLAN_APPROVAL:'Revised plan ready. Compare and approve or reject in Run monitor.',
  REPLAN_REJECTED:'Proposal rejected. Dispatch remains paused.',
  REPLAN_LIMIT:'Planner pass limit reached. Dispatch remains paused.',
  REPLAN_CHECKPOINT_FAILED:'Checkpoint failed. Dispatch remains paused.',
  REPLAN_FAILED:'Planner pass failed. Inspect revision history in Run monitor.',
  PAUSED_QUOTA:'Quota pause. Studio must confirm capacity before resuming.',
  REPLAN_PAUSED_QUOTA:'Planner paused for quota. Execution remains paused.',
  RECOVERED:'Recovered after interruption. Inspect work before resuming in Run monitor.',
  FAILED:'Run failed. Inspect the timeline in Run monitor.',
};

export function notice(view, run) {
  const bar = $('officeNotice');
  const {status, details, paused} = view;
  const state = details?.state || run?.adaptive;
  const pending = status === 'AWAITING_REPLAN_APPROVAL' && details?.revisions?.at(-1);
  const requests = paused && state?.requests || [];
  const completed = run?.steps.filter(s => s.task_id !== 'plan' && s.status === 'SUCCEEDED').map(s => s.task_id);
  const alerts = view.members.filter(m=>m.state==='PAUSED_QUOTA')
    .map(m => roleProvider(m.member.provider)+' · '+m.id+' · quota pause');
  const message = decision[status] || alerts.join(' / ') || (!run ? 'No run selected. Showing idle roles from the saved profile.' : '');
  const markup = (message ? '<strong>'+text(message)+'</strong>' : '') +
    (paused && state ? '<div>Plan v'+text(state.active)+' · '+text(state.limit-state.pass)+' of '+text(state.limit)+
      ' planner passes left · Preserved '+text(completed.join(', ') || 'none')+'</div>' : '') +
    requests.map(({task,step,request:r}) =>
      '<div>Discovery · '+text(run.steps.find(s=>s.id===step)?.role_name)+' · '+text(task)+' — '+text(r.reason)+
      ' · Affected '+text(r.affected_tasks.join(', '))+'</div>').join('') +
    (pending ? '<div>Proposal v'+text(pending.version)+' · '+text(pending.payload.summary)+'</div>' : '') +
    (details?.unavailable ? '<div>Plan details unavailable. Reselect the run to retry.</div>' : '');
  bar.hidden = !markup;
  if (bar.innerHTML !== markup) bar.innerHTML = markup;
}

function reportContent(record) {
  if (!record) return '<small>No source report loaded. Check the source in Run monitor.</small>';
  let content = '<small>'+text(record.validation)+' · v'+text(record.revision)+' · '+text(record.provider)+
    ' · attempt '+text(record.attempt)+(record.truncated ? ' · shortened' : '')+'</small>';
  content += '<p>'+text(record.summary || record.excerpt)+'</p>';
  for (const key of ['findings','constraints','relevant_files','decisions','risks','recommendations','open_questions']) {
    if (record[key]?.length) content += '<b>'+human(key)+'</b><ul>'+record[key].map(i => '<li>'+text(i)+'</li>').join('')+'</ul>';
  }
  return content;
}

function knowledge(agent) {
  const received = agent.received.map(({source,dest,ref}) =>
    '<details class="receipt"><summary>'+text(source?.task_id || ref.step)+' → '+text(dest.task_id)+
    (ref.truncated ? ' · supplied shortened' : '')+'</summary>'+
    '<small>Delivery to v'+text(dest.plan_version)+' · '+text(source?.role_name)+' → '+text(dest.role_name)+'</small>'+
    (ref.truncated ? '<p>Showing the stored source. Studio shortened the delivered copy.</p>' : '')+
    reportContent(source?.handoff)+'</details>');
  const sent = agent.tasks.filter(s=>s.handoff).map(s => '<details><summary>From '+text(s.task_id)+
    '</summary>'+reportContent(s.handoff)+'</details>');
  return (received.length ? '<h3>Received handoffs · '+received.length+'</h3>'+received.join('') : '') +
    (sent.length ? '<h3>Source reports</h3>'+sent.join('') : '');
}

function capacity(report, model) {
  const buckets = quotaFor(report, model);
  if (!buckets.length) return '<small>Quota unavailable</small>';
  const checked = report.captured_at ? new Date(report.captured_at*1000).toLocaleString() : 'unknown';
  return fields(buckets.map(b => {
    const valid = Number.isFinite(b.remaining_pct) && b.remaining_pct >= 0 && b.remaining_pct <= 100;
    const balance = b.disabled ? 'Disabled' : valid ? percent(b)+' left' : 'Unknown';
    return [text(({'5h':'5-hour',weekly:'Weekly'})[b.window_type] || b.window_type),
      balance + (b.reset_time ? ' · resets '+new Date(b.reset_time).toLocaleString() : '')];
  })) + '<small>'+text(buckets[0].pool_name)+' · refreshed '+text(checked)+'</small>';
}

export function inspect(agent, look, run, view, reports) {
  $('inspector').hidden = !agent;
  if (!agent) {
    $('agentData').replaceChildren();
    delete $('agentData').lastMarkup;
    return;
  }
  const {member, step, state, tasks, recent} = agent;
  const pin = {...member,...step};
  const role = member.planner ? 'Planner' : member.reviewer ? 'Independent reviewer' : 'Worker';
  const owner = JSON.stringify([run?.id,agent.id]);
  $('agentName').textContent = look.name;
  $('agentRole').textContent = safe(member.role_name);
  portrait($('agentPortrait'), agent.id);
  const pinFields = fields([['Role', role.toLowerCase() === agent.id ? role : role+' · '+agent.id], ['Provider',roleProvider(pin.provider)],
    ['Model',pin.model],['Effort',pin.effort],['Sandbox',pin.sandbox]]);
  const activity = '<div class="assignmentBox"><strong class="'+tone(state)+'">'+labels[state]+'</strong>'+
    (step ? '<div>'+text(step.task_id)+' · '+text(step.title)+'</div>'+
      fields([['Step', human(step.status)],['Depends on',step.depends_on?.join(', ') || 'None'],
        ['Verification',step.verification_status && human(step.verification_status)],
        ['Revision', step.plan_version && 'v'+step.plan_version],['Attempt',step.dispatch_count || null],
        ['Next check', step.wake_at && new Date(step.wake_at).toLocaleString()]]) :
      '<div>No assignment</div>')+'</div>';
  const all = tasks.length > 1 ? '<details><summary>All assignments · '+tasks.length+'</summary>'+
    tasks.map(t => '<p>'+text(t.task_id)+' · '+text(t.title)+' · '+text(human(t.status))+'</p>').join('')+'</details>' : '';
  const info = run ? '<details><summary>Git &amp; run details</summary>'+fields([['Run', run.id],
    ['Branch',run.branch_name],['Worktree',run.worktree_path],['Checkpoint',step?.checkpoint_sha || run.wip_commit_sha],
    ['Active plan',view.revision && 'v'+view.revision],['Run state', human(view.status)]])+'</details>' : '';
  const log = recent.length ? '<h3>Recent activity</h3>'+recent.map(e =>
    '<div class="officeLog"><time>'+text(e.time?.slice(11,19))+'</time> '+text(e.task)+' · '+text(e.label)+'</div>').join('') : '';
  const approval = ['APPROVAL','REVISED','REPLAN_REQUESTED'].includes(state) && decision[view.status];
  const markup = activity+(approval ? '<p>'+text(approval)+'</p>' : '')+all+knowledge(agent)+pinFields+
    '<h3>Shared '+text(roleProvider(pin.provider))+' quota</h3>'+capacity(reports[pin.provider], pin.model)+
    (run?.simulate ? '<small>Provider readings are separate from dry-run pauses.</small>' : '')+
    info+log+(run && step ? '<button id="officeTask">View in run monitor</button>' : '');
  const box = $('agentData');
  if (owner === box.dataset.owner && markup === box.lastMarkup) return;
  const opened = new Set([...box.querySelectorAll('details[open]')].map(d=>d.firstChild.textContent));
  const focus = box.contains(document.activeElement) && document.activeElement.textContent;
  box.innerHTML = markup;
  if (owner === box.dataset.owner) {
    for (const d of box.querySelectorAll('details')) d.open = opened.has(d.firstChild.textContent);
    if (focus) Array.from(box.querySelectorAll('summary,button')).find(e=>e.textContent===focus)?.focus({preventScroll:true});
  } else $('inspector').scrollTop = 0;
  box.dataset.owner = owner;
  box.lastMarkup = markup;
  if ($('officeTask')) $('officeTask').onclick = () => openMonitor(step === run.revision_planner ? null : step.task_id);
}
