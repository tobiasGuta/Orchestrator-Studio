// Adapted from the supplied AgentHQ pixel office.
import {PAL} from './palette.js';

// SELECTIVE-OUTLINE PER-FRAME ACCESSORY SPRITE ATLAS
function paintMatrix(ctx, ox, oy, rows, colorMap, flipX = false) {
  const w = rows[0].length;
  for (let y = 0; y < rows.length; y++) {
    const row = rows[y];
    for (let x = 0; x < row.length; x++) {
      const ch = row[x];
      if (ch === '.' || ch === ' ') continue;
      const col = colorMap[ch];
      if (!col) continue;
      const pxX = flipX ? (ox + (w - 1 - x)) : (ox + x);
      ctx.fillStyle = col;
      ctx.fillRect(pxX, oy + y, 1, 1);
    }
  }
}

const VALID_CHAR_TOKENS = new Set('.uHhLkUbBQqvSsRWEGgxTtdIJzPpOFACcK'.split(''));
const VALID_EMOTE_TOKENS = new Set('.oYRWSDGCP'.split(''));

// 16x32 Selective-Outline Character Matrices (every row strictly 16 chars, 32 rows)
// Ruler:          '0123456789ABCDEF'
const HEAD_DOWN = [
  '.....k....k.....',
  '....uQQQQQQu....',
  '...uHHhhhhHHu...',
  '..uHLLHhhHLLHu..',
  '.UuHhhhhhhhhHuU.',
  '.quHhhSSSShhHuq.',
  '.QuHSGGSSGGSHuQ.',
  '.quHSWEggEWSHuq.',
  '.BUvSRSSSSRSvUB.',
  '..BvSSssssSSvB..',
  '..BbvvSSSSvvbB..',
  '..Bb.xvIIvx.bB..',
];

// Matrix-owned blink head (zero hardcoded pixel offsets!)
const HEAD_DOWN_BLINK = [
  '.....k....k.....',
  '....uQQQQQQu....',
  '...uHHhhhhHHu...',
  '..uHLLHhhHLLHu..',
  '.UuHhhhhhhhhHuU.',
  '.quHhhSSSShhHuq.',
  '.QuHSGGSSGGSHuQ.',
  '.quHSssggssSHuq.',
  '.BUvSRSSSSRSvUB.',
  '..BvSSssssSSvB..',
  '..BbvvSSSSvvbB..',
  '..Bb.xvIIvx.bB..',
];

const HEAD_UP = [
  '.....k....k.....',
  '....uQQQQQQu....',
  '...uHHhhhhHHu...',
  '..uHLLHhhHLLHu..',
  '.UuHHHHHHHHHHuU.',
  '.quHHhhhhhhHHuq.',
  '.QuHHhhhhhhHHuQ.',
  '.quHHhhhhhhHHuq.',
  '.BUuHHhhhhHHuUB.',
  '..BuHHhhhhHHuB..',
  '..BbuuHHHHuubB..',
  '..Bb.xvSSvx.bB..',
];

const HEAD_RIGHT = [
  '......k..k......',
  '....uQQQQQQu....',
  '...uHHhhhhHHu...',
  '..uHLLHhhHLLHu..',
  '.UuHhhhhhhhhHu..',
  '.quHhhhhSSSShu..',
  '.QuHhhhSSGGSHu..',
  '.quHhhhSSWEGSu..',
  '.BUuHhhSSSRSSv..',
  '..BuHhhSSssssv..',
  '..BbuvvSSSSvv...',
  '..Bb.xvIIvx.....',
];

const TORSO_DOWN = [
  '...xxdTIITdxx...',
  '..xTTTtJJtTTTx..',
  '..xTTtTJJTtTTx..',
  '.xTTTtTJJTtTTTx.',
  '.xTTxtTTTTtxTTx.',
  '.xTTxtTttTtxTTx.',
  '.vSSxtTTTTtxSSv.',
  '..vv.xttttx.vv..',
];

