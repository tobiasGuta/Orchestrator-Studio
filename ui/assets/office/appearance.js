import {presets} from './sprites.js';
import {PAL} from './palette.js';

const colors = {
  Violet:['purpLt','purpMid','purpHi','purpDk'],
  Copper:['terra','terraDk','terraLt','terraSh'],
  Pine:['greenMid','greenDk','greenLt','greenSh'],
  Ocean:['blue','navyLt','cyan','navyDk'],
  Chestnut:['woodMid','woodDk','woodLt','woodSh'],
  Honey:['amber','orange','gold','amberDk'],
};
export const options = {
  preset: Object.fromEntries(presets.map(p => [p.id, p.name])),
  hair: Object.fromEntries(Object.keys(colors).map(c => [c,c])),
  shirt: Object.fromEntries(Object.keys(colors).map(c => [c,c])),
  accessory:{none:'None', glasses:'Glasses', headphones:'Headphones', both:'Glasses and headphones'},
  station:{engineering:'Engineering · left', research:'Engineering · right', qa:'QA desk'},
};

function clean(values) {
  const result = {name:typeof values?.name === 'string' ? values.name.trim().slice(0,24) : ''};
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

export function dress({id, member, state}, index, counts) {
  let prefs = {};
  try { prefs = clean(JSON.parse(localStorage.getItem(storageKey(id)))); } catch { /* Local storage disabled. */ }
  const home = member.planner ? 'board' : member.reviewer ? 'qa' :
    member.sandbox === 'workspace-write' ? 'engineering' : 'research';
  const base = member.planner ? 0 : home === 'engineering' ? 1 : 2;
  const count = ++counts[base];
  const preset = presets.find(p => p.id === prefs.preset) || presets[base];
  const extraNames = ['Mira','Kai','Piper','Remy','Lee','Jo','Nico','Bea','Max','Cleo'];
  const name = prefs.name || (count === 1 ? presets[base].name : extraNames[index] || 'Agent '+(index+1));
  const art = {...preset, preset:preset.id, id, name, home, station:prefs.station, state, prefs,
    resting:['IDLE','SUCCEEDED','FAILED','CANCELLED'].includes(state)};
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
  // The embedded font is Latin. Keep arbitrary names intact in the accessible roster.
  art.tag = name.normalize('NFKD').toUpperCase().replace(/[^A-Z0-9 .!-]/g,'').trim().slice(0,8) || 'P'+(index+1);
  return art;
}
