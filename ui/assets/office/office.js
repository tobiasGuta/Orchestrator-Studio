import {project, previewTeam, transitions, labels, human} from './adapter.js';
import {capacity} from './layout.js';
import {dress, setupEditor} from './appearance.js';
import * as scene from './renderer.js';
import {sound, playSfx} from './sound.js';
import {inspect, notice, tone, safe} from './inspector.js';

import {atMilestone, milestones} from './history.js';
import {rooms, selectRoom, signal, speech, tickClocks} from './rooms.js';
import {compose} from './compose.js';

const reduced = matchMedia('(prefers-reduced-motion: reduce)');
const settings = {bubbles:true, motion:!reduced.matches, weather:'day', labels:true, sound:false, crt:false};
let selected, page = 0, view, previous, looks, pageLooks, run, reports, stale;
let resizeFrame, clock, replay, playback, replayRequest = 0;
const editor = $('officeEditor');
function switchRun(id) {
  $('officeRun').value = id;
  $('officeRun').dispatchEvent(new Event('change'));
}
function chooseMode(mode) {
  selectRoom(mode);
  render();
}
for (const button of document.querySelectorAll('[data-room]'))
  button.onclick = () => chooseMode(button.dataset.room);

const size = new ResizeObserver(() => {
  cancelAnimationFrame(resizeFrame);
  resizeFrame = requestAnimationFrame(() => { if (view && !document.hidden) scene.resize(); });
});

export function runs(history, active) {
  const selector = $('officeRun');
  const list = active && !history.some(r => r.id === active.id) ? [active, ...history] : history;
  const choices = list.map(r => [safe(r.display_name || r.profile_name || 'Run')+' · '+r.id,r.id]);
  choices.unshift(['Saved team · idle preview','']);
  replaceChoices(selector, choices);
  selector.value = active?.id || '';
}

function replaceChoices(select, choices) {
  const key = JSON.stringify(choices);
  if (select.dataset.key === key) return;
  select.replaceChildren(...choices.map(([title,value]) => new Option(title,value)));
  select.dataset.key = key;
}

function select(id) {
  const index = looks.findIndex(a=>a.id===id);
  if (index === -1) return;
  page = Math.floor(index/capacity);
  selected = id;
  playSfx('click');
  render();
  if (matchMedia('(max-width: 1199px)').matches) $('inspector').focus();
}

function roster() {
  const box = $('officeRoster');
  const key = JSON.stringify(pageLooks.map(a=>a.id));
  if (box.dataset.key !== key) {
    box.replaceChildren(...pageLooks.map(a => {
      const button = document.createElement('button');
      button.dataset.role = a.id;
      button.innerHTML = '<canvas aria-hidden="true" width="16" height="16"></canvas><span><b></b><small></small></span>';
      button.onclick = () => select(a.id);
      return button;
    }));
    box.dataset.key = key;
  }
  pageLooks.forEach((a,i) => {
    const button = box.children[i];
    const member = view.members.find(m => m.id === a.id).member;
    button.setAttribute('aria-pressed', String(a.id === selected));
    button.dataset.state = a.state;
    button.title = safe(member.role_name)+' · '+a.id;
    button.setAttribute('aria-label', a.name+' · '+button.title+' · '+labels[a.state]);
    button.querySelector('b').textContent = a.name;
    const label = button.querySelector('small');
    label.className = tone(a.state);
    label.textContent = labels[a.state];
    scene.portrait(button.firstChild, a.id);
  });
}

function render(effects = [], reset = false) {
  if (!view || document.hidden) return;
  const counts = [0,0,0];
  looks = view.members.map((a,i) => dress(a,i,counts));
  // Sort after assigning stable defaults, so a plan change never renames a role.
  if (looks.length > capacity) {
    const assigned = new Set(view.members.filter(m=>m.tasks.length || m.member.planner).map(m=>m.id));
    looks.sort((a,b)=>Number(assigned.has(b.id)) - Number(assigned.has(a.id)));
  }
  pageLooks = looks.slice(page*capacity, (page+1)*capacity);
  if (!pageLooks.some(a => a.id === selected)) selected = pageLooks[0]?.id;
  const floor = $('officeFloor');
  floor.hidden = looks.length <= capacity;
  if (!floor.hidden) {
    const pages = Math.ceil(looks.length / capacity);
    replaceChoices(floor, Array.from({length:pages},(_,i)=>['Floor '+(i+1)+' of '+pages, i]));
    floor.value = page;
  }
  for (const a of pageLooks) a.speech = speech(view.members.find(m=>m.id===a.id),view);
  const tasks = view.members.flatMap(m=>m.tasks).filter(t=>t.task_id!=='plan');
  const lights = ['antigravity','openai'].map(key=>signal(reports[key]));
  scene.paint(pageLooks, selected, {...settings, tasks, lights, motion:settings.motion && !stale}, effects, reset);
  rooms({run,view,looks,reports,select,switchRun,openComposer,stale});
  roster();
  inspect(view.members.find(m=>m.id===selected), pageLooks.find(a=>a.id===selected), run, view, reports);
  tickClocks(Date.parse(run?.clock) || Date.now());
  $('agentNotes').hidden = !!replay;
  showReply();
}