const TORSO_UP = [
  '...xxTTTTTTxx...',
  '..xTTTttttTTTx..',
  '..xTTtTTTTtTTx..',
  '.xTTTtTTTTtTTTx.',
  '.xTTxtTTTTtxTTx.',
  '.xTTxtTttTtxTTx.',
  '.vSSxtTTTTtxSSv.',
  '..vv.xttttx.vv..',
];

// Standing work poses (back-facing, alternating hands at Server Rack / Whiteboard!)
const TORSO_STAND_WORK1 = [
  '.vSxxTTTTTTxx...',
  '.vSSxTTttttTTx..',
  '..xTTtTTTTtTTx..',
  '..xTTtTTTTtTTTx.',
  '...xttTTTTtxTTx.',
  '...xttTttTtxTTx.',
  '....xTTTTTtxSSv.',
  '....xtttttx.vv..',
];

const TORSO_STAND_WORK2 = [
  '...xxTTTTTTxxSv.',
  '..xTTttttTTxSSv.',
  '..xTTtTTTTtTTx..',
  '.xTTTtTTTTtTTx..',
  '.xTTxtTTTTttx...',
  '.xTTxtTttTttx...',
  '.vSSxtTTTTTx....',
  '..vv.xtttttx....',
];

const LEGS_STAND = [
  '....xzPPPPzx....',
  '....zPPppPPz....',
  '....zPPzzPPz....',
  '....zPPzzPPz....',
  '....zPpzzpPz....',
  '....zPPzzPPz....',
  '....zPpzzpPz....',
  '....zOOzzOOz....',
  '...OFFO..OFFO...',
  '...OFFO..OFFO...',
  '...OOOO..OOOO...',
  '................',
];

const LEGS_WALK1 = [
  '....xzPPPPzx....',
  '....zPPppPPz....',
  '...zPPz..zPPz...',
  '...zPPz..zPPz...',
  '...zPpz..zPPz...',
  '...zPPz...zPpz..',
  '...zOOz...zOOz..',
  '..OFFO....OFFO..',
  '..OOOO....OFFO..',
  '..........OOOO..',
  '................',
  '................',
];

const LEGS_WALK2 = [
  '....xzPPPPzx....',
  '....zPPppPPz....',
  '...zPPz..zPPz...',
  '...zPPz..zPPz...',
  '...zPPz..zPpz...',
  '..zPpz...zPPz...',
  '..zOOz...zOOz...',
  '..OFFO....OFFO..',
  '..OFFO....OOOO..',
  '..OOOO..........',
  '................',
  '................',
];

