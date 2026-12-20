// Adapted from the supplied AgentHQ pixel office.
import {PAL, px} from './palette.js';

// BAKED SELECTIVE-OUTLINE FURNITURE SPRITE ATLAS (384×96)
const FURN_ATLAS_W = 384;
const FURN_ATLAS_H = 96;
const furnAtlas = document.createElement('canvas');
furnAtlas.width = FURN_ATLAS_W;
furnAtlas.height = FURN_ATLAS_H;
const FURN_SPRITES = {};

// Helper: rounded chamfered pixel box with selective outline + top highlight bevel
function drawSelBox(ctx, x, y, w, h, outCol, fillCol, hiCol, shCol) {
  // Outer chamfered silhouette (clips 4 outer corner pixels for organic 16-bit feel)
  px(ctx, x + 1, y, w - 2, h, outCol);
  px(ctx, x, y + 1, w, h - 2, outCol);
  // Interior fill
  if (w > 2 && h > 2) px(ctx, x + 1, y + 1, w - 2, h - 2, fillCol);
  if (hiCol && w > 4) px(ctx, x + 2, y + 1, w - 4, 1, hiCol);
  if (shCol && w > 4 && h > 3) px(ctx, x + 2, y + h - 2, w - 4, 1, shCol);
}

function bakeFurnitureAtlas() {
  const ctx = furnAtlas.getContext('2d');
  ctx.imageSmoothingEnabled = false;
  ctx.clearRect(0, 0, FURN_ATLAS_W, FURN_ATLAS_H);

  const reg = (name, x, y, w, h, offY = 0) => {
    FURN_SPRITES[name] = { x, y, w, h, offY };
  };

  // 1. Engineering Desk (32×22, offY=-6)
  {
    const ox = 0, oy = 0;
    reg('desk', ox, oy, 32, 22, -6);
    // 3/4 Chamfered wooden desk body (woodSh sel-out)
    drawSelBox(ctx, ox, oy + 6, 32, 16, PAL.woodSh, PAL.woodDk, PAL.woodHi, PAL.woodSh);
    px(ctx, ox + 1, oy + 7, 30, 8, PAL.woodLt);    // 3/4 top surface
    px(ctx, ox + 2, oy + 7, 28, 1, PAL.woodHi);    // specular top bevel
    px(ctx, ox + 6, oy + 10, 8, 1, PAL.woodMid);   // wood grain detail
    px(ctx, ox + 19, oy + 12, 7, 1, PAL.woodMid);
    px(ctx, ox + 1, oy + 15, 30, 2, PAL.woodMid);  // beveled front edge
    px(ctx, ox + 2, oy + 18, 3, 4, PAL.woodSh);    // left leg
    px(ctx, ox + 27, oy + 18, 3, 4, PAL.woodSh);   // right leg
    px(ctx, ox + 3, oy + 18, 1, 3, PAL.woodDk);
    px(ctx, ox + 28, oy + 18, 1, 3, PAL.woodDk);
    // Monitor casing (plumDk sel-out, dark screen — lit contents drawn in emissive pass!)
    drawSelBox(ctx, ox + 4, oy + 1, 14, 10, PAL.plumDk, PAL.plum, PAL.slate, PAL.void);
    px(ctx, ox + 6, oy + 3, 10, 6, PAL.void);
    px(ctx, ox + 9, oy + 11, 4, 2, PAL.slate);
    px(ctx, ox + 8, oy + 12, 6, 1, PAL.plumDk);
    // Mechanical keyboard + mouse + ceramic mug + sticky note
    drawSelBox(ctx, ox + 5, oy + 13, 12, 3, PAL.plumDk, PAL.stone, PAL.cream, PAL.slate);
    px(ctx, ox + 18, oy + 13, 2, 2, PAL.plum);
    drawSelBox(ctx, ox + 24, oy + 9, 5, 5, PAL.stone, PAL.white, PAL.white, PAL.cream);
    px(ctx, ox + 25, oy + 10, 3, 2, PAL.woodDk);
    px(ctx, ox + 2, oy + 12, 3, 3, PAL.amber);
    px(ctx, ox + 2, oy + 12, 3, 1, PAL.gold);
  }

  // 2. QA Wide Dual-Monitor Desk (48×22, offY=-6)
  {
    const ox = 36, oy = 0;
    reg('desk_qa', ox, oy, 48, 22, -6);
    drawSelBox(ctx, ox, oy + 6, 48, 16, PAL.woodSh, PAL.woodDk, PAL.woodHi, PAL.woodSh);
    px(ctx, ox + 1, oy + 7, 46, 8, PAL.woodLt);
    px(ctx, ox + 2, oy + 7, 44, 1, PAL.woodHi);
    px(ctx, ox + 1, oy + 15, 46, 2, PAL.woodMid);
    px(ctx, ox + 2, oy + 18, 3, 4, PAL.woodSh);
    px(ctx, ox + 43, oy + 18, 3, 4, PAL.woodSh);
    // Primary ultrawide monitor
    drawSelBox(ctx, ox + 4, oy + 1, 20, 10, PAL.plumDk, PAL.plum, PAL.slate, PAL.void);
    px(ctx, ox + 6, oy + 3, 16, 6, PAL.void);
    px(ctx, ox + 12, oy + 11, 4, 2, PAL.slate);
    // Diagnostic oscilloscope secondary monitor
    drawSelBox(ctx, ox + 27, oy + 2, 14, 9, PAL.plumDk, PAL.plum, PAL.slate, PAL.void);
    px(ctx, ox + 29, oy + 4, 10, 5, PAL.void);
    px(ctx, ox + 32, oy + 11, 4, 2, PAL.slate);
    // Keyboard & coffee mug
    drawSelBox(ctx, ox + 10, oy + 13, 14, 3, PAL.plumDk, PAL.stone, PAL.cream, PAL.slate);
    drawSelBox(ctx, ox + 41, oy + 9, 5, 5, PAL.stone, PAL.white, PAL.white, PAL.cream);
    px(ctx, ox + 42, oy + 10, 3, 2, PAL.woodDk);
  }

  // 3. Empty Office Chair (16×16, drawn behind walking agents when seat is empty)
  {
    const ox = 88, oy = 0;
    reg('chair_empty', ox, oy, 16, 16, 0);
    drawSelBox(ctx, ox + 3, oy + 2, 10, 6, PAL.void, PAL.plum, PAL.slate, PAL.plumDk); // cushion
    drawSelBox(ctx, ox + 3, oy + 7, 10, 6, PAL.void, PAL.plumDk, PAL.plum, PAL.ink);   // backrest
    px(ctx, ox + 7, oy + 13, 2, 2, PAL.slate);
    px(ctx, ox + 4, oy + 14, 8, 1, PAL.void);
  }

  // 4. Foreground Chair Backrest (16×14, drawn in front ONLY when seated!)
  {
    const ox = 108, oy = 0;
    reg('chair_back', ox, oy, 16, 14, 5);
    drawSelBox(ctx, ox + 3, oy + 1, 10, 9, PAL.void, PAL.plum, PAL.slate, PAL.plumDk);
    px(ctx, ox + 5, oy + 3, 6, 4, PAL.slate);
    px(ctx, ox + 6, oy + 4, 4, 2, PAL.plum);
    px(ctx, ox + 7, oy + 10, 2, 2, PAL.plumDk);
    px(ctx, ox + 4, oy + 11, 8, 1, PAL.void);
  }

  // 5. Bookshelf (32×24, offY=-8)
  {
    const ox = 128, oy = 0;
    reg('bookshelf', ox, oy, 32, 24, -8);
    drawSelBox(ctx, ox, oy + 2, 32, 22, PAL.woodSh, PAL.woodDk, PAL.woodHi, PAL.woodSh);
    px(ctx, ox + 1, oy + 3, 30, 4, PAL.woodLt); // visible 3/4 top face
    px(ctx, ox + 2, oy + 3, 28, 1, PAL.woodHi);
    const bookCols = [PAL.terraLt, PAL.sky, PAL.greenLt, PAL.gold, PAL.purpLt, PAL.cream, PAL.pink];
    for (let shelf = 0; shelf < 3; shelf++) {
      const sy = oy + 8 + shelf * 5;
      px(ctx, ox + 2, sy, 28, 4, PAL.woodSh);
      px(ctx, ox + 2, sy + 4, 28, 1, PAL.woodMid);
      for (let bx = 2; bx < 28; bx += 3) {
        const bc = bookCols[(bx + shelf * 2) % bookCols.length];
        const bh = ((bx + shelf) % 3 === 0) ? 3 : 4;
        px(ctx, ox + bx, sy + (4 - bh), 2, bh, bc);
        px(ctx, ox + bx, sy + (4 - bh), 1, 1, PAL.white);
      }
    }
  }

  // 6. Conference Table (64×32, offY=0)
  {
    const ox = 164, oy = 0;
    reg('conf_table', ox, oy, 64, 32, 0);
    drawSelBox(ctx, ox, oy + 1, 64, 30, PAL.woodSh, PAL.woodDk, PAL.woodHi, PAL.woodSh);
    px(ctx, ox + 2, oy + 2, 60, 22, PAL.woodLt); // wide 3/4 top face
    px(ctx, ox + 3, oy + 2, 58, 1, PAL.woodHi);
    px(ctx, ox + 2, oy + 24, 60, 2, PAL.woodMid);
    // Subtle wood grain & blueprint sheet + notebook + mugs
    px(ctx, ox + 10, oy + 6, 20, 12, PAL.navyDk);
    px(ctx, ox + 11, oy + 7, 18, 10, PAL.blue);
    px(ctx, ox + 13, oy + 9, 14, 1, PAL.cyan);
    px(ctx, ox + 13, oy + 11, 9, 1, PAL.white);
    px(ctx, ox + 13, oy + 14, 12, 1, PAL.cyan);
    drawSelBox(ctx, ox + 40, oy + 8, 10, 8, PAL.stone, PAL.cream, PAL.white, PAL.tileDk);
    px(ctx, ox + 42, oy + 10, 6, 1, PAL.plum);
    px(ctx, ox + 42, oy + 12, 4, 1, PAL.plum);
    drawSelBox(ctx, ox + 52, oy + 11, 5, 5, PAL.stone, PAL.white, PAL.white, PAL.cream);
    px(ctx, ox + 53, oy + 12, 3, 2, PAL.woodDk);
  }

  // 7. Terracotta Lounge Sofa (48×20, offY=-4)
  {
    const ox = 232, oy = 0;
    reg('sofa', ox, oy, 48, 20, -4);
    drawSelBox(ctx, ox, oy + 2, 48, 18, PAL.terraSh, PAL.terraDk, PAL.terraLt, PAL.terraSh);
    // Rounded tufted backrest
    drawSelBox(ctx, ox + 2, oy + 2, 44, 7, PAL.terraSh, PAL.terra, PAL.terraLt, PAL.terraDk);
    // 3 plush cushions with Bayer dithered shadow seams
    for (let c = 0; c < 3; c++) {
      const cx = ox + 4 + c * 13;
      drawSelBox(ctx, cx, oy + 9, 14, 7, PAL.terraDk, PAL.terraLt, PAL.pink, PAL.terra);
    }
    // Chunky armrests
    drawSelBox(ctx, ox, oy + 6, 5, 13, PAL.terraSh, PAL.terra, PAL.terraLt, PAL.terraDk);
    drawSelBox(ctx, ox + 43, oy + 6, 5, 13, PAL.terraSh, PAL.terra, PAL.terraLt, PAL.terraDk);
    // Golden accent throw pillow
    drawSelBox(ctx, ox + 6, oy + 6, 7, 6, PAL.amberDk, PAL.amber, PAL.gold, PAL.orange);
  }

  // 8. Espresso Coffee Bar (32×22, offY=-6)
  {
    const ox = 284, oy = 0;
    reg('coffee_bar', ox, oy, 32, 22, -6);
    drawSelBox(ctx, ox, oy + 6, 32, 16, PAL.woodSh, PAL.woodMid, PAL.cream, PAL.woodDk);
    px(ctx, ox + 1, oy + 7, 30, 8, PAL.cream); // marble counter top
    px(ctx, ox + 2, oy + 7, 28, 1, PAL.white);
    px(ctx, ox + 2, oy + 17, 12, 4, PAL.woodDk); // cabinet doors
    px(ctx, ox + 18, oy + 17, 12, 4, PAL.woodDk);
    px(ctx, ox + 12, oy + 18, 1, 2, PAL.gold);
    px(ctx, ox + 19, oy + 18, 1, 2, PAL.gold);
    // Selective-outlined crimson espresso machine
    drawSelBox(ctx, ox + 3, oy + 1, 11, 11, PAL.terraSh, PAL.terra, PAL.terraLt, PAL.terraDk);
    px(ctx, ox + 5, oy + 4, 7, 3, PAL.slate);
    px(ctx, ox + 7, oy + 8, 3, 3, PAL.white);
    // Frosted donut plate
    drawSelBox(ctx, ox + 18, oy + 8, 10, 6, PAL.stone, PAL.white, PAL.white, PAL.cream);
    drawSelBox(ctx, ox + 20, oy + 9, 6, 4, PAL.terraDk, PAL.pink, PAL.cream, PAL.magenta);
    px(ctx, ox + 22, oy + 10, 2, 2, PAL.white);
  }

  // 9. Mini Fridge (16×22, offY=-6)
  {
    const ox = 320, oy = 0;
    reg('mini_fridge', ox, oy, 16, 22, -6);
    drawSelBox(ctx, ox + 1, oy + 2, 14, 20, PAL.navyDk, PAL.cyan, PAL.white, PAL.sky);
    px(ctx, ox + 2, oy + 3, 12, 4, PAL.white); // 3/4 top face
    px(ctx, ox + 2, oy + 11, 12, 1, PAL.blue); // door split
    px(ctx, ox + 11, oy + 7, 2, 3, PAL.slate);
    px(ctx, ox + 11, oy + 13, 2, 4, PAL.slate);
  }

  // 10. Water Cooler (16×22, offY=-6)
  {
    const ox = 340, oy = 0;
    reg('water_cooler', ox, oy, 16, 22, -6);
    drawSelBox(ctx, ox + 4, oy + 0, 8, 9, PAL.blue, PAL.sky, PAL.cyan, PAL.blue);
    px(ctx, ox + 6, oy + 2, 2, 4, PAL.white); // bottle specular glint
    drawSelBox(ctx, ox + 3, oy + 8, 10, 14, PAL.stone, PAL.white, PAL.white, PAL.cream);
    px(ctx, ox + 5, oy + 11, 2, 2, PAL.sky);
    px(ctx, ox + 9, oy + 11, 2, 2, PAL.terraLt);
  }

  // 11. Retro Arcade Cabinet (16×24, offY=-8)
  {
    const ox = 360, oy = 0;
    reg('arcade', ox, oy, 16, 24, -8);
    drawSelBox(ctx, ox + 1, oy + 0, 14, 24, PAL.purpSh, PAL.purpDk, PAL.purpLt, PAL.void);
    px(ctx, ox + 2, oy + 1, 12, 4, PAL.purpMid); // marquee bezel
    px(ctx, ox + 3, oy + 6, 10, 8, PAL.void);    // CRT recess (lit in emissive pass)
    px(ctx, ox + 2, oy + 14, 12, 3, PAL.purpLt); // control deck
    px(ctx, ox + 4, oy + 14, 2, 2, PAL.terraLt);
    px(ctx, ox + 9, oy + 15, 2, 1, PAL.cyan);
    px(ctx, ox + 5, oy + 19, 6, 3, PAL.void);    // coin slot
  }

  // Row 2 of Furniture Atlas (y = 32..95)
  // 12. Server Rack (32×64, offY=-6) — static frame; LEDs drawn in emissive pass!
  {
    const ox = 0, oy = 28;
    reg('server_rack', ox, oy, 32, 68, -4);
    drawSelBox(ctx, ox, oy, 32, 68, PAL.void, PAL.plumDk, PAL.slate, PAL.ink);
    px(ctx, ox + 1, oy + 1, 30, 5, PAL.slate); // 3/4 metallic top
    px(ctx, ox + 2, oy + 1, 28, 1, PAL.stone);
    for (let sy = oy + 8; sy < oy + 62; sy += 6) {
      px(ctx, ox + 3, sy, 26, 4, PAL.ink);
      px(ctx, ox + 4, sy + 1, 24, 2, PAL.void);
      px(ctx, ox + 20, sy + 1, 7, 2, PAL.plum); // vent grille
    }
  }

  // 13. Potted Plant (2-frame sway: plant_0 & plant_1, 16×20, offY=-4)
  for (let f = 0; f < 2; f++) {
    const ox = 36 + f * 20, oy = 32;
    reg(`plant_${f}`, ox, oy, 16, 20, -4);
    drawSelBox(ctx, ox + 4, oy + 11, 8, 9, PAL.terraSh, PAL.terra, PAL.terraLt, PAL.terraDk);
    px(ctx, ox + 3, oy + 11, 10, 2, PAL.terraLt);
    const sw = f === 0 ? 0 : 1;
    // Organic selective-outlined foliage fronds
    drawSelBox(ctx, ox + 2 + sw, oy + 3, 12, 9, PAL.greenSh, PAL.greenDk, PAL.greenMid, PAL.greenSh);
    drawSelBox(ctx, ox + 4 + sw, oy + 1, 8, 7, PAL.greenDk, PAL.greenMid, PAL.greenLt, PAL.greenDk);
    px(ctx, ox + 5 + sw, oy + 2, 4, 3, PAL.greenLt);
    px(ctx, ox + 6 + sw, oy + 2, 2, 1, PAL.greenHi);
    px(ctx, ox + 10 + sw, oy + 5, 2, 2, PAL.greenLt);
  }

  // 14. Floor Lamp (16×24, offY=-8)
  {
    const ox = 76, oy = 32;
    reg('floor_lamp', ox, oy, 16, 24, -8);
    drawSelBox(ctx, ox + 5, oy + 19, 6, 4, PAL.woodSh, PAL.woodDk, PAL.woodMid, PAL.woodSh);
    px(ctx, ox + 7, oy + 8, 2, 12, PAL.stone);
    px(ctx, ox + 7, oy + 8, 1, 12, PAL.cream);
    drawSelBox(ctx, ox + 3, oy + 2, 10, 7, PAL.amberDk, PAL.amber, PAL.gold, PAL.orange);
  }

  // 15. Router Side Table (16×20, offY=-4)
  {
    const ox = 96, oy = 32;
    reg('router_table', ox, oy, 16, 20, -4);
    drawSelBox(ctx, ox + 2, oy + 6, 12, 14, PAL.woodSh, PAL.woodDk, PAL.woodHi, PAL.woodSh);
    px(ctx, ox + 3, oy + 7, 10, 6, PAL.woodLt);
    drawSelBox(ctx, ox + 4, oy + 4, 8, 5, PAL.void, PAL.plum, PAL.slate, PAL.plumDk);
    px(ctx, ox + 5, oy + 1, 1, 3, PAL.slate);
    px(ctx, ox + 10, oy + 1, 1, 3, PAL.slate);
  }

  // 16. Trash Bin (16×16, offY=0)
  {
    const ox = 116, oy = 32;
    reg('trash_bin', ox, oy, 16, 16, 0);
    drawSelBox(ctx, ox + 4, oy + 5, 8, 10, PAL.void, PAL.slate, PAL.stone, PAL.plumDk);
    px(ctx, ox + 5, oy + 6, 6, 2, PAL.void);
    px(ctx, ox + 6, oy + 5, 3, 2, PAL.cream); // crumpled spec paper
  }

  // 17. War Room Telemetry Kiosk (16×22, offY=-6)
  {
    const ox = 136, oy = 32;
    reg('kiosk', ox, oy, 16, 22, -6);
    drawSelBox(ctx, ox + 2, oy + 2, 12, 20, PAL.void, PAL.plum, PAL.slate, PAL.plumDk);
    px(ctx, ox + 4, oy + 5, 8, 8, PAL.void); // screen lit in emissive pass
    px(ctx, ox + 5, oy + 15, 6, 2, PAL.slate);
  }

  // 18. Break Room Hanging Lamp (16×16, offY=-14)
  {
    const ox = 156, oy = 32;
    reg('hanging_lamp', ox, oy, 16, 16, -14);
    px(ctx, ox + 7, oy + 0, 2, 9, PAL.plumDk);
    drawSelBox(ctx, ox + 3, oy + 9, 10, 5, PAL.amberDk, PAL.amber, PAL.gold, PAL.orange);
  }
}

