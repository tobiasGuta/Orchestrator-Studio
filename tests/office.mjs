import assert from 'node:assert/strict';
import {previewTeam, project, quotaFor, transitions} from '../ui/assets/office/adapter.js';
import {capacity, seats, grid, findPathAStar} from '../ui/assets/office/layout.js';

const team = previewTeam({
  profiles: {coding: {planner:'planner', workers:['writer','disabled']}},
  roles: {
    planner: {enabled:true, name:'Planner', instructions:'PRIVATE'},
    writer: {enabled:true, name:'Writer', effort:'low', sandbox:'workspace-write'},
    disabled: {enabled:false}
  }
}, 'coding');
assert.deepEqual(project(null, team).members.map(a => [a.id, a.state]), [['planner','IDLE'],['writer','IDLE']]);
assert.ok(!JSON.stringify(team).includes('PRIVATE'));

const source = {id:'r:a', run_id:'r', task_id:'a', role:'research', provider:'antigravity',
  sandbox:'read-only', status:'SUCCEEDED', output_text:'PRIVATE'};
const writer = {id:'r:b', run_id:'r', task_id:'b', role:'writer', provider:'openai',
  sandbox:'workspace-write', status:'AWAITING_APPROVAL', depends_on:['a'], verify_cmd:'pytest -q'};
const run = {id:'r', simulate:true, simulated_planner:team[0], plan_summary:'Dry run', status:'AWAITING_APPROVAL',
  steps:[source, writer, {...source, role:'foreign', run_id:'elsewhere'}], timeline:[]};
const snapshot = (...events) => project(run, team, events);
const event = (kind, payload) => ({kind, payload, run_id:'r', step_id:writer.id});
const state = (...events) => snapshot(...events).members.at(-1).state;
assert.deepEqual(snapshot().members.map(a => a.state), ['SUCCEEDED','SUCCEEDED','APPROVAL']);
assert.ok(!JSON.stringify(snapshot()).includes('PRIVATE'));
let last = transitions(snapshot());
run.status = 'RUNNING';
writer.status = 'RUNNING';
assert.equal(state(), 'RUNNING');
assert.deepEqual(transitions(snapshot(), last).effects, []); // A dependency alone is insufficient.
run.timeline.push(event('step_dispatched'));
last = transitions(snapshot(), last);
assert.deepEqual(last.effects, [{kind:'handoff', from:'research', to:'writer'}]);
assert.equal(snapshot().members.at(-1).dependencies[0].report, true);
assert.deepEqual(transitions(snapshot(), last).effects, []);
assert.deepEqual(transitions(snapshot()).effects, []); // Re-entry and reconnect baseline.
source.sandbox = 'workspace-write';
assert.equal(snapshot().members.at(-1).dependencies[0].report, false);

const editing = event('item_event', {event_type:'item.started', item_type:'file_change', text:'PRIVATE'});
assert.equal(state(editing), 'CODING');
assert.equal(state({...editing, run_id:'other'}), 'RUNNING');
assert.equal(state(editing, event('item_event', {event_type:'item.completed', item_type:'file_change'})), 'RUNNING');
assert.equal(state(event('step_update', {tool_name:'view_file', state:'RUNNING'})), 'READING');
assert.ok(!JSON.stringify(snapshot(editing)).includes('PRIVATE'));
writer.status = 'VERIFICATION_GATE';
run.status = 'AWAITING_VERIFICATION';
run.verification = {step_id:writer.id};
assert.equal(state(), 'VERIFY_APPROVAL');
run.status = 'RUNNING';
assert.equal(state(event('verification_approved')), 'VERIFYING');
writer.status = 'PAUSED_QUOTA';
assert.equal(state(), 'PAUSED_QUOTA');
writer.status = run.status = 'FAILED';
assert.equal(state(event('step_failed', {denied_actions:['command']})), 'DENIED');
assert.equal(state(event('step_failed', {error:'Verification environment/setup error (exit 127)'})), 'SETUP_ERROR');
assert.equal(state(event('step_failed', {error:'Ordinary failure'})), 'FAILED');
writer.status = run.status = 'SUCCEEDED';
assert.deepEqual(transitions(snapshot(), last).effects, [{kind:'done', to:'writer'}]);

