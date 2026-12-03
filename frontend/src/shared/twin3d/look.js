// Look-development for the 3D twin: the studio reflection environment and the procedural surface textures (PCB artwork, the motor label, a
// powder-coat finish for the base). Presentation only: no data, no part ids, no geometry. Every texture is drawn on a 2D canvas at start-up; where
// no 2D canvas exists (tests, very old browsers) the functions return null and the materials fall back to their flat colours.
import { BackSide, BoxGeometry, CanvasTexture, Color, Mesh, MeshBasicMaterial, PlaneGeometry, RepeatWrapping, Scene, SRGBColorSpace } from 'three';

export const canvas2d = (w, h) => {
  try {
    if (typeof document === 'undefined') return null;
    if (typeof navigator !== 'undefined' && /jsdom/i.test(navigator.userAgent || '')) return null;   // test DOM: no 2D canvas (avoids its "not implemented" error)
    const c = document.createElement('canvas'); c.width = w; c.height = h;
    const g = c.getContext('2d');
    return g ? { c, g } : null;
  } catch { return null; }
};

// The drawn canvases are kept for the page's lifetime (a few MB of 2D canvas memory, no GPU objects), so a revisit of the twin re-uses them instead of
// drawing the artwork again. Each mount still makes, and disposes, its own CanvasTexture.
const drawn = new Map();
function cached(key, w, h, paint) {
  if (drawn.has(key)) return drawn.get(key);
  const cv = canvas2d(w, h); if (!cv) return null;
  paint(cv.g, cv.c);
  drawn.set(key, cv.c);
  return cv.c;
}

/** Seeded random numbers, so the artwork is identical on every load (no flicker between visits, stable screenshots). */
function rng(seed) { let s = seed >>> 0; return () => { s = (s * 1664525 + 1013904223) >>> 0; return s / 4294967296; }; }

/**
 * Studio reflection environment for PMREM: a dark room with large soft boxes (key above-left, fill, two strip lights and a faint floor bounce).
 * Metal parts get long, clean highlights instead of the generic room reflections. Emissive values above 1 are deliberate (HDR light sources).
 */
export function studioEnvironment() {
  const scene = new Scene();
  const room = new Mesh(new BoxGeometry(10, 6, 10), new MeshBasicMaterial({ color: new Color(0.045, 0.048, 0.055), side: BackSide }));
  room.position.y = 2; scene.add(room);
  const panel = (w, h, intensity, tint, pos, rot) => {
    const m = new Mesh(new PlaneGeometry(w, h), new MeshBasicMaterial({ color: new Color(tint).multiplyScalar(intensity), side: 2 }));
    m.position.set(...pos); m.rotation.set(...rot); scene.add(m); return m;
  };
  panel(5.5, 3.2, 5.2, '#ffffff', [-0.6, 4.9, -0.8], [Math.PI / 2, 0, 0]);          // overhead soft box (key)
  panel(2.6, 3.4, 2.4, '#f4f7ff', [-4.9, 2.2, -1.6], [0, Math.PI / 2, 0]);          // left fill
  panel(0.55, 4.6, 3.4, '#ffffff', [4.9, 2.0, 1.8], [0, -Math.PI / 2, 0]);          // right strip (rim highlight on round parts)
  panel(0.55, 4.6, 2.2, '#e9efff', [2.6, 2.0, 4.9], [0, Math.PI, 0]);               // back strip
  panel(3.8, 1.6, 0.9, '#fff6ea', [0.4, 1.6, -4.9], [0, 0, 0]);                      // warm front card (fills the electronics side)
  panel(9, 9, 0.12, '#c8ccd4', [0, -0.98, 0], [-Math.PI / 2, 0, 0]);                 // floor bounce
  return scene;
}

function tex(c, { srgb = true, repeat = null } = {}) {
  const t = new CanvasTexture(c);
  if (srgb) t.colorSpace = SRGBColorSpace;
  if (repeat) { t.wrapS = t.wrapT = RepeatWrapping; t.repeat.set(repeat[0], repeat[1]); }
  t.anisotropy = 8;
  return t;
}

/**
 * Printed-circuit artwork in the board's own colour: copper traces under the solder mask, vias, gold pads and white silkscreen outlines and
 * reference marks. Drawn as a colour map (the material colour is set to white when it is used).
 */
