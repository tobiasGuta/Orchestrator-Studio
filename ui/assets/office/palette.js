// Adapted from the supplied AgentHQ pixel office.
const PAL = {
  ink:      '#141020', // Deepest outline / grounding shadow
  void:     '#1d172b', // Night deepest plum-indigo
  plumDk:   '#2e2236', // Wall shadow / dark metal
  plum:     '#433852', // Wall mid / chair / metal
  slate:    '#685b75', // Wall trim / mid-light metal
  stone:    '#a69588', // Warm concrete / light metal
  cream:    '#f0dab1', // Warm parchment / cafe light
  white:    '#fff7e4', // Warm specular white

  // 5-step Hue-Shifted Wood Ramp (cool burgundy shadow -> warm honey highlight)
  woodSh:   '#3b1d28',
  woodDk:   '#5c3138',
  woodMid:  '#8a5244',
  woodLt:   '#b87f5a',
  woodHi:   '#e0b484',

  // Cafe Tile & Terracotta / Crimson 5-step Ramp
  tileDk:   '#c7a987',
  tileLt:   '#e8d5b7',
  terraSh:  '#4a1932',
  terraDk:  '#7a3045',
  terra:    '#b33831',
  terraLt:  '#ea4f36',

  // 5-step Hue-Shifted Green Ramp (cool teal shadow -> warm yellow-green hi)
  greenSh:  '#172b33',
  greenDk:  '#1e463a',
  greenMid: '#239063',
  greenLt:  '#44c778',
  greenHi:  '#a8e870',

  // 6-step Indigo / Blue / Cyan Ramp
  navyDk:   '#1b1f3b',
  navy:     '#28315c',
  navyLt:   '#3a4a82',
  blue:     '#4d65b4',
  sky:      '#4d9be6',
  cyan:     '#8fd3ff',

  // 5-step Purple + Pink/Magenta Accent Ramp
  purpSh:   '#24132b',
  purpDk:   '#45224d',
  purpMid:  '#6b3e75',
  purpLt:   '#9b6bb8',
  purpHi:   '#cfa6e6',
  pink:     '#f68181',
  magenta:  '#c94c7a',

  // 4-step Warm Amber / Gold Ramp
  amberDk:  '#a24b2a',
  orange:   '#e66e33',
  amber:    '#f79617',
  gold:     '#fbff86',

  // Hue-Shifted Skin Ramps (with warm-rosy selective outlines)
  skinLt:    '#f4c7a4',
  skinLtSh:  '#d99a7c',
  skinLtOut: '#9e5d52',
  skinMd:    '#cc8962',
  skinMdSh:  '#a35d49',
  skinMdOut: '#6e373a',
};

// Build packed RGB arrays + O(1) flat RGB666 lookup table (zero Map.get per pixel!)
const PAL_KEYS = Object.keys(PAL);
const PAL_R = new Uint8Array(PAL_KEYS.length);
const PAL_G = new Uint8Array(PAL_KEYS.length);
const PAL_B = new Uint8Array(PAL_KEYS.length);
const PAL_KEY_TO_IDX = {};
// 6-bit per channel flat LUT (262,144 entries -> O(1) array indexing, verified exact!)
const RGB666_TO_IDX = new Int16Array(262144);
RGB666_TO_IDX.fill(-1);

PAL_KEYS.forEach((k, i) => {
  const hex = PAL[k];
  const r = parseInt(hex.slice(1, 3), 16);
  const g = parseInt(hex.slice(3, 5), 16);
  const b = parseInt(hex.slice(5, 7), 16);
  PAL_R[i] = r;
  PAL_G[i] = g;
  PAL_B[i] = b;
  PAL_KEY_TO_IDX[k] = i;
  const k666 = ((r >> 2) << 12) | ((g >> 2) << 6) | (b >> 2);
  if (RGB666_TO_IDX[k666] !== -1) {
    console.warn('[AgentHQ] RGB666 key collision:', k, PAL_KEYS[RGB666_TO_IDX[k666]]);
  }
  RGB666_TO_IDX[k666] = i;
});

function findPalIdxExact(r, g, b) {
  const idx = RGB666_TO_IDX[((r >> 2) << 12) | ((g >> 2) << 6) | (b >> 2)];
  if (idx >= 0 && PAL_R[idx] === r && PAL_G[idx] === g && PAL_B[idx] === b) return idx;
  return -1;
}