const gemini = {pool_name:'Gemini Models'}, claude = {pool_name:'Claude and GPT models'};
const report = {provider:'antigravity', ok:true, buckets:[gemini,claude]};
assert.deepEqual(quotaFor(report, 'gemini-4-neon'), [gemini]);
assert.deepEqual(quotaFor(report, 'claude-opus-5-5'), [claude]);
assert.deepEqual(quotaFor({...report, ok:false}, 'claude-opus-5-5'), []);
for (const state of ['IDLE','PLANNING','VERIFY_APPROVAL','VERIFYING','PAUSED_QUOTA','RUNNING']) {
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

import {atMilestone, milestones, taskStats} from '../ui/assets/office/history.js';

const when = n => new Date(1700000000000 + n * 1000).toISOString();
const recorded = {...run, require_approval:true, created_at:when(0), updated_at:when(10),
  steps:[{...source,sandbox:'read-only'}, {...writer,base_effort:'low',
    token_usage:{input_tokens:100, cache_read_tokens:50, total_tokens:120, raw:'PRIVATE'}}]};
const log = milestones(recorded, [
  {kind:'plan_generated',created_at:when(1)},
  {kind:'plan_approved',created_at:when(2)},
  {kind:'step_dispatched',created_at:when(3),step_id:writer.id,effort:'low',report_context:[{task:'a',truncated:true}]},
  {kind:'verification_requested',created_at:when(4),step_id:writer.id},
  {kind:'verification_approved',created_at:when(5),step_id:writer.id},
  {kind:'verification_result',created_at:when(6),step_id:writer.id,passed:false},
  {kind:'step_dispatched',created_at:when(7),step_id:writer.id,effort:'medium'},
  {kind:'verification_result',created_at:when(8),step_id:writer.id,passed:true},
  {kind:'step_succeeded',created_at:when(9),step_id:writer.id},
]);
const replayAt = i => {
  const frame = atMilestone(recorded, log, i);
  return project(frame.snapshot, [], frame.events).members.at(-1);
};
assert.equal(replayAt(1).state,'APPROVAL');
assert.equal(replayAt(4).state,'VERIFY_APPROVAL');
assert.equal(replayAt(4).dependencies[0].recorded,true);
assert.equal(replayAt(4).dependencies[0].truncated,true);
assert.equal(replayAt(7).step.effort,'medium');
assert.equal(replayAt(10).state,'SUCCEEDED');
assert.ok(!JSON.stringify(replayAt(10)).includes('PRIVATE'));
assert.equal(replayAt(3).step.effort,'low');
assert.equal(recorded.steps.at(-1).status,'SUCCEEDED');
const stats = taskStats(replayAt(10).tasks,log,false,Date.parse(when(10)));
assert.deepEqual([stats.elapsed,stats.retries,stats.checks,stats.failed,stats.hit],[4000,1,2,1,'50.0%']);

const followupStats = taskStats([writer],[
  {step_id:writer.id,kind:'step_dispatched',created_at:when(1)},
  {step_id:writer.id,kind:'step_dispatched',created_at:when(3),followup:true},
  {step_id:writer.id,kind:'step_succeeded',created_at:when(5)}
],false,Date.parse(when(6)));
assert.deepEqual([followupStats.elapsed,followupStats.retries],[4000,0]);

// Character settings accept data only. There is no scripting or HTML in pose sequences.
globalThis.document = {createElement: () => ({})};
const {dress, idlePose} = await import('../ui/assets/office/appearance.js');
const art = dress({id:'worker',member:team[1],state:'IDLE'},1,[0,0,0],
  {name:'  れい ✨  ',idle:'custom',tempo:'500',frames:['approval_wave','unknown','idle_coffee']});
assert.equal(art.name,'れい ✨');
assert.deepEqual([0,0.6,1].map(t=>idlePose(art.prefs,t)),['approval_wave','idle_coffee','approval_wave']);
assert.equal(dress({id:'worker',member:team[1]},1,[0,0,0],
  {frames:Array(15).fill('reading')}).prefs.frames.length,12);

// Reversing speaker order and forcing read-only must preserve both identities.
const speakers = project({id:'chat',steps:[],team:[
  {role:'writer',sandbox:'read-only',character_slot:{group:'writer',index:1,count:1}},
  {role:'planner',sandbox:'read-only',character_slot:{group:'planner',index:0,count:1}}
]}).members;
assert.deepEqual(speakers.map((a,i)=>dress(a,i,[0,0,0]).name),['Devon','Ada']);
assert.ok(speakers.every(a=>a.member.sandbox==='read-only' && !a.member.planner));

const withFollowup = project({...run,timeline:[
  {kind:'step_dispatched', step_id:writer.id,report_context:[{task:'a',truncated:true}]},
  {kind:'step_dispatched', step_id:writer.id,report_context:[],followup:true}
]});
assert.ok(withFollowup.members.find(m=>m.id==='writer').dependencies[0].truncated);

const blockedReview = {...run, status:'BLOCKED', steps:[
  {...source, status:'BLOCKED'}, {...writer, status:'QUEUED'}
]};
const stopped = project(blockedReview, [], [event('step_retry', {})]);
assert.equal(stopped.members.find(m => m.id==='research').state,'BLOCKED');
assert.equal(stopped.members.find(m => m.id==='writer').state,'HELD');
assert.equal(stopped.members.find(m => m.id==='writer').recent[0].label,'step retry');
assert.ok(!JSON.stringify(stopped).includes('PRIVATE'));
