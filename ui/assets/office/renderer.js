// Adapted from the supplied AgentHQ pixel office.
import {PAL, PAL_R, PAL_G, PAL_B, LUT_DOWN_1, LUT_DOWN_2, LUT_TINT, findPalIdxExact, px} from './palette.js';
import {TILE, NATIVE_W, NATIVE_H, COLS, ROWS, FURNITURE, FURNITURE_ABOVE, FLOOR_DECALS, WALL_OBJECTS,
  DESKS, grid, floorLayer, seats, findPathAStar} from './layout.js';
import {spriteAtlas, flashAtlas, atlasFrames, emoteFrames, bakeSpriteAtlas} from './sprites.js';
import {furnAtlas, FURN_SPRITES, drawPixelText} from './furniture.js';
import {playSfx} from './sound.js';

import {idlePose} from './appearance.js';
let whiteboard = [], lights = [], bubbles = true;
let selectedAgentId, agents = [], weatherMode = 'day', showRoomLabels = true, simClock = 0;
const getAgent = id => agents.find(a => a.id === id);
const workStates = new Set(['RUNNING','READING','CODING','RUNNING_TOOL','REVIEWING','PLANNING','VERIFYING']);
const working = a => workStates.has(a.state);
const isAgentAtDeskSeat = a => !a.path.length && DESKS.some(d => d.seat.x === a.x && d.seat.y === a.y);
function seatedAt(x, y) {
  return agents.find(a => !a.path.length && a.x === x && a.y === y && working(a));
}

const particles = [];
const raindrops = Array.from({ length: 28 }, () => ({
  x: Math.random() * NATIVE_W,
  y: Math.random() * 28,
  speed: 22 + Math.random() * 16,
}));
// Daytime sunbeam dust motes drifting across the North window shafts
const dustMotes = Array.from({ length: 18 }, (_, i) => ({
  x: (i % 3 === 0 ? 4.2 : (i % 3 === 1 ? 9.2 : 21.0)) * TILE + Math.random() * 44,
  y: 2.2 * TILE + Math.random() * 42,
  vx: 1.5 + Math.random() * 2.5,
  vy: 0.6 + Math.random() * 1.4,
  phase: Math.random() * Math.PI * 2,
}));

const officeCat = {
  x: 9.2,
  y: 12.2,
  purrTimer: 0,
  tailPhase: 0,
};

function celebrate(agent) {
  if (!agent) return;
  agent.hopTimer = 0.16;
  agent.flashFrames = 2;
}

function spawnParticle(x, y, vx, vy, color, size = 2, life = 0.7) {
  if (particles.length >= 96) return;
  particles.push({ x, y, vx, vy, color, size, life, maxLife: life });
}

function spawnCelebration(tx, ty) {
  const cols = [PAL.gold, PAL.greenHi, PAL.cyan, PAL.purpHi, PAL.pink];
  for (let i = 0; i < 14; i++) {
    const ang = (Math.PI * 2 * i) / 14 + Math.random() * 0.3;
    const spd = 1.2 + Math.random() * 1.8;
    spawnParticle(tx + 0.5, ty, Math.cos(ang) * spd, Math.sin(ang) * spd - 1.2, cols[i % cols.length], 2, 0.75 + Math.random() * 0.35);
  }
}

function advance(dt) {
  simClock += dt;

  // Animate raindrops in rain mode & dust motes in day mode
  if (weatherMode === 'rain') {
    for (const drop of raindrops) {
      drop.y += drop.speed * dt;
      drop.x -= 6 * dt;
      if (drop.y > 28) { drop.y = 0; drop.x = Math.random() * NATIVE_W; }
      if (drop.x < 0) drop.x += NATIVE_W;
    }
  } else if (weatherMode === 'day') {
    for (const m of dustMotes) {
      m.x += m.vx * dt;
      m.y += (m.vy + Math.sin(simClock * 1.5 + m.phase) * 0.8) * dt;
      if (m.y > 76 || m.x > NATIVE_W - 12) {
        m.y = 2.1 * TILE;
        const winIdx = Math.floor(Math.random() * 3);
        m.x = (winIdx === 0 ? 4.2 : (winIdx === 1 ? 9.2 : 20.8)) * TILE + Math.random() * 36;
      }
    }
  }

  // Animate office cat
  officeCat.tailPhase += dt * 3.2;
  if (officeCat.purrTimer > 0) {
    officeCat.purrTimer = Math.max(0, officeCat.purrTimer - dt);
    if (Math.random() < dt * 3.5) {
      spawnParticle(officeCat.x + 0.4, officeCat.y - 0.1, (Math.random() - 0.5) * 0.4, -0.7, PAL.pink, 2, 0.7);
    }
  }

  // Update particles
  for (let i = particles.length - 1; i >= 0; i--) {
    const p = particles[i];
    p.life -= dt;
    p.x += p.vx * dt;
    p.y += p.vy * dt;
    p.vy += 1.6 * dt;
    if (p.life <= 0) particles.splice(i, 1);
  }

  // Update agents
  for (const agent of agents) {
    // Pure integer-pixel hop & 1-frame white flash decay
    if (agent.hopTimer > 0) agent.hopTimer = Math.max(0, agent.hopTimer - dt);
    if (agent.flashFrames > 0) agent.flashFrames--;

    // Eye blink timer
    agent.blinkTimer -= dt;
    if (agent.blinkTimer <= -0.14) agent.blinkTimer = 2.2 + Math.random() * 3.0;

    // Movement along A* path
    if (agent.path.length > 0) {
      const next = agent.path[0];
      const dx = next.x - agent.x;
      const dy = next.y - agent.y;
      const dist = Math.hypot(dx, dy);
      const speed = ({slow:5, fast:18})[agent.prefs.pace] || 12;
      agent.walkPhase += dt * speed * 0.625;

      if (Math.abs(dx) >= Math.abs(dy)) agent.facing = dx >= 0 ? 'right' : 'left';
      else agent.facing = dy >= 0 ? 'down' : 'up';

      if (dist <= speed * dt) {
        agent.x = next.x;
        agent.y = next.y;
        agent.path.shift();
        if (!agent.path.length) agent.facing = working(agent) ? 'up' : 'down';
      } else {
        agent.x += (dx / dist) * speed * dt;
        agent.y += (dy / dist) * speed * dt;
      }
      continue;
    }

    // Ambient idle poses also keep finished roles at rest.
    if (['IDLE', 'SUCCEEDED'].includes(agent.state)) {
      agent.idleActTimer -= dt;
      if (agent.idleActTimer <= 0) {
        const acts = ['stand', 'coffee', 'phone', 'stretch', 'special'];
        agent.idleAct = acts[Math.floor(Math.random() * acts.length)];
        agent.idleActTimer = agent.idleAct === 'stretch' ? 1.8 : (3.5 + Math.random() * 4.0);
      }
      continue;
    }

  }
}
// STATIC ROOM CACHE + TOP-LEFT DIRECTIONAL SHADOWS + STATIC SHADE BUFFERS
const staticBgCanvas = document.createElement('canvas');
staticBgCanvas.width = NATIVE_W;
staticBgCanvas.height = NATIVE_H;
const staticWallAo = new Uint8Array(NATIVE_W * NATIVE_H);
const staticShadeByWeather = {
  night: new Int8Array(NATIVE_W * NATIVE_H),
  rain:  new Int8Array(NATIVE_W * NATIVE_H),
  day:   new Int8Array(NATIVE_W * NATIVE_H),
};

function hash2(x, y) {
  let n = (x * 374761393 + y * 668265263) ^ 0x5bf03635;
  n = (n ^ (n >> 13)) * 1274126177;
  return ((n ^ (n >> 16)) >>> 0) / 4294967296;
}


