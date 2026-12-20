// A projection of Studio's selected snapshot. No clock, transport or command interface.
const barrier = new Set(['PAUSING_FOR_REPLAN','AWAITING_REPLAN','REPLANNING','REPLAN_PAUSED_QUOTA',
  'AWAITING_REPLAN_APPROVAL','REPLAN_REJECTED','REPLAN_FAILED','REPLAN_LIMIT','REPLAN_CHECKPOINT_FAILED']);
const priority = ['RUNNING','VERIFICATION_GATE','PAUSED_QUOTA','OVERLOAD_BACKOFF','CRASH_RECOVERY',
  'REPLAN_REQUESTED','PREFLIGHT','AWAITING_APPROVAL','QUEUED','FAILED','SUCCEEDED'];

export const labels = {
  IDLE: 'Idle', PLANNING: 'Planning', REPLANNING: 'Replanning', APPROVAL: 'Approval needed',
  REVISED: 'Revised approval', REPLAN_REQUESTED: 'Discovery', HELD: 'Dispatch paused',
  QUEUED: 'Queued', WAITING: 'Waiting on tasks', PREFLIGHT: 'Preflight', READING: 'Reading',
  CODING: 'Editing', REVIEWING: 'Reviewing', RUNNING_TOOL: 'Using a tool', RUNNING: 'Running',
  VERIFYING: 'Verifying', GATE: 'Verification gate', PAUSED_QUOTA: 'Quota pause',
  FROZEN: 'Provider paused', OVERLOAD_BACKOFF: 'Provider delay', CRASH_RECOVERY: 'Recovery',
  FAILED: 'Failed', CANCELLED: 'Cancelled', SUCCEEDED: 'Succeeded', UNKNOWN: 'Unknown',
};

export function previewTeam(config, profile) {
  const p = config?.profiles[profile];
  if (!p) return [];
  return [p.planner, ...p.workers].filter(key => config.roles[key]?.enabled).map(role => {
    const {name, provider, model, effort, sandbox, reviewer} = config.roles[role];
    return {role, role_name:name || role, provider, model, effort, sandbox, reviewer, planner:role === p.planner};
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
  if (step.reviewer) return 'REVIEWING';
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
  if (member.planner && run?.status === 'AWAITING_REPLAN_APPROVAL') return 'REVISED';
  if (member.planner && run?.status === 'REPLAN_PAUSED_QUOTA') return 'PAUSED_QUOTA';
  if (member.planner && run?.status === 'REPLAN_REJECTED') return 'HELD';
  if (member.planner && run?.status === 'REPLAN_FAILED') return 'FAILED';
  if (!step) return 'IDLE';
  if (step.status === 'SUCCEEDED') return 'SUCCEEDED';
  if (cancelled || step.execution_status === 'CANCELLED') return 'CANCELLED';
  if (run.status === 'FAILED') return step.status === 'FAILED' ? 'FAILED' : 'HELD';
  if (step.status === 'AWAITING_APPROVAL') return 'APPROVAL';
  if (['QUEUED','PREFLIGHT'].includes(step.status) && !member.planner) {
    if (barrier.has(run.status)) return 'HELD';
    if (run.steps.some(s => s.provider === step.provider && s.status === 'PAUSED_QUOTA')) return 'FROZEN';
    if (step.depends_on?.some(id => !run.steps.some(s => s.task_id === id && s.status === 'SUCCEEDED'))) return 'WAITING';
  }
  if (step.status === 'VERIFICATION_GATE') return step.verification_status === 'RUNNING' ? 'VERIFYING' : 'GATE';
  if (step.status === 'RUNNING') {
    if (member.planner) return run.status === 'REPLANNING' ? 'REPLANNING' : 'PLANNING';
    return running(step, events);
  }
  return priority.includes(step.status) ? step.status : 'UNKNOWN';
}

const activityKinds = new Set(['worker_init','step_dispatched','verification_started','verification_result',
  'handoff_created','handoff_injected','replan_requested','review_result','paused_quota','overload_backoff',
  'attempt_interrupted','step_failed','effort_escalated','turn_completed','plan_generated','replan_proposed']);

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

export function project(run, preview = [], events = [], details = null) {
  const steps = (run?.steps || []).filter(s => !s.retired && (!s.run_id || s.run_id === run.id));
  const roster = new Map((run ? run.team || [] : preview).map(m => [m.role, m]));
  for (const s of [run?.simulated_planner, ...steps]) {
    if (s && !roster.has(s.role)) roster.set(s.role, {...s, planner:s.task_id === 'plan' || s === run.simulated_planner});
  }
  const cancelled = run?.status === 'CANCELLED' || (run?.status === 'FAILED' &&
    (run.error === 'Cancelled by operator' || run.timeline?.some(e => e.kind === 'run_cancelled')));
  const tail = events.slice(-128).filter(e => e.run_id === run?.id).reverse();
  const members = Array.from(roster.values(), member => {
    const tasks = steps.filter(s => s.role === member.role);
    if (member.planner && !tasks.length && (run?.status === 'PLANNING' || run?.simulated_planner && run.plan_summary)) {
      tasks.push({task_id:'plan', title:'Create task plan', role:member.role,
        status:run.status === 'PLANNING' ? 'RUNNING' : 'SUCCEEDED'});
    }
    // Only one step per provider can execute at a time in a run. Prefer work
    // in progress, then blocked and queued steps, then the last result.
    let step = tasks.at(-1);
    for (const status of priority) {
      const match = tasks.findLast(t => t.status === status);
      if (match) { step = match; break; }
    }
    if (member.planner && run?.revision_planner?.role === member.role) {
      step = run.revision_planner;
      tasks.push(step);
    }
    const state = activity(step, member, run, tail, cancelled);
    const received = tasks.flatMap(dest => (dest.supplied || []).map(ref => {
      const source = steps.find(s => s.id === ref.step && s.status === 'SUCCEEDED');
      return {dest, source, ref};
    }));
    return {id:member.role, member, tasks, step, state, received, recent:recent(tail,tasks)};
  });
  return {id:run?.id, status:cancelled ? 'CANCELLED' : run?.status, members,
    paused:barrier.has(run?.status), revision:run?.adaptive?.active, details};
}

// Compare persisted dispatch receipts, including retries, even if their socket events
// arrived before the new graph. The initial snapshot is a baseline, never a replay.
export function transitions(view, previous) {
  const marks = new Map(), effects = [];
  for (const agent of view.members) {
    for (const step of agent.tasks) {
      const id = step.id || agent.id + '/plan';
      const before = previous && previous.id === view.id && previous.marks.get(id);
      const sources = new Set((step.supplied || []).map(s => s.step));
      marks.set(id, {status:step.status, attempt:step.dispatch_count, sources});
      if (!before) continue;
      if (step.status === 'SUCCEEDED' && before.status !== 'SUCCEEDED') effects.push({kind:'done', to:agent.id});
      for (const {source, dest} of agent.received) {
        if (step !== dest || !source) continue;
        if (before.attempt !== step.dispatch_count || !before.sources.has(source.id)) {
          effects.push({kind:'handoff', from:source.role, to:agent.id});
        }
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