const CHAR_MATRICES = {
  down_idle:       [...HEAD_DOWN,       ...TORSO_DOWN, ...LEGS_STAND],
  down_idle_blink: [...HEAD_DOWN_BLINK, ...TORSO_DOWN, ...LEGS_STAND],
  down_walk1:      [...HEAD_DOWN,       ...TORSO_DOWN, ...LEGS_WALK1],
  down_walk2:      [...HEAD_DOWN,       ...TORSO_DOWN, ...LEGS_WALK2],
  up_idle:         [...HEAD_UP,         ...TORSO_UP,   ...LEGS_STAND],
  up_walk1:        [...HEAD_UP,         ...TORSO_UP,   ...LEGS_WALK1],
  up_walk2:        [...HEAD_UP,         ...TORSO_UP,   ...LEGS_WALK2],
  stand_work1:     [...HEAD_UP,         ...TORSO_STAND_WORK1, ...LEGS_STAND],
  stand_work2:     [...HEAD_UP,         ...TORSO_STAND_WORK2, ...LEGS_STAND],

  right_idle: [
    ...HEAD_RIGHT,
    '....xxTTTTxx....',
    '...xTTTtJJTx....',
    '...xTTtTJJTx....',
    '...xTTtTTTTx....',
    '...xTTtTTttx....',
    '...xTTtTTttx....',
    '....vSSxttx.....',
    '.....vvxttx.....',
    '.....xzPPzx.....',
    '.....zPPppz.....',
    '.....zPPppz.....',
    '.....zPPppz.....',
    '.....zPpPpz.....',
    '.....zPPppz.....',
    '.....zPPppz.....',
    '.....zOOOOz.....',
    '.....OFFFOO.....',
    '.....OFFFOO.....',
    '.....OOOOOO.....',
    '................',
  ],

  right_walk1: [
    ...HEAD_RIGHT,
    '....xxTTTTxx....',
    '...xTTTtJJTx....',
    '..xTTttTJJTTx...',
    '..xTTtTTTTTTx...',
    '..vSSxtTTtxSSv..',
    '...vv.xttx.vv...',
    '......xttx......',
    '.....xzPPzx.....',
    '....zPPppPPz....',
    '...zPPz..zPPz...',
    '...zPPz...zPPz..',
    '..zPpz....zPPz..',
    '..zPPz.....zPpz.',
    '..zOOz.....zOOz.',
    '.OFFO......OFFO.',
    '.OOOO......OFFO.',
    '...........OOOO.',
    '................',
    '................',
    '................',
  ],

  // Distinct mirrored-stride side walk frame (true 4-pose walk cycle!)
  right_walk2: [
    ...HEAD_RIGHT,
    '....xxTTTTxx....',
    '...xTTTtJJTx....',
    '...xTTtTJJTx....',
    '...xTTtTTTTx....',
    '....xTtTTtx.....',
    '....vSSxttx.....',
    '.....vvxttx.....',
    '.....xzPPzx.....',
    '....zPPppPPz....',
    '....zPpz.zPPz...',
    '...zPPz..zPPz...',
    '...zPPz..zPpz...',
    '...zOOz..zPPz...',
    '..OFFO...zOOz...',
    '..OFFO...OFFO...',
    '..OOOO...OOOO...',
    '................',
    '................',
    '................',
    '................',
  ],

  // Seated typing frames (back view, alternating hands on keyboard)
  sit_type1: [
    '................',
    '.....k....k.....',
    '....uQQQQQQu....',
    '...uHHhhhhHHu...',
    '..uHLLHhhHLLHu..',
    '.UuHHHHHHHHHHuU.',
    '.quHHhhhhhhHHuq.',
    '.QuHHhhhhhhHHuQ.',
    '.quHHhhhhhhHHuq.',
    '.BUuHHhhhhHHuUB.',
    '..BuHHhhhhHHuB..',
    '..BbuuHHHHuubB..',
    '..vS.xvSSvx.bB..',
    '.vSSxxTTTTxx....',
    '..xTTTttttTTTx..',
    '..xTTtTTTTtTTx..',
    '..xTTtTTTTtTSv..',
    '..xTTtTTTTtxSSv.',
    '...xttTTTTtxvv..',
    '....xttttttx....',
    '....xzPPPPzx....',
    '...zPPPPPPPPz...',
    '...zPPppppPPz...',
    '...zOOz..zOOz...',
    '...OFFO..OFFO...',
    '...OOOO..OOOO...',
    '................',
    '................',
    '................',
    '................',
    '................',
    '................',
  ],

  sit_type2: [
    '................',
    '.....k....k.....',
    '....uQQQQQQu....',
    '...uHHhhhhHHu...',
    '..uHLLHhhHLLHu..',
    '.UuHHHHHHHHHHuU.',
    '.quHHhhhhhhHHuq.',
    '.QuHHhhhhhhHHuQ.',
    '.quHHhhhhhhHHuq.',
    '.BUuHHhhhhHHuUB.',
    '..BuHHhhhhHHuB..',
    '..BbuuHHHHuubB..',
    '..Bb.xvSSvx.Sv..',
    '....xxTTTTxxSSv.',
    '..xTTTttttTTTx..',
    '..xTTtTTTTtTTx..',
    '..vSTtTTTTtTTx..',
    '.vSSxtTTTTtTTx..',
    '..vvxtTTTTttx...',
    '....xttttttx....',
    '....xzPPPPzx....',
    '...zPPPPPPPPz...',
    '...zPPppppPPz...',
    '...zOOz..zOOz...',
    '...OFFO..OFFO...',
    '...OOOO..OOOO...',
    '................',
    '................',
    '................',
    '................',
    '................',
    '................',
  ],

  // Idle Personality 1: Sipping Espresso Mug (+ matrix-owned blink frame)
  idle_coffee: [
    ...HEAD_DOWN,
    '...xxdTIITdxx...',
    '..xTTTtJJtTTTx..',
    '..xTTtTJJTtTTx..',
    '.xTTTtTJJTtvSSv.',
    '.xTTxtTTTTtxCCCO',
    '.xTTxtTttTtxCcCO',
    '.vSSxtTTTTtxCCCO',
    '..vv.xttttx.OOO.',
    ...LEGS_STAND,
  ],

  idle_coffee_blink: [
    ...HEAD_DOWN_BLINK,
    '...xxdTIITdxx...',
    '..xTTTtJJtTTTx..',
    '..xTTtTJJTtTTx..',
    '.xTTTtTJJTtvSSv.',
    '.xTTxtTTTTtxCCCO',
    '.xTTxtTttTtxCcCO',
    '.vSSxtTTTTtxCCCO',
    '..vv.xttttx.OOO.',
    ...LEGS_STAND,
  ],

  // Idle Personality 2: Checking Glowing Phone (+ matrix-owned blink frame)
  idle_phone: [
    '................',
    '.....k....k.....',
    '....uQQQQQQu....',
    '...uHHhhhhHHu...',
    '..uHLLHhhHLLHu..',
    '.UuHhhhhhhhhHuU.',
    '.quHhhSSSShhHuq.',
    '.QuHSGGSSGGSHuQ.',
    '.quHSWEggEWSHuq.',
    '.BUvSRSSSSRSvUB.',
    '..BvSSssssSSvB..',
    '..Bb.xvIIvx.bB..',
    '...xxdTIITdxx...',
    '..xTTTtJJtTTTx..',
    '..xTTtTJJTtTTx..',
    '..xTTtKKKKtTTx..',
    '..xTTtKAAKtTTx..',
    '..xTTtKAAKtTTx..',
    '...vSSKKKKSSv...',
    '....vvxttxvv....',
    ...LEGS_STAND,
  ],

  idle_phone_blink: [
    '................',
    '.....k....k.....',
    '....uQQQQQQu....',
    '...uHHhhhhHHu...',
    '..uHLLHhhHLLHu..',
    '.UuHhhhhhhhhHuU.',
    '.quHhhSSSShhHuq.',
    '.QuHSGGSSGGSHuQ.',
    '.quHSssggssSHuq.',
    '.BUvSRSSSSRSvUB.',
    '..BvSSssssSSvB..',
    '..Bb.xvIIvx.bB..',
    '...xxdTIITdxx...',
    '..xTTTtJJtTTTx..',
    '..xTTtTJJTtTTx..',
    '..xTTtKKKKtTTx..',
    '..xTTtKAAKtTTx..',
    '..xTTtKAAKtTTx..',
    '...vSSKKKKSSv...',
    '....vvxttxvv....',
    ...LEGS_STAND,
  ],

  // Idle Personality 3: Big Arm Stretch (head aligned with glasses & headphones)
  idle_stretch: [
    '.vv..........vv.',
    'vSSvuQQQQQQuvSSv',
    'vSSvHHhhhhHHvSSv',
    '.xTTLLHhhHLLTTx.',
    '.xTTHhhhhhhHTTx.',
    '.xTThhSSSShhTTx.',
    '..xTSGGSSGGSTx..',
    '..xTSWEggEWSTx..',
    '.BUvSRSSSSRSvUB.',
    '..BvSSssssSSvB..',
    '..BbvvSSSSvvbB..',
    '..Bb.xvIIvx.bB..',
    '...xxdTIITdxx...',
    '...xTTtJJtTTx...',
    '...xTTtJJtTTx...',
    '...xTTtJJtTTx...',
    '....xTTTTTTx....',
    '....xTTttTTx....',
    '....xTTTTTTx....',
    '....xttttttx....',
    ...LEGS_STAND,
  ],

  // Signature Per-Agent 4th Idle Personalities:
  // Ada: Sketching architecture on glowing tablet
  idle_sketch: [
    ...HEAD_DOWN,
    '...xxdTIITdxx...',
    '..xTTTtJJtTTTx..',
    '..xTTtTJJTtTTx..',
    '.xTTxtKKKKtxTTx.',
    '.vSSxKAAAAKxSSv.',
    '..vvxKAIIAKxvv..',
    '....xKKKKKKx....',
    '....xttttttx....',
    ...LEGS_STAND,
  ],

  // Devon: Nodding to beats in studio headphones (hands in hoodie pockets)
  idle_music: [
    '................',
    ...HEAD_DOWN.slice(0, 11),
    '...xxdTIITdxx...',
    '..xTTTtJJtTTTx..',
    '..xTTtTJJTtTTx..',
    '.xTTTtTJJTtTTTx.',
    '.xTTxtTTTTtxTTx.',
    '..xTttTttTttTx..',
    '...xttttttttx...',
    '....xttttttx....',
    ...LEGS_STAND,
  ],

  // Quinn: Inspecting handheld QA telemetry scanner
  idle_scan: [
    ...HEAD_DOWN,
    '...xxdTIITdxKKK.',
    '..xTTTtJJtTxKAK.',
    '..xTTtTJJTtTKKK.',
    '.xTTTtTJJTtvSSv.',
    '.xTTxtTTTTtxvv..',
    '.xTTxtTttTtx....',
    '.vSSxtTTTTtx....',
    '..vv.xttttx.....',
    ...LEGS_STAND,
  ],

  // Needs Approval: Waving Right Arm High + Alert Eyes
  approval_wave: [
    '...........vv...',
    '....uQQQQQvSSv..',
    '...uHHhhhhvSSv..',
    '..uHLLHhhHLTTx..',
    '.UuHhhhhhhhhTx..',
    '.quHhhSSSShhTx..',
    '.QuHSGGSSGGSTx..',
    '.quHSWEggEWSTx..',
    '.BUvSRSSSSRSvx..',
    '..BvSSssssSSv...',
    '..BbvvSSSSvv....',
    '..Bb.xvIIvx.....',
    '...xxdTIITdxx...',
    '..xTTTtJJtTTTx..',
    '..xTTtTJJTtTTx..',
    '.xTTTtTJJTtTTx..',
    '.xTTxtTTTTtx....',
    '.xTTxtTttTtx....',
    '.vSSxtTTTTtx....',
    '..vv.xttttx.....',
    ...LEGS_STAND,
  ],
};