function bakeStaticRoomCache() {
  const ctx = staticBgCanvas.getContext('2d');
  ctx.imageSmoothingEnabled = false;
  ctx.clearRect(0, 0, NATIVE_W, NATIVE_H);
  staticWallAo.fill(0);

  // 1. Organic textured floor tiles per zone
  for (let r = 0; r < ROWS; r++) {
    for (let c = 0; c < COLS; c++) {
      const x = c * TILE;
      const y = r * TILE;
      const h = hash2(c, r);
      const tileType = floorLayer.data[r * COLS + c];

      if (tileType === 2) {
        // Engineering Floor: warm wood planks with deterministic grain, tone shifts & nailheads
        const tone = h < 0.25 ? PAL.woodMid : (h > 0.8 ? PAL.woodHi : PAL.woodLt);
        px(ctx, x, y, TILE, TILE, tone);
        // Horizontal plank seams every 4px
        for (let py = 0; py < TILE; py += 4) {
          px(ctx, x, y + py, TILE, 1, PAL.woodDk);
          const jointX = Math.floor(hash2(c * 7 + py, r * 3) * 12) + 2;
          px(ctx, x + jointX, y + py + 1, 1, 3, PAL.woodDk);
          px(ctx, x + jointX + 1, y + py + 2, 1, 1, PAL.woodSh); // nailhead
        }
        // Occasional wood grain scuff
        if (h > 0.65 && h < 0.78) {
          px(ctx, x + 3, y + 6, 5, 1, PAL.woodMid);
          px(ctx, x + 4, y + 7, 3, 1, PAL.woodDk);
        }
      } else if (tileType === 3) {
        // War Room: woven indigo studio carpet with subtle crosshatch
        px(ctx, x, y, TILE, TILE, (c + r) % 2 === 0 ? PAL.navy : PAL.navyDk);
        for (let py = 1; py < TILE; py += 4) {
          for (let pxX = 1; pxX < TILE; pxX += 4) {
            px(ctx, x + pxX, y + py, 1, 1, PAL.navyLt);
          }
        }
      } else if (tileType === 4) {
        // QA & Server Bay: raised technical steel floor tiles + occasional micro-cracks
        px(ctx, x, y, TILE, TILE, PAL.plumDk);
        px(ctx, x + 1, y + 1, TILE - 2, TILE - 2, PAL.plum);
        px(ctx, x + 2, y + 2, 2, 2, PAL.slate);
        px(ctx, x + TILE - 4, y + TILE - 4, 2, 2, PAL.void);
        if (h > 0.82) {
          px(ctx, x + 5, y + 7, 4, 1, PAL.void);
          px(ctx, x + 8, y + 8, 2, 1, PAL.void);
        }
      } else if (tileType === 5) {
        // Break Room: warm checkered cafe tiles + occasional espresso ring stain
        const isLt = (c + r) % 2 === 0;
        px(ctx, x, y, TILE, TILE, isLt ? PAL.tileLt : PAL.tileDk);
        px(ctx, x, y, TILE, 1, PAL.stone);
        px(ctx, x, y, 1, TILE, PAL.stone);
        if (c === 3 && r === 11) {
          // Espresso cup ring stain
          px(ctx, x + 6, y + 6, 4, 1, PAL.woodMid);
          px(ctx, x + 5, y + 7, 1, 2, PAL.woodMid);
          px(ctx, x + 10, y + 7, 1, 2, PAL.woodMid);
          px(ctx, x + 6, y + 9, 4, 1, PAL.woodMid);
        }
      } else {
        px(ctx, x, y, TILE, TILE, PAL.void);
      }
    }
  }

  // 2. Static Floor Decals (rugs, floor cables, welcome mat, hazard stripes)
  for (const d of FLOOR_DECALS) {
    if (d.animated) continue;
    const x = d.x * TILE, y = d.y * TILE;
    if (d.type === 'rug_eng') {
      const w = d.w * TILE, h = d.h * TILE;
      px(ctx, x + 2, y + 2, w - 4, h - 4, PAL.navyDk);
      px(ctx, x + 4, y + 4, w - 8, h - 8, PAL.navy);
      px(ctx, x + 6, y + 6, w - 12, h - 12, PAL.navyLt);
      px(ctx, x + 8, y + 8, w - 16, h - 16, PAL.navy);
    } else if (d.type === 'rug_break') {
      const w = d.w * TILE, h = d.h * TILE;
      px(ctx, x, y + 2, w, h - 4, PAL.terraSh);
      px(ctx, x + 2, y + 4, w - 4, h - 8, PAL.terraDk);
      px(ctx, x + 5, y + 7, w - 10, h - 14, PAL.terra);
      px(ctx, x + 7, y + 9, w - 14, h - 18, PAL.amberDk);
      // Woven tassels left/right
      for (let ty = y + 4; ty < y + h - 4; ty += 3) {
        px(ctx, x - 2, ty, 2, 1, PAL.cream);
        px(ctx, x + w, ty, 2, 1, PAL.cream);
      }
    } else if (d.type === 'cable_h') {
      px(ctx, x, y + 7, d.len * TILE, 2, PAL.ink);
      px(ctx, x, y + 7, d.len * TILE, 1, PAL.plum);
    } else if (d.type === 'cable_v') {
      px(ctx, x + 7, y, 2, d.len * TILE, PAL.ink);
      px(ctx, x + 7, y, 1, d.len * TILE, PAL.plum);
    } else if (d.type === 'mat') {
      px(ctx, x + 2, y + 2, d.w * TILE - 4, d.h * TILE - 4, PAL.woodDk);
      px(ctx, x + 3, y + 3, d.w * TILE - 6, d.h * TILE - 6, PAL.amberDk);
      px(ctx, x + 5, y + 6, d.w * TILE - 10, 2, PAL.cream);
    } else if (d.type === 'hazard_v') {
      for (let i = 0; i < d.len * TILE; i += 4) {
        px(ctx, x + 12, y + i, 3, 2, PAL.amber);
        px(ctx, x + 12, y + i + 2, 3, 2, PAL.ink);
      }
    }
  }

  // 3. 2-Tile Tall North Back Wall (Crown Molding + Upper Plaster + Chair Rail + Wood Wainscot)
  for (let c = 1; c < COLS - 1; c++) {
    const x = c * TILE;
    const isWar = c >= 14;
    // Top crown molding & upper plaster (rows 0..19)
    px(ctx, x, 0, TILE, 3, PAL.void);
    px(ctx, x, 3, TILE, 2, PAL.slate);
    px(ctx, x, 5, TILE, 15, isWar ? PAL.navy : PAL.plum);
    px(ctx, x, 5, TILE, 1, isWar ? PAL.navyLt : PAL.slate);
    // Chair rail trim (rows 20..21)
    px(ctx, x, 20, TILE, 1, PAL.cream);
    px(ctx, x, 21, TILE, 1, PAL.woodLt);
    // Lower wood wainscoting (rows 22..29) + paneling seams
    px(ctx, x, 22, TILE, 8, isWar ? PAL.navyDk : PAL.woodDk);
    px(ctx, x + 2, 23, TILE - 4, 6, isWar ? PAL.navy : PAL.woodMid);
    px(ctx, x + 3, 24, TILE - 6, 4, isWar ? PAL.navyDk : PAL.woodDk);
    // Baseboard (rows 30..31)
    px(ctx, x, 30, TILE, 1, PAL.woodSh);
    px(ctx, x, 31, TILE, 1, PAL.ink);
    // Top-left directional wall shadow cast down below North wall (3px hard edge + 1px dither)
    for (let py = 32; py < 36; py++) {
      for (let pxX = x; pxX < x + TILE; pxX++) {
        if (py < 34) staticWallAo[py * NATIVE_W + pxX] = 2;
        else if (py === 34) staticWallAo[py * NATIVE_W + pxX] = 1;
        else if (((pxX + py) & 1) === 0) staticWallAo[py * NATIVE_W + pxX] = 1;
      }
    }
  }

  // 4. Perimeter Side/South Walls & Interior Partitions (with 3/4 wall tops + front face)
  for (let r = 0; r < ROWS; r++) {
    for (let c = 0; c < COLS; c++) {
      if (grid[r][c] !== 1) continue;
      if (r < 2 && c > 0 && c < COLS - 1) continue; // North back wall already painted
      const x = c * TILE;
      const y = r * TILE;
      const belowWalkable = r + 1 < ROWS && grid[r + 1][c] !== 1;
      const rightWalkable = c + 1 < COLS && grid[r][c + 1] !== 1;
      px(ctx, x, y, TILE, TILE, PAL.void);
      px(ctx, x + 1, y + 1, TILE - 2, TILE - 2, PAL.plumDk);
      if (belowWalkable) {
        px(ctx, x, y + 6, TILE, 2, PAL.slate);
        px(ctx, x, y + 8, TILE, 7, PAL.plum);
        px(ctx, x, y + 15, TILE, 1, PAL.ink);
        // Directional shadow cast down + right under partition walls
        for (let py = y + 16; py < Math.min(NATIVE_H, y + 19); py++) {
          for (let pxX = x + 1; pxX < Math.min(NATIVE_W, x + TILE + 2); pxX++) {
            staticWallAo[py * NATIVE_W + pxX] = Math.max(staticWallAo[py * NATIVE_W + pxX], 1);
          }
        }
      }
      if (rightWalkable && r >= 2) {
        // Top-left light casts crisp right-edge shadow off vertical walls
        for (let py = y + 2; py < Math.min(NATIVE_H, y + TILE + 2); py++) {
          for (let pxX = x + TILE; pxX < Math.min(NATIVE_W, x + TILE + 3); pxX++) {
            staticWallAo[py * NATIVE_W + pxX] = Math.max(staticWallAo[py * NATIVE_W + pxX], 1);
          }
        }
      }
    }
  }

  // 5. Static Wall Decor (Posters & Whiteboard Frame on 2-tile wall)
  for (const w of WALL_OBJECTS) {
    if (w.animated) continue;
    const x = w.x * TILE, y = w.y * TILE;
    if (w.type === 'poster_code') {
      px(ctx, x + 2, y + 6, 12, 14, PAL.ink);
      px(ctx, x + 3, y + 7, 10, 12, PAL.navyDk);
      px(ctx, x + 5, y + 9, 6, 2, PAL.greenHi);
      px(ctx, x + 5, y + 12, 4, 1, PAL.cyan);
      px(ctx, x + 5, y + 14, 6, 1, PAL.gold);
      px(ctx, x + 5, y + 16, 3, 1, PAL.pink);
    } else if (w.type === 'poster_dag') {
      px(ctx, x + 2, y + 7, 12, 13, PAL.ink);
      px(ctx, x + 3, y + 8, 10, 11, PAL.purpSh);
      px(ctx, x + 4, y + 10, 3, 3, PAL.purpHi);
      px(ctx, x + 7, y + 11, 2, 1, PAL.cream);
      px(ctx, x + 9, y + 9, 3, 3, PAL.greenHi);
      px(ctx, x + 9, y + 14, 3, 3, PAL.cyan);
    } else if (w.type === 'whiteboard') {
      const ww = w.w * TILE;
      px(ctx, x + 2, y + 6, ww - 4, 20, PAL.slate);
      px(ctx, x + 3, y + 7, ww - 6, 18, PAL.white);
      px(ctx, x + 5, y + 9, 14, 5, PAL.purpHi);
      px(ctx, x + 21, y + 11, 6, 1, PAL.ink);
      px(ctx, x + 28, y + 9, 14, 5, PAL.cyan);
      px(ctx, x + 44, y + 11, 4, 1, PAL.ink);
      px(ctx, x + 49, y + 9, 9, 5, PAL.greenHi);
      // Sticky notes & marker tray
      px(ctx, x + 6, y + 17, 5, 5, PAL.gold);
      px(ctx, x + 13, y + 17, 5, 5, PAL.pink);
      px(ctx, x + 20, y + 17, 5, 5, PAL.cyan);
      px(ctx, x + 4, y + 25, ww - 8, 2, PAL.plum);
      px(ctx, x + 10, y + 24, 4, 1, PAL.terraLt);
      px(ctx, x + 16, y + 24, 4, 1, PAL.sky);
    } else if (w.type === 'poster_cat') {
      px(ctx, x + 3, y + 2, 10, 10, PAL.ink);
      px(ctx, x + 4, y + 3, 8, 8, PAL.cream);
      px(ctx, x + 6, y + 5, 4, 4, PAL.orange);
      px(ctx, x + 6, y + 4, 1, 1, PAL.orange);
      px(ctx, x + 9, y + 4, 1, 1, PAL.orange);
    }
  }

  // Pre-bake static shade buffers for night / rain / day (ambient + wall AO + static directional furniture shadows!)
  bakeStaticShadeCaches();
}

