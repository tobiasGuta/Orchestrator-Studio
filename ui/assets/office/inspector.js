import {labels, quotaFor, human, roleProvider} from './adapter.js';
import {taskStats} from './history.js';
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
  if (['CANCELLED','FAILED','BLOCKED','DENIED','SETUP_ERROR'].includes(state)) return 'err';
  if (['SUCCEEDED','RUNNING','CODING','READING','RUNNING_TOOL','VERIFYING','REVIEWING'].includes(state)) return 'ok';
  if (['IDLE','QUEUED','WAITING','UNKNOWN'].includes(state)) return 'quiet';
  if (state === 'PLANNING') return 'planning';
  return 'warn';
}

const decision = {
  AWAITING_APPROVAL:'Review and approve the plan in the run monitor.',
  AWAITING_VERIFICATION:'Review the checkpoint in the Diff tab before approving verification.',
  PAUSED_QUOTA:'Quota pause. Studio must confirm capacity before resuming.',
  RECOVERED:'Recovered after interruption. Inspect work before resuming in the run monitor.',
  BLOCKED:'Review blocked. Check the agent output before retrying.',
  FAILED:'Run failed. Inspect the timeline in the run monitor.',
  CANCELLED:'Run cancelled.',
};

export function notice(view, run) {
  const bar = $('officeNotice');
  const alerts = view.members.filter(m=>m.state==='PAUSED_QUOTA')
    .map(m => roleProvider(m.member.provider)+' · '+m.id+' · quota pause');
  const message = run?.replay ? 'Replay · recorded task milestones. Quota readings are current.' : decision[view.status] || alerts.join(' / ') ||
    (!run ? 'Previewing the saved team. Select a run to see assignments.' : '');
  const followup = run && Object.hasOwn(run,'replacement_plan') ?
    (run.replacement_plan ? 'Replacement plan requested · see '+run.replacement_plan+' in Floors.' :
      'Could not start a replacement plan. Check the destination before trying again.') : '';
  bar.textContent = [message, followup, ...(run?.review_warnings || [])].filter(Boolean).map(safe).join(' ');
  bar.hidden = !bar.textContent;
}

function dependencies(agent, simulated) {
  if (!agent.dependencies.length) return '';
  const items = agent.dependencies.map(({source,dest,report}) =>
    '<li>'+text(source.role_name || source.role)+' · '+text(source.task_id)+' → '+text(dest.task_id)+
    (report ? ' · report context' : ' · task dependency')+'</li>');
  return '<h3>'+(simulated ? 'Simulated dependencies' : 'Task dependencies')+'</h3><ul>'+items.join('')+'</ul>';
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
  const role = member.planner ? 'Planner' : member.reviewer ? 'Review role' : 'Worker';
  const owner = JSON.stringify([run?.id,agent.id]);
  $('agentName').textContent = look.name;
  $('agentRole').textContent = safe(member.role_name);
  portrait($('agentPortrait'), agent.id);
  const pinFields = fields([['Role', role.toLowerCase() === agent.id ? role : role+' · '+agent.id], ['Provider',roleProvider(pin.provider)],
    ['Model',pin.model],['Effort',pin.base_effort && pin.base_effort !== pin.effort ? pin.base_effort+' → '+pin.effort : pin.effort],['Sandbox',pin.sandbox]]);
  const activity = '<div class="assignmentBox"><strong class="'+tone(state)+'">'+labels[state]+'</strong>'+
    (step ? '<div>'+text(step.task_id)+' · '+text(step.title)+'</div>'+
      fields([['Step', human(step.status)],['Depends on',step.depends_on?.join(', ') || 'None'],
        ['Dispatches', view.dispatches.get(step.id) || null],
        ['Next check', step.wake_at && new Date(step.wake_at).toLocaleString()]]) :
      '<div>No assignment</div>')+'</div>';
  const all = tasks.length > 1 ? '<details><summary>All assignments · '+tasks.length+'</summary>'+
    tasks.map(t => '<p>'+text(t.task_id)+' · '+text(t.title)+' · '+text(human(t.status))+'</p>').join('')+'</details>' : '';
  const info = run ? '<details><summary>Git &amp; run details</summary>'+fields([['Run', run.id],
    ['Branch',run.branch_name],['Worktree',run.worktree_path],['Checkpoint',run.wip_commit_sha],
    ['Run state', human(view.status)]])+'</details>' : '';
  const log = recent.length ? '<h3>Recent activity · UTC</h3>'+recent.map(e =>
    '<div class="officeLog"><time>'+text(e.time?.slice(11,19))+'</time> '+text(e.task)+' · '+text(e.label)+'</div>').join('') : '';
  const stats = taskStats(tasks, run?.timeline, run?.simulate, Date.parse(run?.clock) || Date.now());
  const clock = '<span data-elapsed="'+stats.elapsed+'" data-since="'+(stats.activeSince || '')+'"></span>';
  const dashboard = !tasks.length ? '' : '<div class="agentMetrics"><div><b>'+stats.done+' / '+tasks.length+
    '</b>Tasks done</div><div><b>'+clock+'</b>Task time</div><div><b>'+stats.retries+'</b>Retries</div></div>'+
    (step?.wake_at && !run?.replay ? '<p>Next quota check · <b data-until="'+Date.parse(step.wake_at)+'"></b></p>' : '')+
    '<details><summary>Usage &amp; checks</summary>'+fields([
      ['Tokens',stats.total ? stats.total.toLocaleString() : 'Unavailable'],
      ['Input / output',stats.total ? stats.input.toLocaleString()+' / '+stats.output.toLocaleString() : null],
      ['Cached',stats.total ? stats.cached.toLocaleString()+' · '+stats.hit : null],
      ['Checks',stats.checks+' recorded · '+stats.failed+' failed']
    ])+'<small>Time includes verification and approval waits. Usage updates after turns.</small></details>';
  const markup = activity+dashboard+all+dependencies(agent, run?.simulate)+pinFields+
    '<h3>Shared '+text(roleProvider(pin.provider))+' quota</h3>'+capacity(reports[pin.provider], pin.model)+
    (run?.simulate ? '<small>Provider readings are separate from dry-run pauses.</small>' : '')+
    info+log+(run && !run.replay && step ? '<button id="officeTask">View in run monitor</button>' : '');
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
  if ($('officeTask')) $('officeTask').onclick = () => openMonitor(step.task_id);
}