function showReply() {
  const button = $('officeReplies'), quote = $('officeQuote');
  button.hidden = !!replay || !run || !(run.discussion || run.steps.some(s=>s.mail?.length));
  const enabled = !button.hidden && button.getAttribute('aria-pressed')==='true';
  quote.hidden = !enabled;
  quote.textContent = '';
  if (!enabled) return;
  const responses = run.steps.filter(s=>s.role===selected).flatMap(s=>run.discussion
    ? (s.status==='SUCCEEDED' ? [s.output_text] : []) : (s.mail||[]).map(m=>m.reply));
  const latest = responses.filter(Boolean).at(-1);
  const name = looks.find(a=>a.id===selected)?.name || selected;
  const value = latest ? safe(visibleDiffText(latest)) : 'No reply yet';
  quote.textContent = (run.simulate?'Simulation · ':'')+name+' · '+value.slice(0,200)+(value.length>200?'…':'');
}
$('officeReplies').onclick = function() {
  this.setAttribute('aria-pressed',String(this.getAttribute('aria-pressed')!=='true'));
  showReply();
};

export function update(active, events, quotas, config, profile, offline) {
  if (document.hidden) return;
  if (replay && replay.run.id !== active?.id) endReplay(false);
  if (replay && offline) pauseReplay();
  if (replay) {
    const frame = atMilestone(replay.run,replay.history,replay.index);
    active = frame.snapshot;
    events = frame.events;
  }
  const changedRun = !view || view.id !== active?.id;
  const reset = changedRun || stale !== offline || !!replay?.seek;
  if (replay) replay.seek = false;
  stale = offline;
  reports = quotas;
  openComposer.refreshBudget();
  run = active;
  const key = config?.profiles[profile] ? profile : config?.default_profile;
  view = project(run, previewTeam(config,key), events);
  if (changedRun) {
    $('officeReplies').setAttribute('aria-pressed','false');
    page = 0;
    editor.close();
    $('officeLibrary').close();
    $('officeCompose').close();
    selectRoom(run?.discussion ? 'links' : 'tasks');
    selected = view.members.find(m => ['DENIED','SETUP_ERROR','BLOCKED','FAILED','VERIFY_APPROVAL','PAUSED_QUOTA','RUNNING','REVIEWING','PLANNING'].includes(m.state))?.id;
    if (!selected) selected = view.members.find(m => m.dependencies.length)?.id;
  }
  if (page*capacity >= view.members.length) page = 0;
  previous = transitions(view, reset || stale ? null : previous);
  $('officeReplay').hidden = !!replay || !['SUCCEEDED','FAILED','BLOCKED'].includes(run?.status);
  $('officeReplay').disabled = stale;
  $('officeAsk').hidden = !!replay || !run?.team?.length;
  $('officeReplan').hidden = $('officeAsk').hidden || !!run?.discussion;
  $('officeMemory').hidden = $('officeAsk').hidden;
  $('officeMemory').disabled = $('officeAsk').disabled = $('officeReplan').disabled = stale;
  $('officeStale').hidden = !stale;
  $('officeStale').textContent = 'Connection interrupted. Displayed information may be stale.';
  $('officeMonitor').lastChild.textContent = run ? ' Run monitor' : ' New run';
  $('officeProfile').textContent = safe(run?.profile_name || (!run && config?.profiles[key]?.name) || 'Legacy')+
    ' · '+view.members.length+' roles';
  const status = $('officeStatus');
  status.dataset.status = view.status || 'NONE';
  status.innerHTML = replay ? '<b>Replay</b> '+esc(human(view.status)) : run ? '<b>'+(run.simulate ? 'Dry run' : 'Live')+'</b> '+esc(human(view.status)) : '<b>Idle</b> No active run';
  notice(view, run);
  render(previous.effects, reset);
}

function set(name,value) {
  settings[name] = value;
  const button = $('office'+name[0].toUpperCase()+name.slice(1));
  button.setAttribute('aria-pressed',String(value));
  if (name === 'crt') $('floorSpace').classList.toggle('scanlines', value);
  if (name === 'sound') sound(value);
  render();
}