// Consistent top-left light -> hard-edged offset directional shadow down & right (+dx, +dy)
function stampDirectionalShadow(buf, x, y, w, h, dx = 3, dy = 3) {
  const x0 = Math.max(0, Math.floor(x + dx));
  const x1 = Math.min(NATIVE_W - 1, Math.ceil(x + w + dx));
  const y0 = Math.max(0, Math.floor(y + dy));
  const y1 = Math.min(NATIVE_H - 1, Math.ceil(y + h + dy));
  for (let py = y0; py < y1; py++) {
    const rowOff = py * NATIVE_W;
    for (let pxX = x0; pxX < x1; pxX++) {
      // Clip outermost 1px corner for crisp slanted parallelogram silhouette
      const atTip = (pxX === x1 - 1 && py === y0) || (pxX === x0 && py === y1 - 1);
      if (!atTip) buf[rowOff + pxX] += 1;
    }
  }
}

function bakeStaticShadeCaches() {
  const ambients = { night: 2, rain: 1, day: 0 };
  for (const [mode, amb] of Object.entries(ambients)) {
    const buf = staticShadeByWeather[mode];
    buf.fill(amb);
    for (let i = 0; i < staticWallAo.length; i++) {
      if (staticWallAo[i]) buf[i] += staticWallAo[i];
    }
    // Static directional cast shadows down & right for every solid piece of furniture
    for (const f of FURNITURE) {
      const fw = (f.w || 1) * TILE;
      const fh = (f.h || 1) * TILE;
      stampDirectionalShadow(buf, f.x * TILE + 1, f.y * TILE + 2, fw - 2, fh - 2, 3, 3);
    }
  }
}

