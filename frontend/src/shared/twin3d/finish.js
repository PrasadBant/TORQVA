// The small unevenness of real surfaces, for all materials of the 3D twin: a sheen that varies as on handled metal, a trace of dust on flat tops, and rolled
// or extruded lines on sheet metal. Presentation only: it is the same on every drawing, says nothing about the condition of the rig and never follows data.
//
// It works in the millimetres of the part itself (no UVs needed), through one patch shared by every material, so it adds one texture and no shader programs.
import { CanvasTexture, RepeatWrapping } from 'three';
import { unevenCanvas } from './surfaces.js';

/** [sheen, tone, dust] and, for sheet metal, [line direction (across the lines), strength]. Materials not named here get DEFAULT. */
const DEFAULT = [0.22, 0.05, 0];
const FINISH = {
  canSteel: [0.2, 0.03, 0], ringSteel: [0.24, 0.04, 0], capSteel: [0.24, 0.04, 0], shaftSteel: [0.14, 0.02, 0], alu: [0.26, 0.04, 0],
  bracket: [0.26, 0.06, 0.05, [0.8, 0, 0.6], 0.5], heatsink: [0.24, 0.07, 0.08, [0.5, 0.85, 0], 0.65], psu: [0.15, 0.04, 0.06, [0, 0.7, 0.7], 0.45], shield: [0.3, 0.05, 0],
  basePlate: [0.16, 0.03, 0.05], pcbBlack: [0.3, 0.06, 0.05], pcbRed: [0.3, 0.06, 0.05], pcbBlue: [0.3, 0.06, 0.05], pcbPurple: [0.3, 0.06, 0.05], pcbGreen: [0.3, 0.06, 0.05],
  dark: [0.3, 0.12, 0.08], terminal: [0.25, 0.08, 0.05], glass: [0.6, 0, 0], usb: [0.25, 0.1, 0.05], rubber: [0.1, 0.12, 0.1], brass: [0.25, 0.08, 0], labelPSU: [0.2, 0.02, 0],
};

const VERTEX = '#include <begin_vertex>\nvPart = position; vPartUp = normal.y;';
const FRAGMENT = `#include <roughnessmap_fragment>
{
  vec3 q = vPart * 0.0125;
  vec3 n = texture2D(tUneven, q.xz + q.y * vec2(0.71, 0.53)).rgb - 0.5;      // one look-up; mixing in the height keeps it from streaking on upright faces
  float broad = n.r; vec2 fineTone = n.gb;
  roughnessFactor *= 1.0 + uFinish.x * 2.6 * broad + uFinish.x * 0.5 * fineTone.x;
  if (uLines.w > 0.0) roughnessFactor *= 1.0 + uLines.w * (texture2D(tUneven, vec2(dot(vPart, uLines.xyz) * 0.09, 0.37)).b - 0.5);
  diffuseColor.rgb *= 1.0 + uFinish.y * (1.6 * broad + 0.7 * fineTone.x);
  float dust = uFinish.z * smoothstep(0.75, 1.0, vPartUp) * clamp(0.75 + 2.2 * broad + 1.1 * fineTone.y, 0.0, 1.4);
  diffuseColor.rgb = mix(diffuseColor.rgb, vec3(0.42, 0.405, 0.385), dust);
  roughnessFactor = clamp(roughnessFactor + dust * 0.5, 0.04, 1.0);
  FADE
}`;
const HEAD = 'uniform sampler2D tUneven; uniform vec3 uFinish; uniform vec4 uLines; varying vec3 vPart; varying float vPartUp;\n';
/** How far something on the bench is still drawn: 1 inside, 0 at the edge (mm, centred under the rig). Used by the bench and by the cable that runs off over it. */
export const BENCH = { x: 20, z: 0, rx: 470, rz: 330, inner: 0.42 };
export const benchFade = (p) => `(1.0 - smoothstep(${BENCH.inner.toFixed(2)}, 1.0, length((${p}.xz - vec2(${BENCH.x.toFixed(1)}, ${BENCH.z.toFixed(1)})) / vec2(${BENCH.rx.toFixed(1)}, ${BENCH.rz.toFixed(1)}))))`;

/** One per rig: patch(material, name) gives a material its unevenness. Without a 2D canvas (test DOM) nothing is changed. */
export function createFinish() {
  const c = unevenCanvas();
  const map = c ? new CanvasTexture(c) : null;
  if (map) { map.wrapS = map.wrapT = RepeatWrapping; map.anisotropy = 4; }
  return {
    patch(m, name, { fades = false } = {}) {
      if (!map) return m;
      const [sheen, tone, dust, dir = [0, 0, 0], lines = 0] = FINISH[name] || DEFAULT;
      if (fades) m.transparent = true;
      m.onBeforeCompile = (s) => {
        Object.assign(s.uniforms, { tUneven: { value: map }, uFinish: { value: [sheen, tone, dust] }, uLines: { value: [...dir, lines] } });
        s.vertexShader = `varying vec3 vPart; varying float vPartUp;\n${s.vertexShader.replace('#include <begin_vertex>', VERTEX)}`;
        s.fragmentShader = HEAD + s.fragmentShader.replace('#include <roughnessmap_fragment>', FRAGMENT.replace('FADE', fades ? `diffuseColor.a *= ${benchFade('vPart')};` : ''));
      };
      m.customProgramCacheKey = () => (fades ? 'finish-fades' : 'finish');
      return m;
    },
    dispose() { map?.dispose(); },
  };
}
