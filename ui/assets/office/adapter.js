// A projection of Studio's selected snapshot. No clock, transport or command interface.
const priority = ['RUNNING','VERIFICATION_GATE','PAUSED_QUOTA','OVERLOAD_BACKOFF','CRASH_RECOVERY',
  'BLOCKED','PREFLIGHT','AWAITING_APPROVAL','QUEUED','FAILED','SUCCEEDED'];

export const labels = {
  ON_HOLD:'On hold', IDLE: 'Idle', PLANNING: 'Planning', APPROVAL: 'Approval needed',
  HELD: 'Stopped', DENIED: 'Permission denied', SETUP_ERROR: 'Setup error',
  QUEUED: 'Queued', WAITING: 'Waiting on tasks', PREFLIGHT: 'Preflight', READING: 'Reading',
  CODING: 'Editing', REVIEWING: 'Reviewing', RUNNING_TOOL: 'Using a tool', RUNNING: 'Running',
  VERIFYING: 'Verifying', GATE: 'Verification gate', VERIFY_APPROVAL: 'Review diff', PAUSED_QUOTA: 'Quota pause',
  FROZEN: 'Provider paused', OVERLOAD_BACKOFF: 'Provider delay', CRASH_RECOVERY: 'Recovery',
  BLOCKED: 'Review blocked', FAILED: 'Failed', CANCELLED: 'Cancelled', SUCCEEDED: 'Succeeded', UNKNOWN: 'Unknown',
};

export const human = value => String(value || '').toLowerCase().replaceAll('_',' ');
export const roleProvider = provider => ({openai:'Codex', antigravity:'Antigravity'})[provider] || 'Unknown';

// Studio has no independent-review flag. A review role name is a display hint only.
function memberFor(source, planner) {
  const {role, role_name, provider, model, effort, sandbox} = source;
  const reviewer = !planner && sandbox === 'read-only' && /(^|[ _-])review(er)?($|[ _-])/i.test(role + ' ' + role_name);
  return {role, role_name:role_name || role, provider, model, effort, sandbox, planner, reviewer, characterSlot:source.character_slot};
}

export function previewTeam(config, profile) {
  const p = config?.profiles[profile];
  if (!p) return [];
  return [p.planner, ...p.workers].filter(key => config.roles[key]?.enabled).map(role => {
    const saved = config.roles[role];
    return memberFor({...saved, role, role_name:saved.name}, role === p.planner);
  });
}

// Tool metadata only. Never infer an edit from write access or inspect provider text.
function tool(payload) {
  const type = payload.item_type || payload.tool_name || payload.step_type;
  if (['file_change','write_to_file','replace_file_content','multi_replace_file_content'].includes(type)) return 'CODING';
  if (['view_file','read_file','list_dir','grep_search','find_by_name','git_diff','web_search'].includes(type)) return 'READING';
  if (payload.tool_name || ['tool','command_execution','mcp_tool_call'].includes(type)) return 'RUNNING_TOOL';
}

function running(step, events) {
  for (const e of events) {
    if (e.step_id !== step.id) continue;
    if (['step_dispatched','turn_completed','worker_init'].includes(e.kind)) break;
    if (!['step_update','item_event'].includes(e.kind)) continue;
    const p = e.payload || {};
    if (p.event_type === 'item.completed' || !['RUNNING','IN_PROGRESS','STARTED','EXECUTING'].includes(
      String(p.state || p.status || (p.event_type === 'item.started' ? 'STARTED' : '')).toUpperCase())) break;
    return tool(p) || 'RUNNING';
  }
  return 'RUNNING';
}

function activity(step, member, run, events, cancelled) {
  if (!step) return 'IDLE';
  if (step.status === 'SUCCEEDED') return 'SUCCEEDED';
  if (cancelled) return 'CANCELLED';
  if (step.status === 'FAILED') {
    const failure = events.find(e => e.step_id === step.id && e.kind === 'step_failed')?.payload;
    if (failure?.denied_actions?.length) return 'DENIED';
    if (failure?.error?.startsWith('Verification environment/setup error')) return 'SETUP_ERROR';
    return 'FAILED';
  }
  if (step.status === 'BLOCKED') return 'BLOCKED';
  if (['FAILED','BLOCKED'].includes(run.status)) return 'HELD';
  if (step.held && step.status!=='RUNNING' && step.status!=='PAUSED_QUOTA') return 'ON_HOLD';
  if (step.status === 'AWAITING_APPROVAL') return 'APPROVAL';
  if (['QUEUED','PREFLIGHT'].includes(step.status) && !member.planner) {
    if (run.steps.some(s => s.provider === step.provider && s.status === 'PAUSED_QUOTA')) return 'FROZEN';
    if (step.depends_on?.some(id => !run.steps.some(s => s.task_id === id && s.status === 'SUCCEEDED'))) return 'WAITING';
  }
  if (step.status === 'VERIFICATION_GATE') {
    if (run.status === 'AWAITING_VERIFICATION' && run.verification?.step_id === step.id) return 'VERIFY_APPROVAL';
    if (step.hasCheck && events.find(e => e.step_id === step.id &&
      ['verification_approved','verification_result','step_dispatched'].includes(e.kind))?.kind === 'verification_approved')
      return 'VERIFYING';
    return 'GATE';
  }
  if (step.status === 'RUNNING') {
    if (member.planner) return 'PLANNING';
    const status = running(step, events);
    return member.reviewer && status === 'RUNNING' ? 'REVIEWING' : status;
  }
  return priority.includes(step.status) ? step.status : 'UNKNOWN';
}

