import {project, previewTeam, transitions, labels} from './adapter.js';
import {capacity} from './layout.js';
import {dress, options, save} from './appearance.js';
import * as scene from './renderer.js';
import {sound, playSfx} from './sound.js';
import {inspect, notice, tone, safe} from './inspector.js';

const reduced = matchMedia('(prefers-reduced-motion: reduce)');
const settings = {motion:!reduced.matches, weather:'day', labels:true, sound:false, crt:false};
let selected, page = 0, view, previous, looks, pageLooks, run, reports, stale;
let resizeFrame;
const size = new ResizeObserver(() => {
  cancelAnimationFrame(resizeFrame);
  resizeFrame = requestAnimationFrame(() => { if (view && !document.hidden) scene.resize(); });
});

export function runs(history, active) {
  const selector = $('officeRun');
  const list = active && !history.some(r => r.id === active.id) ? [active, ...history] : history;
  const choices = list.map(r => [safe(runTitle(r))+' · '+r.id,r.id]);
  if (!active) choices.unshift(['No run selected','']);
  replaceChoices(selector, choices);
  selector.value = active?.id || '';
  if (!active) selector.options[0].disabled = true;
}

function replaceChoices(select, choices) {
  const key = JSON.stringify(choices);
  if (select.dataset.key === key) return;
  select.replaceChildren(...choices.map(([title,value]) => new Option(title,value)));
  select.dataset.key = key;
}

function select(id) {
  if (!pageLooks.some(a => a.id === id)) return;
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
  scene.paint(pageLooks, selected, {...settings, motion:settings.motion && !stale}, effects, reset);
  roster();
  inspect(view.members.find(m=>m.id===selected), pageLooks.find(a=>a.id===selected), run, view, reports);
}

export function update(active, events, quotas, config, profile, details, offline) {
  if (document.hidden) return;
  const changedRun = !view || view.id !== active?.id;
  const reset = changedRun || stale !== offline;
  stale = offline;
  reports = quotas;
  run = active;
  const key = config?.profiles[profile] ? profile : config?.default_profile;
  view = project(run, previewTeam(config,key), events, details);
  if (changedRun) {
    page = 0;
    editor.close();
    selected = view.members.find(m => ['PAUSED_QUOTA','REPLAN_REQUESTED','REVISED','RUNNING','REVIEWING','REPLANNING'].includes(m.state))?.id;
    if (!selected) selected = view.members.find(m => m.received.length)?.id;
  }
  if (page*capacity >= view.members.length) page = 0;
  previous = transitions(view, reset || stale ? null : previous);
  $('officeStale').hidden = !stale;
  $('officeStale').textContent = 'Connection interrupted. Displayed information may be stale.';
  $('officeMonitor').lastChild.textContent = run ? ' Run monitor' : ' New run';
  $('officeProfile').textContent = safe(run?.profile_name || (!run && config?.profiles[key]?.name) || 'Legacy')+
    ' · '+view.members.length+' roles';
  const status = $('officeStatus');
  status.dataset.status = view.status || 'NONE';
  status.innerHTML = run ? '<b>'+(run.simulate ? 'Dry run' : 'Live')+'</b> '+esc(human(view.status))+
    (view.revision ? ' · v'+esc(view.revision) : '') : '<b>Idle</b> No active run';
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

for (const name of ['sound','motion','labels','crt']) {
  $('office'+name[0].toUpperCase()+name.slice(1)).onclick = () => set(name,!settings[name]);
}
$('officeWeather').onchange = e => { settings.weather = e.target.value; render(); };
$('officeFloor').onchange = e => { page = Number(e.target.value); render([],true); };
$('officeCanvas').onclick = e => select(scene.hit(e.clientX,e.clientY,true));
$('officeCanvas').onpointermove = e => {
  const id = scene.hit(e.clientX,e.clientY);
  const actor = pageLooks.find(a => a.id === id);
  e.target.title = actor ? actor.name+' · '+labels[actor.state] : '';
  e.target.style.cursor = actor ? 'pointer' : 'default';
};

const form = $('costume'), editor = $('officeEditor');
for (const [k,choices] of Object.entries(options)) {
  form.elements[k].add(new Option('Default',''));
  for (const [value,name] of Object.entries(choices)) form.elements[k].add(new Option(name,value));
}
$('customize').onclick = () => {
  const look = looks.find(a=>a.id===selected);
  form.dataset.role = selected;
  $('cosmeticRole').textContent = 'Role · '+selected;
  form.elements.name.placeholder = look.name;
  for (const key of ['name', ...Object.keys(options)]) form.elements[key].value = look.prefs[key] || '';
  editor.showModal();
};
function apply(values) {
  try { save(form.dataset.role, values); }
  catch { alert('Browser storage is unavailable. Character changes could not be saved.'); return; }
  editor.close();
  render();
}
$('resetCostume').onclick = () => apply(null);
$('cancelCostume').onclick = () => editor.close();
form.onsubmit = e => { e.preventDefault(); apply(Object.fromEntries(new FormData(form))); };

function visibility() {
  previous = null;
  if (document.hidden) { scene.stop(); cancelAnimationFrame(resizeFrame); }
  else syncOffice();
}
function motion() { set('motion', !reduced.matches); }
export function show() {
  document.addEventListener('visibilitychange', visibility);
  reduced.addEventListener('change', motion);
  size.observe($('floorSpace'));
  if (reduced.matches) settings.motion = false;
  $('officeMotion').setAttribute('aria-pressed',String(settings.motion));
}

export function hide() {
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
