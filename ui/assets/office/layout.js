// Adapted from the supplied AgentHQ pixel office.
import {PAL} from './palette.js';

// TILED-COMPATIBLE JSON MAP (24x15 WITH 2-TILE TALL BACK WALL DEPTH)
const COLS = 24;
const ROWS = 15;
const TILE = 16;
const NATIVE_W = COLS * TILE; // 384
const NATIVE_H = ROWS * TILE; // 240

const TILED_MAP_JSON = {
  format: 'tiled-compatible-json',
  version: '1.10',
  width: COLS,
  height: ROWS,
  tilewidth: TILE,
  tileheight: TILE,
  palette: 'Resurrect-64 Hue-Shifted',
  layers: [
    { name: 'floor', type: 'tilelayer', data: [] },
    { name: 'floor_decals', type: 'objectgroup', objects: [
      // Engineering studio rug & floor power cables
      { type: 'rug_eng', x: 2, y: 3, w: 9, h: 4 },
      { type: 'cable_h', x: 4, y: 3, len: 4 },
      { type: 'cable_v', x: 3, y: 3, len: 1 },
      { type: 'cable_v', x: 9, y: 3, len: 1 },
      { type: 'cable_h', x: 10, y: 4, len: 3 },
      // Welcome mat near War Room doorway
      { type: 'mat', x: 13, y: 4, w: 1, h: 2 },
      // Break Room tasseled rug
      { type: 'rug_break', x: 4, y: 10, w: 5, h: 3 },
      // QA Bay animated fiber conduits + static hazard strip
      { type: 'conduit', x: 15, y: 12, w: 6, h: 1, animated: true },
      { type: 'conduit_v', x: 20, y: 10, w: 1, h: 3, animated: true },
      { type: 'hazard_v', x: 20, y: 9, len: 4 },
    ]},
    { name: 'walls', type: 'objectgroup', objects: [
      // Tall 2-tile panoramic skyline windows along North back wall (rows 0..1)
      { type: 'window', x: 4, y: 0, w: 4, animated: true },
      { type: 'window', x: 9, y: 0, w: 4, animated: true },
      { type: 'window', x: 16, y: 0, w: 1, animated: true },
      { type: 'window', x: 21, y: 0, w: 2, animated: true },
      // Dense wall-mounted decorations across the 2-tile back wall + Break Room divider
      { type: 'clock', x: 8, y: 0, animated: true },
      { type: 'poster_code', x: 1, y: 0 },
      { type: 'poster_dag', x: 2, y: 0 },
      { type: 'whiteboard', x: 17, y: 0, w: 4 },
      { type: 'neon_coffee', x: 2, y: 9, animated: true },
      { type: 'poster_cat', x: 4, y: 9 },
    ]},
    { name: 'furniture', type: 'objectgroup', objects: [
      // Engineering Floor (positioned cleanly below the 2-tile back wall)
      { id: 'plant_nw', type: 'plant', x: 1, y: 2, solid: true },
      { id: 'bookshelf_eng', type: 'bookshelf', x: 2, y: 2, w: 2, solid: true },
      { id: 'lamp_eng', type: 'floor_lamp', x: 12, y: 2, solid: true },
      { id: 'plant_ne', type: 'plant', x: 13, y: 2, solid: true },
      { id: 'trash_1', type: 'trash_bin', x: 2, y: 4, solid: true },
      { id: 'desk_1', type: 'desk', x: 3, y: 4, w: 2, seat: { x: 3, y: 5 }, monColor: PAL.greenHi, solid: true },
      { id: 'desk_2', type: 'desk', x: 8, y: 4, w: 2, seat: { x: 8, y: 5 }, monColor: PAL.purpHi, solid: true },
      { id: 'router_tbl', type: 'router_table', x: 10, y: 4, solid: true },

      // War Room
      { id: 'kiosk_war', type: 'kiosk', x: 15, y: 2, solid: true },
      { id: 'plant_war', type: 'plant', x: 22, y: 2, solid: true },
      { id: 'conf_table', type: 'conf_table', x: 17, y: 4, w: 4, h: 2, solid: true },

      // Break Room Lounge
      { id: 'coffee_bar', type: 'coffee_bar', x: 1, y: 10, w: 2, solid: true },
      { id: 'mini_fridge', type: 'mini_fridge', x: 3, y: 10, solid: true },
      { id: 'water_cooler', type: 'water_cooler', x: 1, y: 12, solid: true },
      { id: 'arcade', type: 'arcade', x: 1, y: 13, solid: true },
      { id: 'sofa', type: 'sofa', x: 5, y: 12, w: 3, solid: true },
      { id: 'plant_br', type: 'plant', x: 11, y: 13, solid: true },

      // QA & Server Bay
      { id: 'qa_desk', type: 'desk_qa', x: 15, y: 10, w: 3, seat: { x: 16, y: 11 }, monColor: PAL.terraLt, solid: true },
      { id: 'servers', type: 'server_rack', x: 21, y: 9, w: 2, h: 4, solid: true },
    ]},
    { name: 'furniture_above', type: 'objectgroup', objects: [
      { type: 'hanging_lamp', x: 6, y: 9.2 },
      { type: 'chair_back', x: 3, y: 5 },
      { type: 'chair_back', x: 8, y: 5 },
      { type: 'chair_back', x: 16, y: 11 },
    ]}
  ]
};