// 14x14 Pixel Emote Sprites (every row strictly 14 chars, 14 rows)
// Ruler:             '0123456789ABCD'
const EMOTE_MATRICES = {
  approval: [
    '..oooooooooo..',
    '.oSSSSSSSSSSo.',
    'oSYYYYYYYYYYSo',
    'oSYSSooooSSYSo',
    'oSYSoWWWWoSYSo',
    'oSYSoWWWWoSYSo',
    'oSYSoWWWWoSYSo',
    'oSYSSooooSSYSo',
    'oSYSSooooSSYSo',
    'oSYSoWWWWoSYSo',
    'oSYSSooooSSYSo',
    '.oSSSSSSSSSSo.',
    '..oooo..oooo..',
    '.....oooo.....',
  ],
  quota: [
    '..oooooooooo..',
    '.oDDDDDDDDDDo.',
    'oDooooooooooDo',
    'oDoRRRRRRRRoDo',
    'oDoRRooooRRoDo',
    'oDoRRoWWoRRoDo',
    'oDoRRoWWoRRoDo',
    'oDoRRooooRRoDo',
    'oDoRRRRRRRRoDo',
    'oDooooooooooDo',
    '.oDDDDDDDDDDo.',
    '..oooooooooo..',
    '.....oDDo.....',
    '......oo......',
  ],
  idea: [
    '....oooooo....',
    '..ooYYYYYYoo..',
    '.oYYWWWWWWYYo.',
    '.oYWWYYYYWWYo.',
    'oYYWYYYYYYWYYo',
    'oYYWYYYYYYWYYo',
    '.oYYWYYYYWYYo.',
    '.oSYYYYYYYYS0.'.replace('0', 'o'),
    '..oSYYYYYYSo..',
    '...ooSSSSoo...',
    '....oDDDD0....'.replace('0', 'o'),
    '....oWWWW0....'.replace('0', 'o'),
    '.....oooo.....',
    '..............',
  ],
  code: [
    '..oooooooooo..',
    '.oDDDDDDDDDDo.',
    'oDDDGDDDDGDDDo',
    'oDDGDDCCDDGDDo',
    'oDGDDCDDDDGDDo',
    'oDDGDDCCDDGDDo',
    'oDDDGDDDDGDDDo',
    'oDDDDDDDDDDDDo',
    'oDDGGGGGGDDDDo',
    'oDDCCCCCCDDDDo',
    '.oDDDDDDDDDDo.',
    '..oooo..oooo..',
    '.....oooo.....',
    '..............',
  ],
  handoff: [
    '..oooooo......',
    '.oYYYYYYoooo..',
    'oYWWWWYYYYYYo.',
    'oYSSSSSSSSSSSo',
    'oYWWWWWWWWWWSo',
    'oYSSSSSSSSSSSo',
    'oYYYYYYYYYYYSo',
    'oYSSYYYYYYSSSo',
    'oYSSSSSSSSSSSo',
    'oYSSSSSSSSSSSo',
    '.oSSSSSSSSSSo.',
    '..oooooooooo..',
    '.....oooo.....',
    '..............',
  ],
  heart: [
    '..............',
    '..ooo....ooo..',
    '.oPPPo..oPPPo.',
    'oPPWPPooPPPPPo',
    'oPPWPPPPPPPPPo',
    'oPPPPPPPPPPPPo',
    '.oPPPPPPPPPPo.',
    '..oPPPPPPPPo..',
    '...oPPPPPPo...',
    '....oPPPPo....',
    '.....oPPo.....',
    '......oo......',
    '..............',
    '..............',
  ],
  sweat: [
    '......oo......',
    '.....oCCo.....',
    '....oCWWCo....',
    '...oCWCCCo....',
    '...oCCCCCCo...',
    '..oCCCCCCCCo..',
    '..oCCWCCCCCo..',
    '..oCCCCCCCCo..',
    '..oCCCCCCCCo..',
    '...oCCCCCCo...',
    '....ooCCoo....',
    '......oo......',
    '..............',
    '..............',
  ],
  check: [
    '..oooooooooo..',
    '.oGGGGGGGGGG0.'.replace('0', 'o'),
    'oGGWWWWWWWWGGo',
    'oGGWGGGGGGWGGo',
    'oGGWGGGGWWWGGo',
    'oGGWGGGWWGWGGo',
    'oGGWWGWWGGWGGo',
    'oGGWWWWGGGWGGo',
    'oGGWGGWGGGWGGo',
    'oGGWWWWWWWWGGo',
    '.oGGGGGGGGGGo.',
    '..oooooooooo..',
    '.....oooo.....',
    '..............',
  ],
};