// ANIMATED WALLS, BAKED SEL-OUT FURNITURE BLITS & CHARACTER RENDERING
function drawAnimatedWallsAndDecals(ctx) {
  // Static base trough for QA Fiber Conduits (luminous pulses drawn in post-shade emissive pass!)
  for (const d of FLOOR_DECALS) {
    if (!d.animated) continue;
    const x = d.x * TILE, y = d.y * TILE;
    if (d.type === 'conduit') {
      px(ctx, x, y + 7, d.w * TILE, 2, PAL.navyDk);
    } else if (d.type === 'conduit_v') {
      px(ctx, x + 7, y, 2, d.h * TILE, PAL.navyDk);
    }
  }

  // Animated 2-Tile Panoramic Windows (base frame + skyline), Wall Clock & Neon Sign Frame
  for (const w of WALL_OBJECTS) {
    if (!w.animated) continue;
    const x = w.x * TILE, y = w.y * TILE;

    if (w.type === 'window') {
      const ww = w.w * TILE;
      px(ctx, x + 1, y + 5, ww - 2, 22, PAL.ink);
      px(ctx, x + 2, y + 6, ww - 4, 20, PAL.slate);
      const skyTop = weatherMode === 'day' ? PAL.sky : (weatherMode === 'rain' ? PAL.navy : PAL.void);
      const skyBot = weatherMode === 'day' ? PAL.cyan : (weatherMode === 'rain' ? PAL.navyDk : PAL.navyDk);
      px(ctx, x + 3, y + 7, ww - 6, 10, skyTop);
      px(ctx, x + 3, y + 17, ww - 6, 8, skyBot);

      // City Skyline Silhouettes (lit city windows added in emissive pass so they stay bright!)
      for (let bx = x + 4; bx < x + ww - 6; bx += 7) {
        const bh = 6 + Math.floor(hash2(bx, w.x) * 8);
        px(ctx, bx, y + 25 - bh, 5, bh, weatherMode === 'day' ? PAL.blue : PAL.plumDk);
      }

      // Daytime drifting clouds
      if (weatherMode === 'day') {
        const cx = x + 4 + (Math.floor(simClock * 3 + w.x * 9) % Math.max(4, ww - 14));
        px(ctx, cx, y + 9, 8, 2, PAL.white);
        px(ctx, cx + 2, y + 8, 4, 1, PAL.white);
      }

      // Window mullions & sill
      for (let mx = x + TILE; mx < x + ww - 2; mx += TILE) {
        px(ctx, mx, y + 6, 1, 20, PAL.slate);
      }
      px(ctx, x + 1, y + 26, ww - 2, 2, PAL.stone);
    } else if (w.type === 'clock') {
      px(ctx, x + 4, y + 8, 8, 8, PAL.ink);
      px(ctx, x + 5, y + 9, 6, 6, PAL.white);
      px(ctx, x + 7, y + 10, 1, 3, PAL.ink);
      const sec = Math.floor(simClock) % 4;
      const hx = [1, 0, -1, 0][sec], hy = [0, 1, 0, -1][sec];
      px(ctx, x + 7 + hx, y + 12 + hy, 1, 1, PAL.terraLt);
    } else if (w.type === 'neon_coffee') {
      px(ctx, x + 2, y + 2, 26, 10, PAL.ink);
      px(ctx, x + 3, y + 3, 24, 8, PAL.purpSh);
    }
  }
}

function drawFurnitureItem(ctx, f) {
  const x = Math.round(f.x * TILE);
  const y = Math.round(f.y * TILE);

  // Animated 2-frame swaying plant selects plant_0 / plant_1 from baked furniture atlas
  let spriteKey = f.type;
  if (f.type === 'plant') {
    spriteKey = (Math.floor(simClock * 1.8 + f.x) % 2 === 0) ? 'plant_0' : 'plant_1';
  }

  const sp = FURN_SPRITES[spriteKey];
  if (sp) {
    ctx.drawImage(furnAtlas, sp.x, sp.y, sp.w, sp.h, x, y + sp.offY, sp.w, sp.h);
  }

  // Animated espresso steam wisps (non-emissive warm steam)
  if (f.type === 'coffee_bar') {
    const st = Math.floor(simClock * 4) % 4;
    px(ctx, x + 7, y - 6 - st, 1, 2, PAL.white);
    px(ctx, x + 10, y - 5 - ((st + 2) % 4), 1, 2, PAL.cream);
  }
}

function getAgentFrameKey(agent) {
  const blinking = agent.blinkTimer < 0;
  if (agent.path.length > 0) {
    const step = Math.floor(agent.walkPhase) % 4;
    const suffix = step === 0 ? 'idle' : (step === 1 ? 'walk1' : (step === 2 ? 'idle' : 'walk2'));
    return `${agent.facing}_${suffix}`;
  }
  if (['APPROVAL','VERIFY_APPROVAL'].includes(agent.state)) return 'approval_wave';
  if (agent.state === 'WAITING' && Math.floor(simClock * 0.5) % 2) return 'idle_phone';
  if (agent.state === 'READING') return 'reading';
  // Only use seated typing animation when actually at a desk seat!
  // At standing stations (Server Rack / Whiteboard), use standing work animation!
  if (working(agent)) {
    const animTick = Math.floor(simClock * 6 + agents.indexOf(agent)) % 2;
    if (isAgentAtDeskSeat(agent)) {
      return animTick === 0 ? 'sit_type1' : 'sit_type2';
    }
    return animTick === 0 ? 'stand_work1' : 'stand_work2';
  }
  if (['IDLE', 'SUCCEEDED'].includes(agent.state)) {
    const custom = idlePose(agent.prefs,simClock);
    if (custom) return custom;
    if (agent.idleAct === 'coffee') return blinking ? 'idle_coffee_blink' : 'idle_coffee';
    if (agent.idleAct === 'phone') return blinking ? 'idle_phone_blink' : 'idle_phone';
    if (agent.idleAct === 'stretch') return 'idle_stretch';
    if (agent.idleAct === 'special') return 'idle_special';
  }
  if (agent.facing === 'down' && blinking) return 'down_idle_blink';
  return `${agent.facing}_idle`;
}

function drawAgentSprite(ctx, agent) {
  const key = getAgentFrameKey(agent);
  const frame = atlasFrames[agent.id]?.[key] || atlasFrames[agent.id]?.down_idle;
  if (!frame) return;

  // Crisp 1-2px vertical hop (exact integer pixels, ZERO scaling blur!)
  const hopPx = agent.hopTimer > 0 ? Math.round(Math.sin((agent.hopTimer / 0.16) * Math.PI) * 2) : 0;
  const pxX = Math.round(agent.x * TILE);
  const pxY = Math.round(agent.y * TILE + 15 - 32 - hopPx);

  // Selection ground reticle (pure PAL)
  if (agent.id === selectedAgentId) {
    const rc = PAL.gold;
    const rx = Math.round(agent.x * TILE);
    const ry = Math.round(agent.y * TILE + 12);
    px(ctx, rx + 2, ry, 12, 1, rc);
    px(ctx, rx + 1, ry + 1, 1, 3, rc);
    px(ctx, rx + 14, ry + 1, 1, 3, rc);
    px(ctx, rx + 2, ry + 4, 12, 1, rc);
  }

  // Draw baked sprite (or pure PAL.white 1-frame flash silhouette on state pop)
  const sheet = agent.flashFrames > 0 ? flashAtlas : spriteAtlas;
  ctx.drawImage(sheet, frame.x, frame.y, 16, 32, pxX, pxY, 16, 32);

}

function drawOfficeCat(ctx) {
  const cx = Math.round(officeCat.x * TILE);
  const cy = Math.round(officeCat.y * TILE + 6);
  const tailWag = Math.round(Math.sin(officeCat.tailPhase));
  // Sleeping orange tabby pixel cat (selective woodSh outline)
  px(ctx, cx + 1, cy + 2, 10, 6, PAL.woodSh);
  px(ctx, cx + 2, cy + 3, 8, 4, PAL.orange);
  px(ctx, cx + 3, cy + 3, 2, 2, PAL.amber);
  px(ctx, cx + 7, cy + 3, 2, 2, PAL.amber);
  // Head + ears
  px(ctx, cx + 8, cy, 5, 5, PAL.woodSh);
  px(ctx, cx + 9, cy + 1, 3, 3, PAL.orange);
  px(ctx, cx + 9, cy, 1, 1, PAL.amber);
  px(ctx, cx + 11, cy, 1, 1, PAL.amber);
  px(ctx, cx + 10, cy + 2, 1, 1, officeCat.purrTimer > 0 ? PAL.pink : PAL.ink);
  // Tail
  px(ctx, cx - 1, cy + 4 + tailWag, 3, 2, PAL.amber);
}

