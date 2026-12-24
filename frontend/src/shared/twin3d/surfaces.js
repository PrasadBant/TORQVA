// Procedural surface finishes of the 3D twin: turned / drawn lines, lamination stack, fine grain, enamel tint. Presentation only, all drawn here.
//
// The motor's UVs are in millimetres (u along the finish, v across it), so every texture has a tile size in mm and repeat = 1 / tile.
// Lines depend on v ONLY: a solid of revolution has its u seam on top of the motor and its circumference is no whole number of tiles, so anything
// that varied along u would show a joint there. It also makes the line textures a few pixels wide (next to no memory). Contrast is kept low: at
// 1 px per mm the mip levels average the lines away instead of sparkling.
import { CanvasTexture, RepeatWrapping, SRGBColorSpace } from 'three';
import { canvas2d } from './look.js';

/** Tile sizes in mm. */
export const TILE = { turned: 24, lamination: 4, grain: 16, enamel: 12 };

function rng(seed) { let s = seed >>> 0; return () => { s = (s * 1664525 + 1013904223) >>> 0; return s / 4294967296; }; }

// Drawn canvases are kept for the page's lifetime (as in look.js); each library makes and disposes its own textures.
const drawn = new Map();
function canvas(key, w, h, pixel) {
  if (drawn.has(key)) return drawn.get(key);
  const cv = canvas2d(w, h); if (!cv) return null;
  const img = cv.g.createImageData(w, h);
  for (let y = 0; y < h; y++) {
    for (let x = 0; x < w; x++) {
      const [r, g, b] = pixel(x, y), i = (y * w + x) * 4;
      img.data[i] = r * 255; img.data[i + 1] = g * 255; img.data[i + 2] = b * 255; img.data[i + 3] = 255;
    }
  }
  cv.g.putImageData(img, 0, 0);
  drawn.set(key, cv.c);
  return cv.c;
}
const grey = (v) => [v, v, v];

/** Periodic noise: random values on an n x n lattice, smoothly interpolated; u, v in tiles. */
function lattice(n, seed) {
  const R = rng(seed), g = Array.from({ length: n * n }, () => R());
  const at = (i, j) => g[((j % n) + n) % n * n + (((i % n) + n) % n)];
  const s = (t) => t * t * (3 - 2 * t);
  return (u, v) => {
    const x = u * n, y = v * n, i = Math.floor(x), j = Math.floor(y), a = s(x - i), b = s(y - j);
    return (at(i, j) * (1 - a) + at(i + 1, j) * a) * (1 - b) + (at(i, j + 1) * (1 - a) + at(i + 1, j + 1) * a) * b;
  };
}

/** Roughness lines of turned or drawn metal. Mean 0.8 (materials set roughness = wanted / 0.8), with slow bands so highlights are not uniform. */
function turnedCanvas() {
  const fine = lattice(256, 31), mid = lattice(48, 37), slow = lattice(7, 41);
  return canvas('turned', 4, 512, (x, y) => { const v = y / 512; return grey(0.8 + (fine(0, v) - 0.5) * 0.08 + (mid(0, v) - 0.5) * 0.07 + (slow(0, v) - 0.5) * 0.12); });
}
/** Armature stack: 0.5 mm laminations, a thin dark joint between plates that differ a little in shade (colour map). */
function laminationCanvas() {
  const R = rng(5), shade = Array.from({ length: 8 }, () => 0.9 + R() * 0.1);
  return canvas('lamination', 4, 128, (x, y) => grey(y % 16 < 3 ? 0.5 : shade[Math.floor(y / 16)]));
}
const HEIGHT = (() => { let f = null; return () => { if (!f) { const a = lattice(96, 61), b = lattice(48, 67); f = (u, v) => 0.65 * a(u, v) + 0.35 * b(u, v); } return f; }; })();
/** Grain of powder coat, sintered ferrite and moulded plastic: roughness, mean 0.8. */
const grainCanvas = () => canvas('grain', 256, 256, (x, y) => grey(0.8 + (HEIGHT()(x / 256, y / 256) - 0.5) * 0.3));
/** The same grain as a tangent-space normal map. */
const bumpCanvas = () => canvas('bump', 256, 256, (x, y) => {
  const h = HEIGHT(), d = 1 / 256, u = x * d, v = y * d;
  const nx = (h(u - d, v) - h(u + d, v)) * 2.2, ny = (h(u, v + d) - h(u, v - d)) * 2.2, l = Math.hypot(nx, ny, 1);
  return [0.5 + nx / l / 2, 0.5 + ny / l / 2, 0.5 + 1 / l / 2];
});
/** Enamel on copper is never one tone: a slight drift between orange and red-brown along the wire. */
function enamelCanvas() {
  const n = lattice(6, 71), m = lattice(16, 73);
  return canvas('enamel', 64, 64, (x, y) => { const t = (n(x / 64, y / 64) - 0.5) + 0.5 * (m(x / 64, y / 64) - 0.5); return [0.96 + t * 0.06, 0.94 + t * 0.14, 0.93 + t * 0.14].map((c) => Math.min(1, c)); });
}

