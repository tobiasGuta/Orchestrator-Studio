// Run against the production ES modules without a browser or a provider process.
import assert from 'node:assert/strict';
import {project, transitions, quotaFor, previewTeam} from './adapter.js';
import {capacity, grid, seats, findPathAStar} from './layout.js';

const roles = [
  {role:'reader',role_name:'Alex',provider:'openai',sandbox:'read-only'},
  {role:'writer',role_name:'Alex',provider:'antigravity',sandbox:'workspace-write'},
];
const first = {id:'a:t1',task_id:'t1',...roles[0],dispatch_count:1,status:'RUNNING'};
const next = {id:'a:t2',task_id:'t2',...roles[1],status:'QUEUED',depends_on:['t1']};
const run = {id:'a',team:roles,status:'RUNNING',steps:[first,next]};
const snapshot = JSON.stringify(run);
const read = (step, change={}, events=[]) => project({...run,...change,steps:[{...first,...step},next]},[],events).members[0];
for (const [status,state] of Object.entries({
  QUEUED:'QUEUED', AWAITING_APPROVAL:'APPROVAL', PREFLIGHT:'PREFLIGHT', RUNNING:'RUNNING',
  VERIFICATION_GATE:'GATE', PAUSED_QUOTA:'PAUSED_QUOTA', OVERLOAD_BACKOFF:'OVERLOAD_BACKOFF',
  CRASH_RECOVERY:'CRASH_RECOVERY', REPLAN_REQUESTED:'REPLAN_REQUESTED', SUCCEEDED:'SUCCEEDED',
  FAILED:'FAILED', UNDOCUMENTED:'UNKNOWN',
})) assert.equal(read({status}).state,state);
assert.equal(read({reviewer:true}).state,'REVIEWING');
assert.equal(read({status:'VERIFICATION_GATE',verification_status:'RUNNING'}).state,'VERIFYING');
assert.equal(read({status:'FAILED'},{status:'FAILED',timeline:[{kind:'run_cancelled'}]}).state,'CANCELLED');
assert.equal(project(run).members[1].state,'WAITING');
assert.equal(project({...run,steps:[{...first,status:'PAUSED_QUOTA'},{...next,provider:first.provider}]}).members[1].state,'FROZEN');
assert.equal(project({...run,status:'AWAITING_REPLAN'}).members[1].state,'HELD');
assert.equal(project({...run,status:'PAUSING_FOR_REPLAN'}).members[0].state,'RUNNING'); // draining reader
const planner = {...roles[0], planner:true};
const planning = {...run, team:[planner], steps:[],status:'PLANNING'};
assert.equal(project(planning).members[0].state,'PLANNING');
for (const [status,state] of Object.entries({REPLANNING:'REPLANNING',REPLAN_PAUSED_QUOTA:'PAUSED_QUOTA',
  AWAITING_REPLAN_APPROVAL:'REVISED',REPLAN_FAILED:'FAILED'})) {
  assert.equal(project({...planning,status,revision_planner:{...first,task_id:'plan'}}).members[0].state,state);
}
const event = {run_id:'a',step_id:first.id,kind:'item_event',
  payload:{item_type:'file_change',event_type:'item.started',text:'do not display'}};
for (const [e,label] of [
  [event,'CODING'],[{...event,run_id:'other'},'RUNNING'],[{...event,step_id:next.id},'RUNNING'],
  [{...event,payload:{...event.payload,event_type:'item.completed'}},'RUNNING'],
  [{...event,payload:{...event.payload,item_type:'reasoning'}},'RUNNING'],
  [{...event,payload:{...event.payload,item_type:'command_execution'}},'RUNNING_TOOL'],
  [{...event,kind:'step_update',payload:{tool_name:'view_file',state:'RUNNING'}},'READING'],
  [{...event,kind:'step_update',payload:{tool_name:'view_file',state:'DONE'}},'RUNNING'],
]) {
  const projected = read({}, {}, [e]);
  assert.equal(projected.state,label);
  assert.ok(!JSON.stringify(projected).includes('do not display'));
  assert.ok(!('progress' in projected));
}
assert.equal(read({}, {}, Array(200).fill(event)).recent.length,5);
assert.equal(read({}, {}, [event,{...event,kind:'step_dispatched'}]).state,'RUNNING');