// Build collision grid (0=walkable, 1=wall, 2=furniture) directly from TILED_MAP_JSON
const grid = Array.from({ length: ROWS }, () => Array(COLS).fill(0));
function markGridRect(x, y, w, h, val) {
  for (let r = y; r < y + h; r++) {
    for (let c = x; c < x + w; c++) {
      if (r >= 0 && r < ROWS && c >= 0 && c < COLS) grid[r][c] = val;
    }
  }
}
// 2-tile tall North back wall + side/south walls + interior partitions
markGridRect(0, 0, COLS, 2, 1);
markGridRect(0, ROWS - 1, COLS, 1, 1);
markGridRect(0, 0, 1, ROWS, 1);
markGridRect(COLS - 1, 0, 1, ROWS, 1);
markGridRect(14, 2, 1, 2, 1);
markGridRect(14, 6, 1, 2, 1);
markGridRect(14, 8, 3, 1, 1);
markGridRect(20, 8, 3, 1, 1);
markGridRect(1, 9, 5, 1, 1);

const FURNITURE = TILED_MAP_JSON.layers.find(l => l.name === 'furniture').objects;
const FURNITURE_ABOVE = TILED_MAP_JSON.layers.find(l => l.name === 'furniture_above').objects;
const FLOOR_DECALS = TILED_MAP_JSON.layers.find(l => l.name === 'floor_decals').objects;
const WALL_OBJECTS = TILED_MAP_JSON.layers.find(l => l.name === 'walls').objects;
const DESKS = FURNITURE.filter(f => f.type === 'desk' || f.type === 'desk_qa');

FURNITURE.forEach(obj => {
  if (obj.solid) markGridRect(obj.x, obj.y, obj.w || 1, obj.h || 1, 2);
});

const floorLayer = TILED_MAP_JSON.layers[0];
for (let r = 0; r < ROWS; r++) {
  for (let c = 0; c < COLS; c++) {
    if (grid[r][c] === 1) floorLayer.data.push(1);
    else if (c >= 14 && r <= 7) floorLayer.data.push(3);
    else if (c >= 14 && r >= 8) floorLayer.data.push(4);
    else if (c <= 12 && r >= 9) floorLayer.data.push(5);
    else floorLayer.data.push(2);
  }
}

// A* Pathfinder on 24x15 Tile Grid
function isTileWalkable(x, y) {
  if (x < 0 || y < 0 || x >= COLS || y >= ROWS) return false;
  return grid[y][x] === 0;
}

