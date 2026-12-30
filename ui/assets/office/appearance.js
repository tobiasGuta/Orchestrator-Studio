import {presets, previewPose} from './sprites.js';
import {PAL} from './palette.js';

const colors = {
  Violet:['purpLt','purpMid','purpHi','purpDk'],
  Copper:['terra','terraDk','terraLt','terraSh'],
  Pine:['greenMid','greenDk','greenLt','greenSh'],
  Ocean:['blue','navyLt','cyan','navyDk'],
  Chestnut:['woodMid','woodDk','woodLt','woodSh'],
  Honey:['amber','orange','gold','amberDk'],
};
export const poses = {
  down_idle:'Stand', approval_wave:'Wave', idle_coffee:'Coffee', idle_stretch:'Stretch',
  idle_phone:'Phone', reading:'Read', idle_special:'Signature', down_idle_blink:'Blink',
  right_idle:'Turn right', up_idle:'Turn around', down_walk1:'Step left', down_walk2:'Step right'
};
export const options = {
  pace:{slow:'Stroll', normal:'Walk', fast:'Hustle'},
  celebrate:{jump:'Jump', confetti:'Confetti', quiet:'None'},
  idle:{...poses, custom:'Build a loop…'},
  tempo:{200:'0.2 s',500:'0.5 s',1000:'1 s',2000:'2 s'},
  preset: Object.fromEntries(presets.map(p => [p.id, p.name])),
  hair: Object.fromEntries(Object.keys(colors).map(c => [c,c])),
  shirt: Object.fromEntries(Object.keys(colors).map(c => [c,c])),
  accessory:{none:'None', glasses:'Glasses', headphones:'Headphones', both:'Glasses and headphones'},
  station:{engineering:'Engineering · left', research:'Engineering · right', qa:'QA desk'},
};

function clean(values) {
  const result = {name:typeof values?.name === 'string' ? Array.from(values.name.trim()).slice(0,64).join('') : ''};
  if (Array.isArray(values?.frames))
    result.frames = values.frames.filter(x => typeof x === 'string' && Object.hasOwn(poses,x)).slice(0,12);
  for (const [k,choices] of Object.entries(options)) {
    if (typeof values?.[k] === 'string' && Object.hasOwn(choices,values[k])) result[k] = values[k];
  }
  return result;
}

const storageKey = id => 'studio.office.appearance.' + id;

export function save(id, values) {
  if (values) localStorage.setItem(storageKey(id), JSON.stringify(clean(values)));
  else localStorage.removeItem(storageKey(id));
}

export function dress({id, member, state}, index, counts, draft) {
  let prefs = {};
  try { prefs = clean(JSON.parse(localStorage.getItem(storageKey(id)))); } catch { /* Local storage disabled. */ }
  if (draft) prefs = clean(draft);
  const home = member.planner ? 'board' : member.reviewer ? 'qa' :
    member.sandbox === 'workspace-write' ? 'engineering' : 'research';
  const slot = member.characterSlot;
  const base = slot ? {planner:0,writer:1,reader:2}[slot.group] :
    member.planner ? 0 : home === 'engineering' ? 1 : 2;
  const count = slot?.count ?? ++counts[base];
  index = slot?.index ?? index;
  const preset = presets.find(p => p.id === prefs.preset) || presets[base];
  const extraNames = ['Mira','Kai','Piper','Remy','Lee','Jo','Nico','Bea','Max','Cleo'];
  const name = prefs.name || (count === 1 ? presets[base].name : extraNames[index] || 'Agent '+(index+1));
  const art = {...preset, index, count, preset:preset.id, id, name, home, station:prefs.station, state, prefs,
    resting:['IDLE','SUCCEEDED','FAILED','BLOCKED','CANCELLED','DENIED','SETUP_ERROR'].includes(state)};
  if (prefs.accessory) {
    art.hasGlasses = ['both','glasses'].includes(prefs.accessory);
    art.hasHeadphones = ['both','headphones'].includes(prefs.accessory);
  }
  for (const part of ['hair','shirt']) {
    const tone = prefs[part] || (count > 1 && !prefs.preset && Object.keys(colors)[(index + 1) % 6]);
    if (!tone) continue;
    const [main,shade,highlight,outline] = colors[tone].map(k => PAL[k]);
    art[part] = main;
    art[part+'Sh'] = shade;
    art[part+'Hi'] = highlight;
    art[part+'Out'] = outline;
    if (part === 'shirt') art.accent = highlight;
  }
  // Use a compact tag on the floor and the full display name in the roster.
  art.tag = Array.from(name).slice(0,8).join('');
  art.useBitmap = /^[A-Za-z0-9 .!-]+$/.test(art.tag);
  return art;
}

