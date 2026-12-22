// A RoundedBoxGeometry is costly to generate (it expands, rounds and re-maps every vertex) and a scene rebuild asks for the same few sizes again and again.
// Each size is generated once and every caller gets its own copy, which it may move and must dispose as before. The originals are never drawn, so they hold
// no GPU memory.
import { BufferGeometry } from 'three';
import { RoundedBoxGeometry } from 'three/addons/geometries/RoundedBoxGeometry.js';

const originals = new Map();
const MAX_SIZES = 300;                                  // far above the sizes one workspace uses; a bound, so it can never grow without limit

export function roundedBox(w, h, d, segments, radius) {
  const key = `${w}|${h}|${d}|${segments}|${radius}`;
  let g = originals.get(key);
  if (!g) {
    if (originals.size >= MAX_SIZES) originals.clear();
    originals.set(key, g = new RoundedBoxGeometry(w, h, d, segments, radius));
  }
  return new BufferGeometry().copy(g);                  // not g.clone(): that would run the RoundedBoxGeometry constructor again
}