// Dev-time validation for every matrix row, width, height, and color token
function validateMatrices() {
  const errors = [];
  for (const [name, rows] of Object.entries(CHAR_MATRICES)) {
    if (rows.length !== 32) errors.push(`CHAR_MATRICES.${name}: expected 32 rows, got ${rows.length}`);
    rows.forEach((r, idx) => {
      if (r.length !== 16) errors.push(`CHAR_MATRICES.${name}[${idx}]: expected len 16, got ${r.length}`);
      for (let i = 0; i < r.length; i++) {
        if (!VALID_CHAR_TOKENS.has(r[i])) errors.push(`CHAR_MATRICES.${name}[${idx}][${i}]: invalid token '${r[i]}'`);
      }
    });
  }
  for (const [name, rows] of Object.entries(EMOTE_MATRICES)) {
    if (rows.length !== 14) errors.push(`EMOTE_MATRICES.${name}: expected 14 rows, got ${rows.length}`);
    rows.forEach((r, idx) => {
      if (r.length !== 14) errors.push(`EMOTE_MATRICES.${name}[${idx}]: expected len 14, got ${r.length}`);
      for (let i = 0; i < r.length; i++) {
        if (!VALID_EMOTE_TOKENS.has(r[i])) errors.push(`EMOTE_MATRICES.${name}[${idx}][${i}]: invalid token '${r[i]}'`);
      }
    });
  }
  if (errors.length) console.error('[AgentHQ Matrix Validation Failed]', errors);
  return errors.length === 0;
}