// Explicit hue-shifted 1-step darker & 1-step warmer/brighter neighbor maps
const SHADE_DOWN_NAME = {
  ink: 'ink', void: 'ink', plumDk: 'void', plum: 'plumDk', slate: 'plum',
  stone: 'slate', cream: 'stone', white: 'cream',
  woodSh: 'void', woodDk: 'woodSh', woodMid: 'woodDk', woodLt: 'woodMid', woodHi: 'woodLt',
  tileDk: 'stone', tileLt: 'tileDk',
  terraSh: 'purpSh', terraDk: 'terraSh', terra: 'terraDk', terraLt: 'terra',
  greenSh: 'navyDk', greenDk: 'greenSh', greenMid: 'greenDk', greenLt: 'greenMid', greenHi: 'greenLt',
  navyDk: 'void', navy: 'navyDk', navyLt: 'navy', blue: 'navyLt', sky: 'blue', cyan: 'sky',
  purpSh: 'ink', purpDk: 'purpSh', purpMid: 'purpDk', purpLt: 'purpMid', purpHi: 'purpLt',
  pink: 'magenta', magenta: 'terraDk',
  amberDk: 'woodDk', orange: 'amberDk', amber: 'orange', gold: 'amber',
  skinLt: 'skinLtSh', skinLtSh: 'skinLtOut', skinLtOut: 'woodDk',
  skinMd: 'skinMdSh', skinMdSh: 'skinMdOut', skinMdOut: 'woodSh',
};

const SHADE_UP_WARM_NAME = {
  ink: 'plumDk', void: 'plumDk', plumDk: 'plum', plum: 'slate', slate: 'stone',
  stone: 'cream', cream: 'white', white: 'gold',
  woodSh: 'woodDk', woodDk: 'woodMid', woodMid: 'woodLt', woodLt: 'woodHi', woodHi: 'cream',
  tileDk: 'tileLt', tileLt: 'white',
  terraSh: 'terraDk', terraDk: 'terra', terra: 'terraLt', terraLt: 'amber',
  greenSh: 'greenDk', greenDk: 'greenMid', greenMid: 'greenLt', greenLt: 'greenHi', greenHi: 'gold',
  navyDk: 'navy', navy: 'navyLt', navyLt: 'blue', blue: 'sky', sky: 'cyan', cyan: 'white',
  purpSh: 'purpDk', purpDk: 'purpMid', purpMid: 'purpLt', purpLt: 'purpHi', purpHi: 'white',
  pink: 'cream', magenta: 'pink',
  amberDk: 'orange', orange: 'amber', amber: 'gold', gold: 'white',
  skinLt: 'white', skinLtSh: 'skinLt', skinLtOut: 'skinLtSh',
  skinMd: 'skinLt', skinMdSh: 'skinMd', skinMdOut: 'skinMdSh',
};

// Tinted monitor bounce-light ramps (strictly palette-locked!)
const SHADE_TINT_OVERRIDES = {
  2: { // Green monitor glow (Devon)
    void: 'greenSh', plumDk: 'greenSh', plum: 'greenDk', woodDk: 'greenDk',
    woodMid: 'greenMid', woodLt: 'greenLt', navyDk: 'greenSh', navy: 'greenDk',
  },
  3: { // Purple monitor glow (Ada)
    void: 'purpSh', plumDk: 'purpDk', plum: 'purpMid', woodDk: 'purpDk',
    woodMid: 'purpMid', woodLt: 'purpLt', navyDk: 'purpDk', navy: 'purpMid',
  },
  4: { // Crimson / Cyan QA monitor glow (Quinn)
    void: 'navyDk', plumDk: 'navy', plum: 'navyLt', navyDk: 'navy',
    navy: 'blue', woodDk: 'terraDk', woodMid: 'terra',
  }
};

const LUT_DOWN_1 = new Uint8Array(PAL_KEYS.length);
const LUT_DOWN_2 = new Uint8Array(PAL_KEYS.length);
const LUT_UP_WARM = new Uint8Array(PAL_KEYS.length);
const LUT_TINT = {
  1: LUT_UP_WARM,
  2: new Uint8Array(PAL_KEYS.length),
  3: new Uint8Array(PAL_KEYS.length),
  4: new Uint8Array(PAL_KEYS.length),
};

PAL_KEYS.forEach((k, i) => {
  const d1 = PAL_KEY_TO_IDX[SHADE_DOWN_NAME[k] || 'ink'];
  const d2 = PAL_KEY_TO_IDX[SHADE_DOWN_NAME[SHADE_DOWN_NAME[k] || 'ink'] || 'ink'];
  const u1 = PAL_KEY_TO_IDX[SHADE_UP_WARM_NAME[k] || k];
  LUT_DOWN_1[i] = d1;
  LUT_DOWN_2[i] = d2;
  LUT_UP_WARM[i] = u1;
  [2, 3, 4].forEach(tid => {
    const ov = SHADE_TINT_OVERRIDES[tid][k];
    LUT_TINT[tid][i] = ov ? PAL_KEY_TO_IDX[ov] : u1;
  });
});

function px(ctx, x, y, w, h, col) {
  ctx.fillStyle = col;
  ctx.fillRect(Math.floor(x), Math.floor(y), Math.floor(w), Math.floor(h));
}


export {PAL, PAL_R, PAL_G, PAL_B, LUT_DOWN_1, LUT_DOWN_2, LUT_UP_WARM, LUT_TINT, findPalIdxExact, px};
