// Reconstruct task milestones from the recorded boundaries. The live run stays untouched.
export function milestones(run, history) {
  return [
    {kind:'run_started', created_at:run.created_at},
    ...history,
    {kind:'run_finished', created_at:run.updated_at}
  ];
}

export function atMilestone(run, history, index) {
  const now = history[index];
  const steps = run.steps.map(s => ({
    id:s.id, run_id:s.run_id, task_id:s.task_id, title:s.title, role:s.role, role_name:s.role_name,
    provider:s.provider, model:s.model, effort:s.base_effort, sandbox:s.sandbox, depends_on:s.depends_on,
    verify_cmd:s.verify_cmd, status:s.task_id === 'plan' ? 'PREFLIGHT' : 'QUEUED'
  }));
  const snapshot = {id:run.id, team:run.team, simulate:run.simulate, simulated_planner:run.simulated_planner,
    profile_name:run.profile_name, status:run.discussion ? 'RUNNING' : 'PLANNING',
    steps, timeline:[], replay:true, clock:now.created_at};
  const events = [];
  let planned = !!run.discussion;
  for (const e of history.slice(0,index+1)) {
    const step = steps.find(s => s.id === e.step_id);
    const payload = {};
    switch (e.kind) {
      case 'plan_generated':
        planned = true;
        snapshot.plan_summary = 'Plan recorded';
        snapshot.status = run.require_approval ? 'AWAITING_APPROVAL' : 'RUNNING';
        for (const t of steps) t.status = t.task_id === 'plan' ? 'SUCCEEDED' :
          run.require_approval ? 'AWAITING_APPROVAL' : 'QUEUED';
        break;
      case 'plan_approved':
        for (const t of steps) if (t.status === 'AWAITING_APPROVAL') t.status = 'QUEUED';
        snapshot.status = 'RUNNING';
        break;
      case 'step_dispatched':
        if (step) {
          for (const s of steps) if (step.depends_on?.includes(s.task_id)) s.status = 'SUCCEEDED';
          step.status = 'RUNNING';
          step.effort = e.effort || step.effort;
          snapshot.status = step.task_id === 'plan' ? 'PLANNING' : 'RUNNING';
        }
        break;
      case 'verification_requested':
        if (step) step.status = 'VERIFICATION_GATE';
        snapshot.status = 'AWAITING_VERIFICATION';
        snapshot.verification = {step_id:e.step_id};
        break;
      case 'verification_approved':
        snapshot.status = 'RUNNING';
        break;
      case 'verification_result':
        if (step) step.status = 'VERIFICATION_GATE';
        break;
      case 'step_succeeded': if (step) step.status = 'SUCCEEDED'; break;
      case 'step_blocked': if (step) step.status = 'BLOCKED'; break;
      case 'step_failed':
        if (step) step.status = 'FAILED';
        if (e.failure === 'denied') payload.denied_actions = [{}];
        if (e.failure === 'setup') payload.error = 'Verification environment/setup error';
        break;
      case 'paused_quota': if (step) step.status = 'PAUSED_QUOTA'; break;
      case 'run_resumed': snapshot.status = 'RUNNING'; break;
      case 'overload_backoff': if (step) step.status = 'OVERLOAD_BACKOFF'; break;
      case 'attempt_interrupted': if (step) step.status = 'CRASH_RECOVERY'; break;
      case 'run_cancelled': case 'run_error': snapshot.status = 'FAILED'; break;
      case 'run_finished':
        planned = true;
        snapshot.status = run.status;
        snapshot.steps = run.steps;
        snapshot.review_warnings = run.review_warnings;
        break;
    }
    snapshot.timeline.push(e);
    events.push({kind:e.kind, step_id:e.step_id, created_at:e.created_at, run_id:run.id, payload});
  }
  if (!planned) snapshot.steps = steps.filter(s => s.task_id === 'plan');
  return {snapshot, events};
}

export function taskStats(tasks, timeline, simulated, now) {
  const ids = new Set(tasks.map(t => t.id));
  const open = new Map();
  let elapsed = 0, attempts = 0, checks = 0, failed = 0;
  for (const e of timeline || []) {
    if (!ids.has(e.step_id)) continue;
    const time = Date.parse(e.created_at);
    if (e.kind === 'step_dispatched') {
      if (!e.followup) attempts++;
      if (Number.isFinite(time)) {
        if (open.has(e.step_id)) elapsed += Math.max(0,time-open.get(e.step_id));
        open.set(e.step_id,time);
      }
    }
    if (e.kind === 'verification_result' && tasks.some(t=>t.id === e.step_id && t.hasCheck)) {
      checks++;
      if (e.passed === 0 || e.passed === false) failed++;
    }
    if (['verification_result','step_blocked','step_failed','paused_quota','overload_backoff','attempt_interrupted',
         'step_succeeded','plan_generated'].includes(e.kind) && open.has(e.step_id)) {
      if (Number.isFinite(time)) elapsed += Math.max(0,time-open.get(e.step_id));
      open.delete(e.step_id);
    }
  }
  let activeSince = null;
  const totals = {input:0, output:0, cached:0, total:0};
  for (const task of tasks) {
    if (open.has(task.id)) {
      const start = open.get(task.id);
      if (['RUNNING','VERIFICATION_GATE'].includes(task.status)) activeSince = start;
      else elapsed += Math.max(0,(Date.parse(task.updated_at) || now)-start);
    }
    const u = task.usage;
    if (!u) continue;
    totals.input += u.input_tokens || 0;
    totals.output += u.output_tokens || 0;
    totals.cached += u.cache_read_tokens || 0;
    totals.total += u.total_tokens || 0;
  }
  const input = totals.input + (tasks[0]?.provider === 'openai' && !simulated ? 0 : totals.cached);
  return {...totals, elapsed, activeSince, checks, failed, retries:Math.max(0,attempts-new Set(
    (timeline || []).filter(e=>ids.has(e.step_id) && e.kind==='step_dispatched').map(e=>e.step_id)).size),
    hit:input ? Math.min(100,100*totals.cached/input).toFixed(1)+'%' : '—',
    done:tasks.filter(t=>t.status==='SUCCEEDED').length};
}