// AGENT ROSTER, STATE METADATA & COMPILED CHARACTER + FURNITURE ATLASES
const FRAME_KEYS = [
  'down_idle', 'down_idle_blink', 'down_walk1', 'down_walk2',
  'up_idle', 'up_walk1', 'up_walk2',
  'right_idle', 'right_walk1', 'right_walk2',
  'left_idle', 'left_walk1', 'left_walk2',
  'sit_type1', 'sit_type2',
  'stand_work1', 'stand_work2',
  'idle_coffee', 'idle_coffee_blink',
  'idle_phone', 'idle_phone_blink',
  'idle_stretch', 'idle_special',
  'approval_wave', 'reading'
];

export const presets = [
  {
    id: 'ada',
    name: 'Ada',
    accent: PAL.purpHi,
    specialIdleMatrix: 'idle_sketch',
    skin: PAL.skinLt, skinSh: PAL.skinLtSh, skinOut: PAL.skinLtOut,
    hair: PAL.purpMid, hairSh: PAL.purpDk, hairHi: PAL.purpHi, hairOut: PAL.purpSh,
    shirt: PAL.purpLt, shirtSh: PAL.purpMid, shirtHi: PAL.purpHi, shirtOut: PAL.purpDk,
    pants: PAL.navy, pantsDk: PAL.navyDk, pantsOut: PAL.ink,
    shoe: PAL.woodDk, badgeCol: PAL.gold, glassesCol: PAL.gold,
    hasGlasses: true, hasBob: true, hasHeadphones: false, hasSpikes: false, hasCurls: false,
  },
  {
    id: 'devon',
    name: 'Devon',
    accent: PAL.greenHi,
    specialIdleMatrix: 'idle_music',
    skin: PAL.skinMd, skinSh: PAL.skinMdSh, skinOut: PAL.skinMdOut,
    hair: PAL.woodDk, hairSh: PAL.woodSh, hairHi: PAL.woodMid, hairOut: PAL.ink,
    shirt: PAL.greenMid, shirtSh: PAL.greenDk, shirtHi: PAL.greenLt, shirtOut: PAL.greenSh,
    pants: PAL.navyLt, pantsDk: PAL.navy, pantsOut: PAL.navyDk,
    shoe: PAL.cream, badgeCol: PAL.white, glassesCol: PAL.cyan,
    hasGlasses: false, hasBob: false, hasHeadphones: true, hasSpikes: true, hasCurls: false,
  },
  {
    id: 'quinn',
    name: 'Quinn',
    accent: PAL.terraLt,
    specialIdleMatrix: 'idle_scan',
    skin: PAL.skinLt, skinSh: PAL.skinLtSh, skinOut: PAL.skinLtOut,
    hair: PAL.amberDk, hairSh: PAL.woodDk, hairHi: PAL.orange, hairOut: PAL.woodSh,
    shirt: PAL.terra, shirtSh: PAL.terraDk, shirtHi: PAL.terraLt, shirtOut: PAL.terraSh,
    pants: PAL.plum, pantsDk: PAL.plumDk, pantsOut: PAL.void,
    shoe: PAL.slate, badgeCol: PAL.cyan, glassesCol: PAL.cream,
    hasGlasses: true, hasBob: false, hasHeadphones: false, hasSpikes: false, hasCurls: true,
  }
];

