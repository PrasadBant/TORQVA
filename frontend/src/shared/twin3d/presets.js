// Quality presets of the 3D twin. A preset changes sampling, resolution and shading passes only: the geometry, the data and the colours of the model are the
// same in every one of them. The choice is remembered per browser.
//   dpr      largest render resolution, as a factor of the device pixel ratio (which itself is capped at 2)
//   fps      frame cap while something moves (0: none)
//   ao       ambient occlusion: 'none' | 'still' (finished image only) | 'always' (also while the camera or the shaft moves)
//   samples  images averaged into the finished image once nothing moves: each has its own sub-pixel offset and its own point on the key light, so edges
//            and shadows become smooth. Drawing stops when the last one is done, or after finishMs on a slow graphics chip.
//   shadow   shadow map size (px); lens: depth of field in the finished image (aperture radius / focus distance)
export const QUALITY_PRESETS = {
  eco: { label: 'Eco', hint: 'Least work for the graphics chip: 30 frames per second, no soft shading', dpr: 1, dprCap: 1, fps: 30, ao: 'none', aoSamples: 8, samples: 1, finishMs: 0, shadow: 1024, lens: 0 },
  balanced: { label: 'Balanced', hint: 'Fast while moving, soft shadows and shading once still', dpr: 1, dprCap: 2, fps: 0, ao: 'still', aoSamples: 16, samples: 12, finishMs: 900, shadow: 2048, lens: 0 },
  high: { label: 'High', hint: 'Soft shading also while moving, smoother finished image', dpr: 1, dprCap: 2, fps: 0, ao: 'always', aoSamples: 16, samples: 32, finishMs: 2000, shadow: 2048, lens: 0 },
  ultra: { label: 'Ultra', hint: 'Sharper than the screen and the smoothest shadows', dpr: 1.5, dprCap: 3, fps: 0, ao: 'always', aoSamples: 24, samples: 64, finishMs: 5000, shadow: 4096, lens: 0 },
  cinematic: { label: 'Cinematic', hint: 'Presentation look: depth of field in the finished image', dpr: 1.5, dprCap: 3, fps: 0, ao: 'always', aoSamples: 24, samples: 96, finishMs: 8000, shadow: 4096, lens: 0.0035 },
};
export const QUALITY_KEY = 'torqva.twin.quality';
export const DEFAULT_QUALITY = 'balanced';
export const isQuality = (q) => Object.prototype.hasOwnProperty.call(QUALITY_PRESETS, q);
export function readQuality() { try { const q = localStorage.getItem(QUALITY_KEY); return isQuality(q) ? q : DEFAULT_QUALITY; } catch { return DEFAULT_QUALITY; } }
export function saveQuality(q) { if (!isQuality(q)) return; try { localStorage.setItem(QUALITY_KEY, q); } catch { /* private window: the choice lasts for this page only */ } }