// CRISP 3×5 / 4×5 BITMAP PIXEL FONT (RENDERED DIRECTLY INTO 384×240!)
const BITMAP_FONT = {
  'A': ['010','101','111','101','101'],
  'B': ['110','101','110','101','110'],
  'C': ['011','100','100','100','011'],
  'D': ['110','101','101','101','110'],
  'E': ['111','100','110','100','111'],
  'F': ['111','100','110','100','100'],
  'G': ['011','100','101','101','011'],
  'H': ['101','101','111','101','101'],
  'I': ['111','010','010','010','111'],
  'J': ['001','001','001','101','010'],
  'K': ['101','101','110','101','101'],
  'L': ['100','100','100','100','111'],
  'M': ['10001','11011','10101','10001','10001'],
  'N': ['1001','1101','1011','1001','1001'],
  'O': ['010','101','101','101','010'],
  'P': ['110','101','110','100','100'],
  'Q': ['010','101','101','111','011'],
  'R': ['110','101','110','101','101'],
  'S': ['011','100','010','001','110'],
  'T': ['111','010','010','010','010'],
  'U': ['101','101','101','101','010'],
  'V': ['101','101','101','010','010'],
  'W': ['10001','10001','10101','11011','10001'],
  'X': ['101','101','010','101','101'],
  'Y': ['101','101','010','010','010'],
  'Z': ['111','001','010','100','111'],
  '0': ['010','101','101','101','010'],
  '1': ['010','110','010','010','111'],
  '2': ['110','001','010','100','111'],
  '3': ['110','001','010','001','110'],
  '4': ['101','101','111','001','001'],
  '5': ['111','100','110','001','110'],
  '6': ['011','100','111','101','010'],
  '7': ['111','001','010','010','010'],
  '8': ['010','101','010','101','010'],
  '9': ['010','101','011','001','110'],
  '+': ['000','010','111','010','000'],
  '-': ['000','000','111','000','000'],
  '!': ['1','1','1','0','1'],
  '&': ['010','101','010','101','011'],
  '%': ['101','001','010','100','101'],
  '.': ['0','0','0','0','1'],
  ' ': ['00','00','00','00','00'],
};