const activityKinds = new Set(['worker_init','step_dispatched','verification_requested','verification_result',
  'verification_approved','paused_quota','overload_backoff',
  'attempt_interrupted','step_failed','step_blocked','step_retry','effort_escalated','turn_completed','plan_generated']);

function recent(events, tasks) {
  const ids = new Set(tasks.map(t => t.id).filter(Boolean));
  const items = [];
  for (const e of events) {
    if (!ids.has(e.step_id)) continue;
    const p = e.payload || {};
    let label;
    if (activityKinds.has(e.kind)) label = e.kind.replaceAll('_',' ');
    if (e.kind === 'step_update' || e.kind === 'item_event') {
      const kind = tool(p);
      if (kind) label = {READING:'Read tool', CODING:'File change tool', RUNNING_TOOL:'Tool event'}[kind];
    }
    if (label) items.push({label, time:e.created_at, task:tasks.find(t => t.id === e.step_id).task_id});
    if (items.length === 5) break;
  }
  return items;
}

// Keep raw prompts, reports, command output and session details out of the office model.
function assignment(s) {
  const {id, task_id, role, role_name, title, status, provider, model, effort, sandbox, depends_on, wake_at} = s;
  const usage = {};
  for (const key of ['input_tokens','output_tokens','cache_read_tokens','total_tokens']) {
    const value = s.token_usage?.[key];
    if (Number.isFinite(value) && value >= 0) usage[key] = value;
  }
  return {id, task_id, role, role_name, title, status, provider, model, effort, base_effort:s.base_effort, sandbox, depends_on, wake_at,
    updated_at:s.updated_at, held:!!s.held, answering:!!s.mail?.some(m=>m.state==='sent'), usage, hasCheck:Boolean(s.verify_cmd), hasReport:sandbox === 'read-only' && Boolean(s.output_text)};
}

// Use the run's recorded assignments. Never substitute current profile settings for a past run.
export function project(run, preview = [], events = []) {
  const steps = (run?.steps || []).filter(s => !s.run_id || s.run_id === run.id).map(assignment);
  const roster = new Map((run ? (run.team || []).map(m => memberFor(m, m.planner)) : preview).map(m => [m.role, m]));
  for (const s of [run?.simulated_planner, ...steps]) {
    if (s && !roster.has(s.role)) roster.set(s.role, memberFor(s, s.task_id === 'plan' || s === run.simulated_planner));
  }
  const cancelled = run?.status === 'FAILED' &&
    (run.error === 'Cancelled by operator' || run.timeline?.some(e => e.kind === 'run_cancelled'));
  const tail = events.slice(-128).filter(e => e.run_id === run?.id).reverse();
  // Timeline keeps every dispatch even when the live event buffer rolls over.
  const dispatches = new Map(), contexts = new Map();
  for (const event of run?.timeline || []) {
    if (event.kind === 'step_dispatched') {
      dispatches.set(event.step_id, (dispatches.get(event.step_id) || 0) + 1);
      if (!event.followup) contexts.set(event.step_id, event.report_context);
    }
  }
  const members = Array.from(roster.values(), member => {
    const tasks = steps.filter(s => s.role === member.role);
    if (run?.simulated_planner && member.planner && !tasks.length && (run.status === 'PLANNING' || run.plan_summary)) {
      tasks.push({task_id:'plan', title:'Create task plan', role:member.role,
        status:run.status === 'PLANNING' ? 'RUNNING' : 'SUCCEEDED'});
    }
    let step = tasks.at(-1);
    for (const status of priority) {
      const match = tasks.findLast(t => t.status === status);
      if (match) { step = match; break; }
    }
    const state = activity(step, member, run, tail, cancelled);
    // Animate a dependency starting work, never claim the recipient read a report.
    // The prompt builder includes excerpts only from successful read-only dependencies.
    const dependencies = tasks.filter(t => dispatches.has(t.id)).flatMap(dest =>
      steps.filter(source => source.status === 'SUCCEEDED' && dest.depends_on?.includes(source.task_id))
        .map(source => {
          const refs = contexts.get(dest.id);
          const ref = refs?.find(r => r.task === source.task_id);
          return {source, dest, report:refs ? !!ref : source.hasReport, recorded:!!ref, truncated:ref?.truncated};
        }));
    return {id:member.role, member, tasks, step, state, dependencies, recent:recent(tail,tasks)};
  });
  return {id:run?.id, status:cancelled ? 'CANCELLED' : run?.status, members, dispatches};
}

// Baseline on entry, run changes and reconnect. Do not replay past assignments.
export function transitions(view, previous) {
  const marks = new Map(), effects = [];
  for (const agent of view.members) {
    for (const step of agent.tasks) {
      const id = step.id || agent.id + '/plan';
      const before = previous && previous.id === view.id && previous.marks.get(id);
      const count = view.dispatches.get(step.id) || 0;
      marks.set(id, {status:step.status, count});
      if (!before) continue;
      if (step.status === 'SUCCEEDED' && before.status !== 'SUCCEEDED') effects.push({kind:'done', to:agent.id});
      if (count <= before.count) continue;
      for (const {source, dest} of agent.dependencies) {
        if (step === dest && source.role !== agent.id) effects.push({kind:'handoff', from:source.role, to:agent.id});
      }
    }
  }
  return {id:view.id, marks, effects:effects.slice(-16)};
}

export function quotaFor(report, model) {
  if (!report?.ok) return [];
  const pool = /claude|gpt/i.test(model) ? 'claude and gpt models' : 'gemini models';
  return (report.buckets || []).filter(b => report.provider !== 'antigravity' || b.pool_name?.toLowerCase() === pool);
}