export function pcbTexture(base, seed) {
  const c = cached(`pcb:${base}:${seed}`, 512, 512, (g) => paintPcb(g, base, seed));
  return c ? tex(c) : null;
}
function paintPcb(g, base, seed) {
  const R = rng(seed);
  const col = new Color(base);
  const hex = (k) => `#${col.clone().multiplyScalar(k).getHexString()}`;
  g.fillStyle = hex(1); g.fillRect(0, 0, 512, 512);
  // traces: orthogonal runs with 45-degree jogs, slightly lighter than the mask (copper under green/blue/red mask)
  g.lineCap = 'round'; g.lineJoin = 'round';
  for (let k = 0; k < 46; k++) {
    g.strokeStyle = hex(1.28 + R() * 0.12); g.lineWidth = 2 + Math.floor(R() * 3) * 1.5;
    let x = R() * 512, y = R() * 512; g.beginPath(); g.moveTo(x, y);
    for (let s = 0; s < 4; s++) {
      const d = 30 + R() * 110, dir = Math.floor(R() * 4);
      if (dir === 0) x += d; else if (dir === 1) x -= d; else if (dir === 2) y += d; else y -= d;
      const j = 8 + R() * 14; x += (R() < 0.5 ? -j : j); y += (R() < 0.5 ? -j : j);
      g.lineTo(x, y);
    }
    g.stroke();
  }
  // ground pour hatch near the edges
  g.strokeStyle = hex(1.12); g.lineWidth = 1;
  for (let k = -512; k < 512; k += 9) { g.beginPath(); g.moveTo(k, 0); g.lineTo(k + 60, 60); g.stroke(); g.beginPath(); g.moveTo(k, 452); g.lineTo(k + 60, 512); g.stroke(); }
  // vias
  for (let k = 0; k < 70; k++) { const x = R() * 512, y = R() * 512; g.fillStyle = '#b8945a'; g.beginPath(); g.arc(x, y, 3.2, 0, Math.PI * 2); g.fill(); g.fillStyle = hex(0.45); g.beginPath(); g.arc(x, y, 1.4, 0, Math.PI * 2); g.fill(); }
  // SMD pads (tinned) in pairs
  for (let k = 0; k < 26; k++) { const x = 30 + R() * 450, y = 30 + R() * 450, v = R() < 0.5; g.fillStyle = '#d8dcdf'; if (v) { g.fillRect(x, y, 7, 9); g.fillRect(x, y + 15, 7, 9); } else { g.fillRect(x, y, 9, 7); g.fillRect(x + 15, y, 9, 7); } }
  // silkscreen: component outlines, reference designators, board border
  g.strokeStyle = 'rgba(245,247,250,.9)'; g.fillStyle = 'rgba(245,247,250,.9)'; g.lineWidth = 2;
  g.strokeRect(10, 10, 492, 492);
  g.font = 'bold 15px Arial, sans-serif';
  for (let k = 0; k < 12; k++) { const x = 30 + R() * 420, y = 30 + R() * 420, w = 22 + R() * 46, h = 14 + R() * 30; g.strokeRect(x, y, w, h); g.fillText(`${['R', 'C', 'U', 'D', 'Q'][k % 5]}${1 + Math.floor(R() * 24)}`, x, y - 4); }
  // mounting-hole annular rings at the four corners
  for (const [x, y] of [[26, 26], [486, 26], [26, 486], [486, 486]]) { g.fillStyle = '#c9a85e'; g.beginPath(); g.arc(x, y, 15, 0, Math.PI * 2); g.fill(); g.fillStyle = '#20242a'; g.beginPath(); g.arc(x, y, 9, 0, Math.PI * 2); g.fill(); }
}

/**
 * Motor label wrapped round the can (u = around the can, v = along the shaft). The text runs along the axis and sits on the upper front quarter, the
 * side the default view looks at. Marked as a typical RS-775 label: the twin does not claim to read the real one.
 */
export function motorLabelTexture() {
  const c = cached('label', 2048, 512, paintLabel);
  return c ? tex(c) : null;
}
function paintLabel(g) {
  const grad = g.createLinearGradient(0, 0, 0, 512); grad.addColorStop(0, '#1b2f4f'); grad.addColorStop(1, '#14253f');
  g.fillStyle = grad; g.fillRect(0, 0, 2048, 512);
  // The label band's profile runs out along its outer face and back along its inner face, so only v = 0..0.5 (the lower half of the canvas,
  // after the vertical flip) is on the outside of the can: all artwork goes in y = 256..512.
  g.fillStyle = '#c9a54a'; g.fillRect(0, 266, 2048, 7); g.fillRect(0, 498, 2048, 7);         // gold pin-stripes at both edges of the band
  const block = (u) => {
    g.save(); g.translate(u, 384); g.rotate(-Math.PI / 2);
    g.textAlign = 'center'; g.textBaseline = 'middle';
    g.fillStyle = '#f2f4f7'; g.font = 'bold 52px Arial, sans-serif'; g.fillText('RS-775', 0, -20);
    g.fillStyle = '#c9d3e3'; g.font = '24px Arial, sans-serif'; g.fillText('24 V DC MOTOR', 0, 22);
    g.restore();
  };
  for (const u of [0.83, 0.33]) block(u * 2048);
}

/** Fine powder-coat / bead-blast grain: a grey-scale roughness map (tiled). */
export function grainTexture(seed = 7) {
  const c = cached(`grain:${seed}`, 256, 256, (g) => {
    const R = rng(seed);
    const img = g.createImageData(256, 256);
    for (let i = 0; i < img.data.length; i += 4) { const v = 150 + (R() - 0.5) * 70; img.data[i] = img.data[i + 1] = img.data[i + 2] = v; img.data[i + 3] = 255; }
    g.putImageData(img, 0, 0);
  });
  return c ? tex(c, { srgb: false, repeat: [6, 4.4] }) : null;
}

/** Turned / brushed metal: fine lines along u (around a turned part). Used as a roughness map with anisotropy. */
export function brushedTexture(seed = 11) {
  const c = cached(`brushed:${seed}`, 512, 64, (g) => {
    const R = rng(seed);
    g.fillStyle = 'rgb(120,120,120)'; g.fillRect(0, 0, 512, 64);
    for (let y = 0; y < 64; y++) { const v = 95 + R() * 70; g.fillStyle = `rgb(${v},${v},${v})`; g.fillRect(0, y, 512, 1); }
  });
  return c ? tex(c, { srgb: false }) : null;
}

/** Silkscreen marking (white text on a transparent ground) for a breakout board. Used with alphaTest, so it needs no depth sorting. */
export function silkTexture(text) {
  const c = cached(`silk:${text}`, 256, 64, (g) => {
    g.clearRect(0, 0, 256, 64);
    g.fillStyle = '#f4f4f0'; g.font = 'bold 40px Arial, sans-serif'; g.textAlign = 'center'; g.textBaseline = 'middle'; g.fillText(text, 128, 34);
  });
  return c ? tex(c) : null;
}