function measurePixelText(text) {
  const up = String(text).toUpperCase();
  let w = 0;
  for (let i = 0; i < up.length; i++) {
    const g = BITMAP_FONT[up[i]] || BITMAP_FONT[' '];
    w += g[0].length + (i < up.length - 1 ? 1 : 0);
  }
  return w;
}

function drawPixelText(ctx, text, cx, cy, fgCol, bgCol = null, borderCol = null, shadowCol = null) {
  const up = String(text).toUpperCase();
  const tw = measurePixelText(up);
  const th = 5;
  const startX = Math.round(cx - tw / 2);
  const startY = Math.round(cy - th / 2);

  if (bgCol) {
    const padX = 2, padY = 1;
    const bx = startX - padX;
    const by = startY - padY;
    const bw = tw + padX * 2;
    const bh = th + padY * 2;
    if (borderCol) {
      px(ctx, bx - 1, by, bw + 2, bh, borderCol);
      px(ctx, bx, by - 1, bw, bh + 2, borderCol);
    }
    px(ctx, bx, by, bw, bh, bgCol);
  }

  const drawGlyphs = (ox, oy, col) => {
    ctx.fillStyle = col;
    let curX = ox;
    for (let i = 0; i < up.length; i++) {
      const g = BITMAP_FONT[up[i]] || BITMAP_FONT[' '];
      for (let r = 0; r < g.length; r++) {
        const row = g[r];
        for (let c = 0; c < row.length; c++) {
          if (row[c] === '1') ctx.fillRect(curX + c, oy + r, 1, 1);
        }
      }
      curX += g[0].length + 1;
    }
  };

  if (shadowCol) drawGlyphs(startX + 1, startY + 1, shadowCol);
  drawGlyphs(startX, startY, fgCol);
}

bakeFurnitureAtlas();
export {furnAtlas, FURN_SPRITES, drawPixelText};