const before = transitions(project(run));
const completed = {...first,status:'SUCCEEDED',plan_version:1};
const received = {...next,status:'RUNNING',plan_version:2,dispatch_count:1,supplied:[{step:first.id,truncated:true}]};
const current = project({...run,steps:[completed,received]});
const delivered = transitions(current,before);
assert.deepEqual(delivered.effects,[{kind:'done',to:'reader'},{kind:'handoff',from:'reader',to:'writer'}]);
assert.equal(current.members[1].received[0].source.plan_version,1);
assert.equal(current.members[1].received[0].ref.truncated,true);
assert.deepEqual(transitions(current).effects,[]);
assert.deepEqual(transitions(current,delivered).effects,[]);
assert.deepEqual(transitions({...current,id:'other'},before).effects,[]);
// Delivery is a persisted dispatch receipt, independent of permissions or provider.
for (const src of ['read-only','workspace-write']) {
  for (const dst of ['read-only','workspace-write']) {
    const source = {...completed,sandbox:src};
    const dest = {...received,sandbox:dst};
    const queued = project({...run,steps:[source,{...next,sandbox:dst}]});
    assert.ok(!transitions(queued,before).effects.some(e=>e.kind==='handoff'));
    const receipt = project({...run,steps:[source,dest]});
    assert.deepEqual(transitions(receipt,transitions(queued)).effects,
      [{kind:'handoff',from:'reader',to:'writer'}]);
    assert.equal(receipt.members[1].received[0].source.provider, 'openai');
    assert.equal(receipt.members[1].received[0].dest.provider, 'antigravity');
  }
}
const retried = project({...run,steps:[completed,{...received,dispatch_count:2}]});
assert.deepEqual(retried.members.map(m=>m.id),['reader','writer']);
assert.equal(transitions(retried,delivered).effects.length,1);
assert.equal(project({...run,steps:[completed,{...received,role:'reader'}]}).members[0].tasks.length,2);
assert.equal(project({...run,steps:[completed,{...received,retired:true}]}).members[1].state,'IDLE');
assert.equal(project({id:'single',steps:[first]}).members.length,1);
assert.equal(project(null,previewTeam({profiles:{p:{planner:'r',workers:['w']}},
  roles:{r:{enabled:true},w:{enabled:false}}},'p')).members.length,1);
assert.equal(JSON.stringify(run),snapshot);

const report = {ok:true,provider:'antigravity',buckets:[{pool_name:'Gemini Models',remaining_pct:0},
  {pool_name:'Claude and GPT models',remaining_pct:42}]};
assert.deepEqual(quotaFor(null,'any'),[]);
assert.equal(quotaFor(report,'gemini')[0].remaining_pct,0);
assert.equal(quotaFor(report,'claude')[0].remaining_pct,42);
assert.equal(read({status:'PAUSED_QUOTA'}).state,'PAUSED_QUOTA');
assert.equal(read({status:'PREFLIGHT'}).state,'PREFLIGHT');
for (const state of ['IDLE','PLANNING','VERIFYING','PAUSED_QUOTA','RUNNING']) {
  const list = Array.from({length:capacity},(_,i)=>({id:i,state,home:'engineering'}));
  const positions = [...seats(list).values()];
  assert.equal(new Set(positions.map(p=>p.x+','+p.y)).size,capacity);
  for (const {x,y} of positions) {
    assert.equal(grid[y][x],0);
    const path = findPathAStar(12,7,x,y);
    assert.deepEqual(path.at(-1),{x,y});
    assert.ok(path.every(p=>!grid[p.y][p.x]));
  }
}