for (const name of ['sound','motion','labels','crt','bubbles']) {
  $('office'+name[0].toUpperCase()+name.slice(1)).onclick = () => set(name,!settings[name]);
}
$('officeWeather').onchange = e => { settings.weather = e.target.value; render(); };
$('officeFloor').onchange = e => { page = Number(e.target.value); render([],true); };
$('officeCanvas').onclick = e => {
  const agent = scene.hit(e.clientX,e.clientY,true);
  if (agent) return select(agent);
  const mode = scene.roomAt(e.clientX,e.clientY);
  if (mode) chooseMode(mode);
};
$('officeCanvas').onpointermove = e => {
  const id = scene.hit(e.clientX,e.clientY);
  const room = scene.roomAt(e.clientX,e.clientY);
  const actor = pageLooks?.find(a => a.id === id);
  e.target.title = actor ? actor.name+' · '+labels[actor.state] : room ? 'Open '+room : '';
  e.target.style.cursor = actor || room ? 'pointer' : 'default';
};

setupEditor(()=>{
  const agent = view?.members.find(m=>m.id===selected);
  return agent && {agent, look:looks.find(a=>a.id===selected)};
},()=>render());
const openComposer = compose(()=>({run,selected,looks,reports}), async next=>{
  upsertRunSummary(next);
  await selectRun(next.id);
});

function pauseReplay() {
  clearTimeout(playback);
  playback = null;
  $('replayPlay').textContent = 'Play';
}
function endReplay(restore=true) {
  replayRequest++;
  pauseReplay();
  replay = null;
  previous = null;
  $('replayBar').hidden = true;
  if (restore) syncOffice();
}
function position(index,seek=false) {
  replay.index = index;
  replay.seek = seek;
  const event = replay.history[index];
  $('replaySeek').value = index;
  $('replayCaption').textContent = (index+1)+' / '+replay.history.length+' · '+new Date(event.created_at).toLocaleTimeString()+
    ' · '+human(event.kind)+(event.step_id?' · '+event.step_id.split(':').at(-1):'')+' · pauses compressed';
  syncOffice();
}
function play() {
  pauseReplay();
  if (!replay || stale || document.hidden) return;
  if (replay.index>=replay.history.length-1) position(0,true);
  $('replayPlay').textContent = 'Pause';
  const a = Date.parse(replay.history[replay.index].created_at);
  const b = Date.parse(replay.history[replay.index+1].created_at);
  playback = setTimeout(()=>{
    position(replay.index+1);
    if (replay.index>=replay.history.length-1) pauseReplay();
    else play();
  },Math.max(850,Math.min(3000,b-a))/Number($('replaySpeed').value));
}
$('officeReplay').onclick = async () => {
  const source = run, ticket = ++replayRequest;
  try {
    const {history} = await api('/api/runs/'+encodeURIComponent(source.id)+'/office');
    if (ticket !== replayRequest || source.id !== run?.id || !inOffice()) return;
    replay = {run:source, history:milestones(source,history), index:0};
    $('replaySeek').max = replay.history.length-1;
    $('replayBar').hidden = false;
    position(0,true);
    if (!reduced.matches) play();
  } catch (error) { officeError(error); }
};
$('replayPlay').onclick = () => playback ? pauseReplay() : play();
$('replayEnd').onclick = () => endReplay();
$('replaySeek').oninput = e => { pauseReplay(); position(Number(e.target.value),true); };
$('replaySpeed').onchange = () => { if (playback) play(); };

function visibility() {
  previous = null;
  if (document.hidden) { pauseReplay(); scene.stop(); cancelAnimationFrame(resizeFrame); }
  else syncOffice();
}
function motion() { set('motion', !reduced.matches); }
export function show() {
  clearInterval(clock);
  clock = setInterval(()=>{ if (!document.hidden && !stale && !replay) tickClocks(); },1000);
  document.addEventListener('visibilitychange', visibility);
  reduced.addEventListener('change', motion);
  size.observe($('floorSpace'));
  if (reduced.matches) settings.motion = false;
  $('officeMotion').setAttribute('aria-pressed',String(settings.motion));
}

export function hide() {
  clearInterval(clock);
  endReplay(false);
  editor.close();
  $('officeLibrary').close();
  $('officeCompose').close();
  document.removeEventListener('visibilitychange', visibility);
  reduced.removeEventListener('change', motion);
  size.disconnect();
  cancelAnimationFrame(resizeFrame);
  scene.stop();
  if (settings.sound) {
    settings.sound = false;
    $('officeSound').setAttribute('aria-pressed','false');
    sound(false);
  }
  view = run = previous = looks = pageLooks = reports = null;
}