const spriteAtlas = document.createElement('canvas');
const flashAtlas = document.createElement('canvas');
let atlasFrames = Object.create(null);
const emoteFrames = {};
validateMatrices();

function colorsFor(ag) {
    return {
      u: ag.hairOut, H: ag.hair, h: ag.hairSh, L: ag.hairHi,
      k: ag.hasSpikes ? ag.hair : null,
      U: ag.hasCurls ? ag.hair : null,
      b: ag.hasBob ? ag.hair : null,
      B: ag.hasBob ? ag.hairOut : null,
      Q: ag.hasHeadphones ? PAL.cyan : null,
      q: ag.hasHeadphones ? PAL.blue : null,
      v: ag.skinOut, S: ag.skin, s: ag.skinSh, R: PAL.pink,
      W: PAL.white, E: PAL.ink,
      G: ag.hasGlasses ? ag.glassesCol : ag.skin,
      g: ag.hasGlasses ? ag.glassesCol : ag.skin,
      x: ag.shirtOut, T: ag.shirt, t: ag.shirtSh, d: ag.shirtHi,
      I: PAL.white, J: ag.badgeCol,
      z: ag.pantsOut, P: ag.pants, p: ag.pantsDk,
      O: PAL.ink, F: ag.shoe,
      A: PAL.cyan, C: PAL.white, c: PAL.woodDk, K: PAL.plumDk,
    };
}