export function idlePose(prefs, seconds) {
  const frames = prefs.frames;
  if (prefs.idle !== 'custom') return prefs.idle;
  return frames?.length ? frames[Math.floor(seconds*1000 / Number(prefs.tempo || 500)) % frames.length] : 'down_idle';
}

export function setupEditor(getAgent, redraw) {
  const form = $('costume'), dialog = $('officeEditor');
  let frames, agent, original, timer, start;
  for (const [k,choices] of Object.entries(options)) {
    form.elements[k].add(new Option(k === 'idle' ? 'Automatic' : 'Default',''));
    for (const [value,name] of Object.entries(choices)) form.elements[k].add(new Option(name,value));
  }
  for (const [value,label] of Object.entries(poses)) $('addPose').add(new Option(label,value));
  const values = () => ({...Object.fromEntries(new FormData(form)), frames});
  function preview() {
    clearTimeout(timer);
    if (!dialog.open) return;
    const data = values(), look = dress(agent,original.index,Array(3).fill(original.count-1),data);
    $('poseName').textContent = look.name;
    $('poseSequence').hidden = data.idle !== 'custom';
    const pose = idlePose(look.prefs, (performance.now()-start)/1000) || 'down_idle';
    previewPose($('poseCanvas'), look, pose);
    if (data.idle === 'custom' && frames.length && $('officeMotion').getAttribute('aria-pressed') === 'true')
      timer = setTimeout(preview, Number(data.tempo || 500));
  }
  function sequence() {
    start = performance.now();
    $('poseSteps').replaceChildren(...frames.map((key,i) => {
      const b = document.createElement('button');
      b.type = 'button';
      b.textContent = (i+1)+' '+poses[key]+' ×';
      b.title = 'Remove pose';
      b.onclick = () => { frames.splice(i,1); sequence(); };
      return b;
    }));
    $('appendPose').disabled = frames.length >= 12;
    preview();
  }
  $('appendPose').onclick = () => { frames.push($('addPose').value); sequence(); };
  form.oninput = preview;
  dialog.onclose = () => clearTimeout(timer);
  $('customize').onclick = () => {
    const selected = getAgent();
    if (!selected) return;
    agent = selected.agent;
    const look = selected.look;
    original = look;
    frames = [...(look.prefs.frames || [])];
    $('cosmeticRole').textContent = 'Role · '+agent.id;
    form.elements.name.placeholder = look.name;
    for (const key of ['name', ...Object.keys(options)]) form.elements[key].value = look.prefs[key] || '';
    dialog.showModal();
    sequence();
  };
  function apply(data) {
    try { save(agent.id, data); }
    catch { alert('Browser storage is unavailable. Character changes could not be saved.'); return; }
    dialog.close();
    redraw();
  }
  $('resetCostume').onclick = () => apply(null);
  $('cancelCostume').onclick = () => dialog.close();
  form.onsubmit = e => {
    e.preventDefault();
    if (form.elements.idle.value === 'custom' && !frames.length) return alert('Add a pose to your loop.');
    apply(values());
  };
}