function findNearestWalkable(tx, ty) {
  const rx = Math.max(1, Math.min(COLS - 2, Math.round(tx)));
  const ry = Math.max(2, Math.min(ROWS - 2, Math.round(ty)));
  if (isTileWalkable(rx, ry)) return { x: rx, y: ry };
  for (let rad = 1; rad <= 5; rad++) {
    for (let dy = -rad; dy <= rad; dy++) {
      for (let dx = -rad; dx <= rad; dx++) {
        if (isTileWalkable(rx + dx, ry + dy)) return { x: rx + dx, y: ry + dy };
      }
    }
  }
  return { x: 6, y: 7 };
}

function findPathAStar(sx, sy, gx, gy) {
  const start = findNearestWalkable(sx, sy);
  const goal = findNearestWalkable(gx, gy);
  if (start.x === goal.x && start.y === goal.y) return [];

  const key = (x, y) => `${x},${y}`;
  const open = [{ x: start.x, y: start.y, g: 0, f: Math.abs(goal.x - start.x) + Math.abs(goal.y - start.y) }];
  const cameFrom = new Map();
  const gScore = new Map([[key(start.x, start.y), 0]]);
  const dirs = [[1, 0], [-1, 0], [0, 1], [0, -1]];

  while (open.length > 0) {
    open.sort((a, b) => a.f - b.f);
    const cur = open.shift();
    if (cur.x === goal.x && cur.y === goal.y) {
      const path = [];
      let k = key(cur.x, cur.y);
      while (cameFrom.has(k)) {
        const [px, py] = k.split(',').map(Number);
        path.unshift({ x: px, y: py });
        k = cameFrom.get(k);
      }
      return path;
    }
    for (const [dx, dy] of dirs) {
      const nx = cur.x + dx;
      const ny = cur.y + dy;
      if (!isTileWalkable(nx, ny)) continue;
      const nk = key(nx, ny);
      const tentativeG = cur.g + 1;
      if (!gScore.has(nk) || tentativeG < gScore.get(nk)) {
        cameFrom.set(nk, key(cur.x, cur.y));
        gScore.set(nk, tentativeG);
        const h = Math.abs(goal.x - nx) + Math.abs(goal.y - ny);
        open.push({ x: nx, y: ny, g: tentativeG, f: tentativeG + h });
      }
    }
  }
  return [];
}


export {TILE, NATIVE_W, NATIVE_H, COLS, ROWS, FURNITURE, FURNITURE_ABOVE, FLOOR_DECALS, WALL_OBJECTS,
  DESKS, grid, floorLayer, findPathAStar};

// Keep names and interaction targets separated. All stations are walkable tiles.
// One active graph has at most eight tasks plus its planner.
export const capacity = 10;
const stations = {
  board: [[18,2],[17,6],[21,6]],
  engineering: [[3,5],[8,5],[11,6],[5,7]],
  research: [[8,5],[11,6],[3,5],[17,6]],
  qa: [[16,11],[20,11],[18,13]],
  lounge: [[2,11],[5,11],[10,11],[7,13]],
};

function zone(a) {
  if (['PLANNING','REPLANNING','REVISED','REPLAN_REQUESTED'].includes(a.state)) return 'board';
  if (['PAUSED_QUOTA','FROZEN','IDLE','WAITING','QUEUED','HELD','CANCELLED'].includes(a.state)) return 'lounge';
  if (['VERIFYING','GATE','REVIEWING'].includes(a.state)) return 'qa';
  return a.station || a.home;
}

export function seats(people) {
  const taken = new Map(), pending = [];
  const order = [...people].sort((a,b) => Number(a.resting) - Number(b.resting));
  function assign(a, spots) {
    const pair = spots.find(([x,y]) => !Array.from(taken.values()).some(s => s.x === x && s.y === y));
    if (!pair) return false;
    taken.set(a.id, {x:pair[0], y:pair[1]});
    return true;
  }
  for (const a of order) {
    if (!assign(a, stations[zone(a)])) pending.push(a);
  }
  for (const a of pending) assign(a, Object.values(stations).flat());
  return taken;
}