export function previewPose(canvas, agent, pose) {
  const ctx = canvas.getContext('2d');
  ctx.clearRect(0,0,16,32);
  const key = pose === 'idle_special' ? agent.specialIdleMatrix : pose === 'reading' ? 'idle_sketch' : pose;
  paintMatrix(ctx,0,0,CHAR_MATRICES[key] || CHAR_MATRICES.down_idle,colorsFor(agent),false);
}

// One row per displayed role. Never index by a user-editable name.
function bakeSpriteAtlas(agents) {
  atlasFrames = Object.create(null);
  spriteAtlas.width = flashAtlas.width = FRAME_KEYS.length * 16;
  spriteAtlas.height = flashAtlas.height = agents.length * 32 + 16;
  const ctx = spriteAtlas.getContext('2d');
  const fCtx = flashAtlas.getContext('2d');
  ctx.imageSmoothingEnabled = false;
  fCtx.imageSmoothingEnabled = false;

  agents.forEach((ag, rowIdx) => {
    atlasFrames[ag.id] = {};
    const colorMap = colorsFor(ag);
    // Pure PAL.white silhouette map for crisp 1-frame pixel impact flash!
    const whiteMap = {};
    for (const [tok, val] of Object.entries(colorMap)) {
      if (val) whiteMap[tok] = PAL.white;
    }

    FRAME_KEYS.forEach((key, colIdx) => {
      const ox = colIdx * 16;
      const oy = rowIdx * 32;
      const isLeft = key.startsWith('left_');
      let srcKey = isLeft ? key.replace('left_', 'right_') : key;
      if (key === 'reading') srcKey = 'idle_sketch';
      if (key === 'idle_special') srcKey = ag.specialIdleMatrix || 'idle_sketch';
      const matrix = CHAR_MATRICES[srcKey] || CHAR_MATRICES.down_idle;
      paintMatrix(ctx, ox, oy, matrix, colorMap, isLeft);
      paintMatrix(fCtx, ox, oy, matrix, whiteMap, isLeft);
      atlasFrames[ag.id][key] = { x: ox, y: oy, w: 16, h: 32 };
    });
  });

  const emoteColorMap = {
    o: PAL.ink, Y: PAL.gold, R: PAL.terraLt, W: PAL.white,
    S: PAL.amber, D: PAL.navyDk, G: PAL.greenHi, C: PAL.cyan, P: PAL.pink,
  };
  const emoteKeys = Object.keys(EMOTE_MATRICES);
  emoteKeys.forEach((ek, idx) => {
    const ox = idx * 16 + 1;
    const oy = agents.length * 32 + 1;
    paintMatrix(ctx, ox, oy, EMOTE_MATRICES[ek], emoteColorMap, false);
    emoteFrames[ek] = { x: idx * 16, y: agents.length * 32, w: 16, h: 16 };
  });
}

export {spriteAtlas, flashAtlas, atlasFrames, emoteFrames, bakeSpriteAtlas};