/** Unevenness for finish.js: r = broad patches, g = fine tone, b = short-range lines and specks. */
export function unevenCanvas() {
  const a = lattice(4, 101), b = lattice(9, 103), c = lattice(21, 107), f = lattice(64, 109), s = lattice(128, 113);
  return canvas('uneven', 256, 256, (x, y) => { const u = x / 256, v = y / 256; return [0.45 * a(u, v) + 0.33 * b(u, v) + 0.22 * c(u, v), 0.6 * f(u, v) + 0.4 * s(u, v), s(u, v)]; });
}

/** One set per material library: get(name, repeatU, repeatV) -> a CanvasTexture (null without a 2D canvas). Equal requests share one texture. */
export function createSurfaces() {
  const paint = { turned: turnedCanvas, lamination: laminationCanvas, grain: grainCanvas, bump: bumpCanvas, enamel: enamelCanvas };
  const colour = new Set(['lamination', 'enamel']);
  const made = new Map();
  return {
    get(name, ru, rv = ru) {
      const key = `${name}:${ru}:${rv}`;
      if (!made.has(key)) {
        const c = paint[name]();
        let t = null;
        if (c) {
          t = new CanvasTexture(c);
          t.wrapS = t.wrapT = RepeatWrapping; t.repeat.set(ru, rv); t.anisotropy = 8;
          if (colour.has(name)) t.colorSpace = SRGBColorSpace;
        }
        made.set(key, t);
      }
      return made.get(key);
    },
    dispose() { made.forEach((t) => t?.dispose()); made.clear(); },
  };
}

/** The printed rating label of the drawn 24 V supply. It says itself that the supply is not a known type. */
export function supplyLabel() {
  const cv = canvas2d(1024, 384);
  if (!cv) return null;
  const { c, g } = cv;
  g.fillStyle = '#eceef0'; g.fillRect(0, 0, 1024, 384); g.strokeStyle = '#30353c'; g.lineWidth = 6; g.strokeRect(14, 14, 996, 356);
  g.fillStyle = '#1c2026'; g.font = '700 92px Arial, sans-serif'; g.fillText('24 V DC', 48, 128); g.font = '600 44px Arial, sans-serif'; g.fillText('Motor supply', 48, 196);
  g.fillStyle = '#4b525b'; g.font = '34px Arial, sans-serif'; g.fillText('Illustration: type and rating', 48, 282); g.fillText('of the real supply not recorded', 48, 326);
  g.strokeStyle = '#1c2026'; g.lineWidth = 7; g.beginPath(); g.moveTo(760, 96); g.lineTo(960, 96); g.moveTo(760, 126); g.lineTo(800, 126); g.moveTo(840, 126); g.lineTo(880, 126); g.moveTo(920, 126); g.lineTo(960, 126); g.stroke();   // the DC sign
  const t = new CanvasTexture(c); t.colorSpace = SRGBColorSpace; t.anisotropy = 8;
  return t;
}