// FAST STATIC-CACHED SHADE-TABLE PASS + POST-SHADE EMISSIVE PASS
const bufCanvas = document.createElement('canvas');
bufCanvas.width = NATIVE_W;
bufCanvas.height = NATIVE_H;
const bufCtx = bufCanvas.getContext('2d', { willReadFrequently: true });
bufCtx.imageSmoothingEnabled = false;
const mainCanvas = document.getElementById('officeCanvas');
const mainCtx = mainCanvas.getContext('2d');

const shadeBuf = new Int8Array(NATIVE_W * NATIVE_H);
const tintBuf = new Uint8Array(NATIVE_W * NATIVE_H);
const BAYER4 = [
  [ 0,  8,  2, 10],
  [12,  4, 14,  6],
  [ 3, 11,  1,  9],
  [15,  7, 13,  5]
];

function stampDitherLight(cx, cy, radius, strength, tintId = 0) {
  const x0 = Math.max(0, Math.floor(cx - radius));
  const x1 = Math.min(NATIVE_W - 1, Math.ceil(cx + radius));
  const y0 = Math.max(0, Math.floor(cy - radius));
  const y1 = Math.min(NATIVE_H - 1, Math.ceil(cy + radius));
  const r2 = radius * radius;
  for (let y = y0; y <= y1; y++) {
    const dy = y - cy;
    const rowOff = y * NATIVE_W;
    const bRow = BAYER4[y & 3];
    for (let x = x0; x <= x1; x++) {
      const dx = x - cx;
      const d2 = dx * dx + dy * dy;
      if (d2 >= r2) continue;
      const norm = 1 - Math.sqrt(d2) / radius; // 0..1
      const bThresh = (bRow[x & 3] + 0.5) / 16;
      const idx = rowOff + x;
      if (norm * strength > bThresh) {
        shadeBuf[idx] -= 1;
        if (norm * strength > 1.0 + bThresh) {
          shadeBuf[idx] -= 1;
          if (tintId && norm > 0.55) tintBuf[idx] = tintId;
        }
      }
    }
  }
}

function applyPaletteShadePass(ctx) {
  // 1. Instant memcpy of pre-baked static ambient + wall AO + static furniture shadows
  shadeBuf.set(staticShadeByWeather[weatherMode]);
  tintBuf.fill(0);

  // 2. Dynamic directional top-left cast shadows ONLY for moving agents & cat
  for (const ag of agents) {
    stampDirectionalShadow(shadeBuf, ag.x * TILE + 3, ag.y * TILE + 11, 10, 4, 2, 2);
  }
  stampDirectionalShadow(shadeBuf, officeCat.x * TILE + 1, officeCat.y * TILE + 10, 10, 4, 2, 2);

  // 3. Dynamic Bayer-dithered light pools
  if (weatherMode !== 'day') {
    stampDitherLight(12.5 * TILE, 2.2 * TILE, 54, 1.85, 1);  // Engineering floor lamp
    stampDitherLight(6.5 * TILE, 10.6 * TILE, 68, 1.95, 1);  // Break Room warm hanging lamp
    stampDitherLight(19 * TILE, 4.5 * TILE, 56, 1.5, 0);     // War Room overhead
    stampDitherLight(1.5 * TILE, 13.0 * TILE, 28, 1.4, 3);   // Retro Arcade cabinet glow
    stampDitherLight(21.5 * TILE, 11.0 * TILE, 42, 1.45, 4); // Server Bay cyan glow

    for (const d of DESKS) {
      const owner = seatedAt(d.seat.x, d.seat.y);
      const active = !!owner;
      if (active) {
        const tid = d.id === 'desk_1' ? 2 : (d.id === 'desk_2' ? 3 : 4);
        stampDitherLight((d.x + 0.8) * TILE, (d.y + 0.4) * TILE, 38, 1.9, tid);
      }
    }
  } else {
    // Daytime sunlight pools pouring from the 2-tile panoramic North windows
    stampDitherLight(6 * TILE, 2.8 * TILE, 48, 1.2, 1);
    stampDitherLight(11 * TILE, 2.8 * TILE, 48, 1.2, 1);
    stampDitherLight(21.5 * TILE, 2.8 * TILE, 36, 1.1, 1);
  }

  // 4. O(1) flat RGB666 palette-locked remap pass (zero Map lookups!)
  const img = ctx.getImageData(0, 0, NATIVE_W, NATIVE_H);
  const data = img.data;
  const len = NATIVE_W * NATIVE_H;
  for (let i = 0; i < len; i++) {
    const sh = shadeBuf[i];
    const tid = tintBuf[i];
    if (sh === 0 && tid === 0) continue;
    const p = i << 2;
    const palIdx = findPalIdxExact(data[p], data[p + 1], data[p + 2]);
    if (palIdx < 0) continue;

    let outIdx = palIdx;
    if (sh >= 2) outIdx = LUT_DOWN_2[palIdx];
    else if (sh === 1) outIdx = LUT_DOWN_1[palIdx];
    else if (sh <= -1 && tid > 0) outIdx = LUT_TINT[tid][palIdx];

    data[p]     = PAL_R[outIdx];
    data[p + 1] = PAL_G[outIdx];
    data[p + 2] = PAL_B[outIdx];
  }
  ctx.putImageData(img, 0, 0);
}

// POST-SHADE EMISSIVE PASS: Keeps all light sources & screens vivid against dark rooms!
function drawEmissivePass(ctx) {
  // 1. QA Fiber Optic Conduit Pulses
  const pulse = Math.floor(simClock * 8) % 8;
  for (const d of FLOOR_DECALS) {
    if (!d.animated) continue;
    const x = d.x * TILE, y = d.y * TILE;
    if (d.type === 'conduit') {
      for (let i = 0; i < d.w * TILE; i += 8) {
        px(ctx, x + ((i + pulse) % (d.w * TILE)), y + 7, 3, 2, PAL.cyan);
      }
    } else if (d.type === 'conduit_v') {
      for (let i = 0; i < d.h * TILE; i += 8) {
        px(ctx, x + 7, y + ((i + pulse) % (d.h * TILE)), 2, 3, PAL.cyan);
      }
    }
  }

  // 2. Window Skyline Lights, Twinkling Stars, Rain Streaks & Neon Coffee Sign
  for (const w of WALL_OBJECTS) {
    if (!w.animated) continue;
    const x = w.x * TILE, y = w.y * TILE;
    if (w.type === 'window') {
      const ww = w.w * TILE;
      if (weatherMode !== 'day') {
        for (let bx = x + 4; bx < x + ww - 6; bx += 7) {
          const bh = 6 + Math.floor(hash2(bx, w.x) * 8);
          if (Math.floor(simClock * 0.8 + bx) % 3 !== 0) {
            px(ctx, bx + 1, y + 25 - bh + 2, 1, 1, PAL.gold);
          }
          px(ctx, bx + 3, y + 25 - bh + 4, 1, 1, PAL.amber);
        }
        if (weatherMode === 'night') {
          if (Math.floor(simClock * 2 + w.x) % 2 === 0) px(ctx, x + 6, y + 9, 1, 1, PAL.gold);
          px(ctx, x + ww - 8, y + 11, 1, 1, PAL.cream);
        } else {
          for (const drop of raindrops) {
            if (drop.x >= x + 3 && drop.x <= x + ww - 4 && drop.y >= 7 && drop.y <= 23) {
              px(ctx, drop.x, drop.y, 1, 3, PAL.cyan);
            }
          }
        }
      }
    } else if (w.type === 'neon_coffee') {
      const on = Math.floor(simClock * 2.5) % 9 !== 0;
      px(ctx, x + 5, y + 5, 20, 1, on ? PAL.amber : PAL.amberDk);
      px(ctx, x + 7, y + 7, 16, 2, on ? PAL.gold : PAL.amberDk);
    }
  }

  // 3. Monitors, Server LEDs, Arcade Screen, Router LEDs, Kiosk & Lamp Bulbs
  for (const f of FURNITURE) {
    const x = f.x * TILE, y = f.y * TILE;
    if (f.type === 'desk' || f.type === 'desk_qa') {
      const owner = seatedAt(f.seat.x, f.seat.y);
      const isWorking = !!owner;
      const mx = x + 6, my = y - 3;
      const mw = f.type === 'desk_qa' ? 16 : 10;
      if (isWorking) {
        px(ctx, mx, my, mw, 6, PAL.navyDk);
        const scroll = Math.floor(simClock * 5) % 4;
        px(ctx, mx + 1, my + 1 + (scroll % 2), mw - 3, 1, f.monColor || PAL.greenHi);
        px(ctx, mx + 1, my + 3 - (scroll % 2), Math.max(3, mw - 5), 1, PAL.cyan);
        px(ctx, mx + 1, my + 4, mw - 2, 1, PAL.gold);
      } else {
        px(ctx, mx + mw - 2, my + 4, 1, 1, PAL.amber); // standby LED
      }
      if (f.type === 'desk_qa') {
        px(ctx, x + 29, y - 2, 10, 5, PAL.navyDk);
        const waveX = 30 + (Math.floor(simClock * 10) % 7);
        px(ctx, x + 30, y, 8, 1, PAL.greenMid);
        px(ctx, x + waveX, y - 1, 2, 2, PAL.greenHi);
      }
    } else if (f.type === 'server_rack') {
      const h = (f.h || 4) * TILE;
      for (let sy = y + 4; sy < y + h - 4; sy += 6) {
        const blink = Math.floor(simClock * 5 + sy) % 3;
        px(ctx, x + 5, sy + 1, 2, 2, blink === 0 ? PAL.greenHi : PAL.greenDk);
        px(ctx, x + 9, sy + 1, 2, 2, blink === 1 ? PAL.cyan : PAL.blue);
        px(ctx, x + 13, sy + 1, 2, 2, blink === 2 ? PAL.amber : PAL.amberDk);
      }
    } else if (f.type === 'arcade') {
      px(ctx, x + 4, y - 6, 8, 2, PAL.gold); // lit marquee
      px(ctx, x + 3, y - 2, 10, 8, PAL.navyDk);
      const pPos = Math.floor(simClock * 6) % 6;
      px(ctx, x + 4 + pPos, y, 2, 2, PAL.greenHi);
      px(ctx, x + 11 - pPos, y + 3, 2, 2, PAL.pink);
      px(ctx, x + 7, y + 2, 1, 1, PAL.gold);
    } else if (f.type === 'router_table') {
      const wifiOn = Math.floor(simClock * 4) % 2 === 0;
      px(ctx, x + 5, y + 2, 1, 1, wifiOn ? PAL.greenHi : PAL.greenMid);
      px(ctx, x + 8, y + 2, 1, 1, wifiOn ? PAL.cyan : PAL.sky);
    } else if (f.type === 'kiosk') {
      px(ctx, x + 4, y - 1, 8, 8, PAL.navyDk);
      px(ctx, x + 5, y + 1, 6, 1, PAL.greenHi);
      px(ctx, x + 5, y + 3, 4, 1, PAL.cyan);
      px(ctx, x + 5, y + 5, 5, 1, PAL.gold);
    } else if (f.type === 'floor_lamp' && weatherMode !== 'day') {
      px(ctx, x + 5, y - 4, 6, 3, PAL.gold);
      px(ctx, x + 6, y - 3, 4, 1, PAL.white);
    }
  }

  // Hanging lamp glowing core at night/rain
  if (weatherMode !== 'day') {
    px(ctx, 6 * TILE + 5, Math.round(9.2 * TILE) - 4, 6, 2, PAL.gold);
    px(ctx, 6 * TILE + 6, Math.round(9.2 * TILE) - 3, 4, 1, PAL.white);
  }

  // 4. Small Life Details: Screen Reflections on Glasses, Phone/Tablet/Scanner Glows, Music Notes & Sunbeam Dust Motes!
  for (const ag of agents) {
    const key = getAgentFrameKey(ag);
    const hopPx = ag.hopTimer > 0 ? Math.round(Math.sin((ag.hopTimer / 0.16) * Math.PI) * 2) : 0;
    const ax = Math.round(ag.x * TILE);
    const ay = Math.round(ag.y * TILE + 15 - 32 - hopPx);

    // Glowing phone / sketch tablet / QA scanner screens
    if (key === 'idle_phone' || key === 'idle_phone_blink') {
      px(ctx, ax + 7, ay + 16, 2, 2, PAL.cyan);
      if (ag.hasGlasses && Math.floor(simClock * 3) % 2 === 0) {
        // Screen reflection glint on glasses!
        px(ctx, ax + 5, ay + 7, 1, 1, PAL.cyan);
        px(ctx, ax + 10, ay + 7, 1, 1, PAL.cyan);
      }
    } else if (key === 'idle_special') {
      if (ag.preset === 'ada') {
        px(ctx, ax + 6, ay + 16, 4, 2, PAL.cyan);
        px(ctx, ax + 7, ay + 17, 2, 1, PAL.white);
        if (Math.floor(simClock * 4) % 2 === 0) px(ctx, ax + 5, ay + 6, 1, 1, PAL.cyan);
      } else if (ag.preset === 'devon') {
        // Tiny floating pixel music note above headphones!
        const ny = ay - 3 - (Math.floor(simClock * 3) % 3);
        px(ctx, ax + 12, ny, 2, 2, PAL.greenHi);
        px(ctx, ax + 13, ny - 2, 1, 2, PAL.greenHi);
        px(ctx, ax + 14, ny - 2, 1, 1, PAL.cyan);
      } else if (ag.preset === 'quinn') {
        px(ctx, ax + 13, ay + 13, 1, 1, Math.floor(simClock * 6) % 2 === 0 ? PAL.greenHi : PAL.cyan);
        if (Math.floor(simClock * 4) % 2 === 0) px(ctx, ax + 10, ay + 6, 1, 1, PAL.greenHi);
      }
    }
  }

  // Daytime drifting dust motes in the North sunbeams
  if (weatherMode === 'day') {
    for (const m of dustMotes) {
      const bright = Math.sin(simClock * 3 + m.phase) > 0;
      px(ctx, m.x, m.y, 1, 1, bright ? PAL.gold : PAL.cream);
    }
  }
}


function drawBoard(ctx) {
  if (!whiteboard.length) return;
  const points = new Map();
  const levels = new Map();
  const depth = s => {
    if (levels.has(s.task_id)) return levels.get(s.task_id);
    levels.set(s.task_id,0);
    const parents = whiteboard.filter(t => s.depends_on?.includes(t.task_id));
    const d = parents.length ? 1+Math.max(...parents.map(depth)) : 0;
    levels.set(s.task_id,d);
    return d;
  };
  const max = Math.max(...whiteboard.map(depth));
  px(ctx,275,7,58,17,PAL.white);
  for (const t of whiteboard) {
    const row = whiteboard.filter(other=>depth(other)===depth(t));
    const x = max ? 279+Math.round(depth(t)*49/max) : 303;
    const y = 7+Math.floor((row.indexOf(t)+0.5)*17/row.length);
    points.set(t.task_id,{x,y});
  }
  for (const task of whiteboard) {
    const to = points.get(task.task_id);
    for (const parent of task.depends_on || []) {
      const from = points.get(parent);
      if (!from) continue;
      for (let x=from.x; x<to.x; x++)
        px(ctx,x,Math.round(from.y+(to.y-from.y)*(x-from.x)/(to.x-from.x)),1,1,PAL.stone);
    }
  }
  for (const task of whiteboard) {
    const {x,y} = points.get(task.task_id);
    const color = ({SUCCEEDED:PAL.greenMid, BLOCKED:PAL.terra, FAILED:PAL.terra, RUNNING:PAL.blue,
      PAUSED_QUOTA:PAL.orange, VERIFICATION_GATE:PAL.purpMid})[task.status] || PAL.slate;
    px(ctx,x-2,y-1,4,whiteboard.length>5?2:3,color);
  }
}

function drawSpeech(ctx) {
  if (!bubbles) return;
  const occupied = [];
  for (const a of [...agents].sort((a,b)=>Number(b.id===selectedAgentId)-Number(a.id===selectedAgentId))) {
    if (!a.speech || (a.id !== selectedAgentId && !working(a) && a.state !== 'PAUSED_QUOTA')) continue;
    const x = Math.max(44,Math.min(340,Math.round((a.x+0.5)*TILE)));
    const nearBoard = x > 254 && a.y <= 3.5;
    const y = nearBoard ? 25 : Math.max(7,Math.round(a.y*TILE-35));
    if (occupied.some(p=>Math.abs(p.x-x)<82 && Math.abs(p.y-y)<15)) continue;
    occupied.push({x,y});
    px(ctx,x-2,y+4,5,2,PAL.ink);
    px(ctx,x,y+6,2,2,PAL.ink);
    drawPixelText(ctx,a.speech,x,y,PAL.ink,PAL.white,PAL.ink);
    px(ctx,x-1,y+3,3,2,PAL.white);
  }
}

function renderOffice() {
  bufCtx.imageSmoothingEnabled = false;

  // 1. Blit static cached background (floor, scuffs, rugs, 2-tile back wall, posters)
  bufCtx.drawImage(staticBgCanvas, 0, 0);

  // 2. Animated floor conduit base, skyline windows & clock
  drawAnimatedWallsAndDecals(bufCtx);
  drawBoard(bufCtx);

  // 3. Optional crisp pixel A* path preview dots
  if (selectedAgentId) {
    for (const ag of agents) {
      if (ag.id !== selectedAgentId || !ag.path.length) continue;
      for (const step of ag.path) {
        px(bufCtx, step.x * TILE + 7, step.y * TILE + 7, 2, 2, ag.accent);
      }
    }
  }

  // 4. Unified Y-sorted draw queue (furniture, empty chairs, agents, cat, seated chair backs)
  const drawQueue = [];
  for (const f of FURNITURE) {
    drawQueue.push({ sortY: (f.y + (f.h || 1)) * TILE, draw: () => drawFurnitureItem(bufCtx, f) });
  }
  // Empty office chairs drawn behind walkers whenever the desk seat is unoccupied!
  for (const fa of FURNITURE_ABOVE) {
    if (fa.type !== 'chair_back') continue;
    const owner = seatedAt(fa.x, fa.y);
    const isSeated = owner && owner.state !== 'READING' && owner.facing === 'up';
    if (!isSeated) {
      drawQueue.push({
        sortY: fa.y * TILE + 2,
        draw: () => {
          const sp = FURN_SPRITES.chair_empty;
          if (sp) bufCtx.drawImage(furnAtlas, sp.x, sp.y, sp.w, sp.h, fa.x * TILE, fa.y * TILE, sp.w, sp.h);
        }
      });
    } else {
      // Foreground chair backrest overlaps seated character ONLY when seated!
      drawQueue.push({ sortY: (fa.y + 1) * TILE + 2, draw: () => drawFurnitureItem(bufCtx, fa) });
    }
  }
  for (const ag of agents) {
    drawQueue.push({ sortY: (ag.y + 1) * TILE - 1, draw: () => drawAgentSprite(bufCtx, ag) });
  }
  drawQueue.push({ sortY: (officeCat.y + 0.9) * TILE, draw: () => drawOfficeCat(bufCtx) });
  for (const fa of FURNITURE_ABOVE) {
    if (fa.type === 'hanging_lamp') {
      drawQueue.push({ sortY: NATIVE_H + 10, draw: () => drawFurnitureItem(bufCtx, fa) });
    }
  }
  drawQueue.sort((a, b) => a.sortY - b.sortY);
  for (const item of drawQueue) item.draw();

  // 5. Fast static-cached Bayer dithered shade-table lighting pass
  applyPaletteShadePass(bufCtx);

  // 6. Post-shade Emissive Pass (glowing monitors, LEDs, neon, arcade, dust motes, glasses glint!)
  drawEmissivePass(bufCtx);
  for (let i=0; i<lights.length; i++)
    px(bufCtx,342,148+i*9,15,3,({ok:PAL.greenHi, low:PAL.gold, empty:PAL.terraLt})[lights[i]] || PAL.stone);

  // 7. Luminous unshaded pixel emotes, cat ZZZ & particles
  for (const ag of agents) {
    const ek = getAgentEmoteKey(ag);
    if (ek && emoteFrames[ek]) {
      const ef = emoteFrames[ek];
      const bob = Math.round(Math.sin(simClock * 6 + agents.indexOf(ag)) * 1.5);
      const ex = Math.round(ag.x * TILE);
      const ey = Math.round(ag.y * TILE - 32 + bob);
      bufCtx.drawImage(spriteAtlas, ef.x, ef.y, ef.w, ef.h, ex, ey, 16, 16);
    }
  }
  if (officeCat.purrTimer > 0 && emoteFrames.heart) {
    const ef = emoteFrames.heart;
    bufCtx.drawImage(spriteAtlas, ef.x, ef.y, ef.w, ef.h, Math.round(officeCat.x * TILE), Math.round(officeCat.y * TILE - 12), 16, 16);
  } else {
    // Gentle floating "ZZZ" above the sleeping office cat!
    const zStep = Math.floor(simClock * 1.6) % 3;
    const zStr = zStep === 0 ? 'Z' : (zStep === 1 ? 'ZZ' : 'ZZZ');
    const zy = Math.round(officeCat.y * TILE + 1 - zStep * 2);
    drawPixelText(bufCtx, zStr, Math.round(officeCat.x * TILE + 12), zy, PAL.cream, null, null, PAL.ink);
  }
  for (const p of particles) {
    px(bufCtx, p.x * TILE, p.y * TILE, p.size, p.size, p.color);
  }

  drawTransfers(bufCtx);

  // 8. In-Buffer 4×5 Bitmap Pixel Typography (strictly on native 384×240 grid, 100% PAL-locked!)
  if (showRoomLabels) {
    const zones = [
      { text: 'ENGINEERING', x: 7.0, y: 2.35 },
      { text: 'WAR ROOM',    x: 19.0, y: 4.8 },
      { text: 'BREAK ROOM',  x: 6.5, y: 9.55 },
      { text: 'QA & SERVERS',x: 18.2, y: 8.55 },
    ];
    for (const z of zones) {
      drawPixelText(bufCtx, z.text, z.x * TILE, z.y * TILE, PAL.cream, PAL.ink, PAL.slate);
    }
  }

  for (const ag of agents) {
    const nx = (ag.x + 0.5) * TILE;
    const ny = (ag.y + 1.32) * TILE;
    const overlap = agents.some(other => other !== ag && Math.abs(other.x-ag.x) < 2.3 &&
      Math.abs(other.y-ag.y) < 0.55 && (other.id === selectedAgentId || agents.indexOf(other) < agents.indexOf(ag)));
    if (overlap && ag.id !== selectedAgentId) continue;
    const tagColor = ag.id === selectedAgentId ? PAL.gold : ag.accent;
    const tx = Math.round(Math.max(24, Math.min(NATIVE_W-24, nx)));
    if (ag.useBitmap) drawPixelText(bufCtx, ag.tag, tx, ny, tagColor, PAL.ink);
    else {
      // Let the browser shape names the built-in Latin bitmap font cannot draw.
      bufCtx.save();
      bufCtx.font = 'bold 9px sans-serif';
      bufCtx.textAlign = 'center';
      const width = Math.min(44,Math.ceil(bufCtx.measureText(ag.tag).width))+4;
      px(bufCtx,tx-Math.floor(width/2),Math.round(ny)-6,width,12,PAL.ink);
      bufCtx.fillStyle = tagColor;
      bufCtx.fillText(ag.tag,tx,Math.round(ny)+3,44);
      bufCtx.restore();
    }
  }

  drawSpeech(bufCtx);

  // 10. Crisp Exact Integer-Pixel Blit to Main Canvas
  mainCtx.imageSmoothingEnabled = false;
  mainCtx.clearRect(0, 0, mainCanvas.width, mainCanvas.height);
  mainCtx.drawImage(bufCanvas, 0, 0, NATIVE_W, NATIVE_H, 0, 0, mainCanvas.width, mainCanvas.height);
}

const emotes = {
  APPROVAL:'approval', VERIFY_APPROVAL:'approval', PAUSED_QUOTA:'quota', FROZEN:'quota',
  PLANNING:'idea',
  CODING:'code', RUNNING_TOOL:'code', REVIEWING:'code', BLOCKED:'approval', FAILED:'approval', DENIED:'approval', SETUP_ERROR:'approval',
  WAITING:'sweat', HELD:'sweat', OVERLOAD_BACKOFF:'sweat', CRASH_RECOVERY:'sweat',
  VERIFYING:'code', GATE:'code', READING:'idea',
};
function getAgentEmoteKey(a) {
  return a.hopTimer > 0 ? 'check' : emotes[a.state];
}

// The folder travels independently of both workers. Multiple sources can share a role.
const transfers = [];
function drawTransfers(ctx) {
  for (let i = transfers.length - 1; i >= 0; i--) {
    const t = transfers[i], target = getAgent(t.to), source = getAgent(t.from) || target;
    const fraction = (simClock - t.start) / 1.2;
    if (!target || fraction > 1) { transfers.splice(i,1); continue; }
    if (fraction < 0) continue;
    const x = (source.x + (target.x - source.x) * fraction) * TILE;
    const y = (source.y + (target.y - source.y) * fraction) * TILE;
    const frame = emoteFrames.handoff;
    ctx.drawImage(spriteAtlas, frame.x, frame.y, 16, 16, Math.round(x),
      Math.max(0, Math.round(y - 16 - 32 * Math.sin(fraction * Math.PI))), 16, 16);
  }
}

function animateEffects(effects) {
  let offset = 0;
  for (const effect of effects) {
    const agent = getAgent(effect.to);
    if (!agent) continue;
    if (effect.kind === 'done') {
      if (agent.prefs.celebrate === 'quiet') continue;
      if (agent.prefs.celebrate !== 'confetti') celebrate(agent);
      if (agent.prefs.celebrate !== 'jump') spawnCelebration(agent.x, agent.y);
      playSfx('done');
    } else if (effect.kind === 'handoff' && transfers.length < 16) {
      if (!offset) playSfx('handoff');
      transfers.push({...effect, start:simClock + offset});
      offset += 0.24;
    }
  }
}

let atlasKey, frame, lastTime, moving;
function tick(now) {
  if (!moving) return;
  if (now - lastTime >= 1000 / 20 - 1) {
    advance(Math.min(0.12, (now - lastTime) / 1000));
    lastTime = now;
    renderOffice();
  }
  frame = requestAnimationFrame(tick);
}

function clearEffects() {
  particles.length = transfers.length = 0;
  officeCat.purrTimer = 0;
}

export function stop() {
  moving = false;
  cancelAnimationFrame(frame);
  agents = [];
  clearEffects();
}

export function paint(people, selected, settings, effects, reset) {
  const key = JSON.stringify(people.map(a => [a.id, a.preset, a.hair, a.shirt, a.hasGlasses, a.hasHeadphones]));
  if (key !== atlasKey) {
    bakeSpriteAtlas(people);
    atlasKey = key;
  }
  whiteboard = settings.tasks || [];
  bubbles = settings.bubbles;
  lights = settings.lights || [];
  selectedAgentId = selected;
  weatherMode = settings.weather;
  showRoomLabels = settings.labels;
  if (reset || !settings.motion) clearEffects();
  const destinations = seats(people);
  agents = people.map(person => {
    const dest = destinations.get(person.id);
    const old = !reset && getAgent(person.id);
    const a = old || { ...dest, path:[], blinkTimer:Math.random()*3, walkPhase:0,
      idleAct:'coffee', idleActTimer:1+Math.random()*3, hopTimer:0, flashFrames:0 };
    Object.assign(a, person);
    if (!settings.motion) {
      Object.assign(a, dest, {path:[], flashFrames:0, hopTimer:0, blinkTimer:2});
    } else if (a.dest?.x !== dest.x || a.dest.y !== dest.y) {
      a.path = findPathAStar(a.x, a.y, dest.x, dest.y);
      if (!a.path.length) Object.assign(a, dest);
    }
    a.dest = dest;
    if (!a.path.length) a.facing = working(a) ? 'up' : 'down';
    return a;
  });
  if (settings.motion) animateEffects(effects);
  renderOffice();
  if (settings.motion !== moving) {
    moving = settings.motion;
    cancelAnimationFrame(frame);
    lastTime = performance.now();
    if (moving) frame = requestAnimationFrame(tick);
  }
}

export function portrait(canvas, id) {
  const f = atlasFrames[id]?.down_idle;
  if (!f) return;
  const ctx = canvas.getContext('2d');
  ctx.clearRect(0,0,16,16);
  ctx.drawImage(spriteAtlas, f.x, f.y, 16, 16, 0, 0, 16, 16);
}

export function hit(clientX, clientY, click = false) {
  const rect = mainCanvas.getBoundingClientRect();
  const x = (clientX-rect.left) / rect.width * COLS;
  const y = (clientY-rect.top) / rect.height * ROWS;
  const agent = agents.find(a => Math.abs(x - a.x - 0.5) < 0.65 && y > a.y-1.1 && y < a.y+1.4);
  if (agent) return agent.id;
  if (click && Math.abs(x-officeCat.x-0.5) < 0.8 && Math.abs(y-officeCat.y-0.6) < 0.7) {
    if (moving) officeCat.purrTimer = 2;
    playSfx('meow');
  }
}

export function roomAt(clientX,clientY) {
  const rect = mainCanvas.getBoundingClientRect();
  const x = (clientX-rect.left)/rect.width*COLS, y = (clientY-rect.top)/rect.height*ROWS;
  if (x>=17 && x<21 && y<2) return 'tasks';
  if (x>=17 && x<21 && y>=4 && y<6) return 'links';
  if (x>=21 && x<23 && y>=9 && y<13) return 'capacity';
  if (x>=15 && x<18 && y>=9 && y<11) return 'checks';
  if (x>=15 && x<16 && y>=2 && y<3) return 'runs';
  if (y>=3 && y<5 && ((x>=3 && x<5)||(x>=8 && x<10))) return 'activity';
  if (x>=1 && x<4 && y>=9 && y<12) return 'capacity';
}

export function resize() {
  const dpr = window.devicePixelRatio || 1;
  const available = mainCanvas.parentElement.clientWidth;
  const scale = Math.max(1, Math.floor(available * dpr / NATIVE_W));
  mainCanvas.width = NATIVE_W * scale;
  mainCanvas.height = NATIVE_H * scale;
  mainCanvas.style.width = Math.min(available, mainCanvas.width / dpr) + 'px';
  renderOffice();
}

bakeStaticRoomCache();
