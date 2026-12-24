// Studio stage of the 3D twin: the reflection environment the metals mirror, and the lights, shadow and floor of the product shot. Presentation only.
//
// Directions here are azimuth from +z towards +x and elevation from the horizon, in degrees (the convention of the camera presets).
// Why so much light sits BELOW the horizon in the environment: the cameras look down, so an upright flat face mirrors what is low in front of it.
// Without bright cards down there every end face, board edge and bracket reads as flat dark grey.
import {
  BackSide, DirectionalLight, Group, HemisphereLight, Mesh, MeshLambertMaterial, PlaneGeometry, Scene, ShaderMaterial, ShadowMaterial, SphereGeometry, Vector3,
} from 'three';

import { BENCH, benchFade } from './finish.js';

const D2R = Math.PI / 180;
const dirOf = (az, el) => new Vector3(Math.sin(az * D2R) * Math.cos(el * D2R), Math.sin(el * D2R), Math.cos(az * D2R) * Math.cos(el * D2R));

// ---------------------------------------------------------------- reflection environment

/**
 * One soft box: a rectangle seen from the middle of the room. `half` = half width and height as tangents of the half angle, `soft` = width of the
 * fading edge, `fall` = brightness lost from the top to the bottom edge (so a face reflecting it shows a gradient, not a flat white).
 * `along` is the direction its width runs in (made square to the centre direction).
 */
const box = (centre, half, level, { soft = 0.12, fall = 0.35, tint = [1, 1, 1], along = null } = {}) => {
  const c = centre.clone().normalize();
  const u = (along ? along.clone() : new Vector3(0, 1, 0).cross(c)).addScaledVector(c, -(along || new Vector3(0, 1, 0).cross(c)).dot(c)).normalize();
  const v = c.clone().cross(u).normalize();
  if (v.y < 0) v.negate();
  return { c, u, v, half, level, soft, fall, tint };
};
const X = new Vector3(1, 0, 0);
const WARM = [1.0, 0.965, 0.92], COOL = [0.91, 0.945, 1.0];
// The motor lies along x. A turned part can only mirror a given x component, and it differs between the front and the rear view, so the boxes that
// draw the long highlights on the can are long in x. The dark gaps between them are what makes the steel look polished.
const BOXES = [
  box(new Vector3(0.05, 1, -0.22), [1.7, 0.42], 2.8, { along: X, soft: 0.3, fall: 0.45 }),                 // large overhead box
  box(dirOf(180, 33), [2.6, 0.075], 3.8, { along: X, soft: 0.07, fall: 0.15, tint: WARM }),                 // strip light, electronics side
  box(dirOf(180, 4), [2.2, 0.17], 0.6, { along: X, soft: 0.16, fall: 0.6 }),                               // low card, electronics side
  box(dirOf(0, 12), [2.6, 0.1], 2.4, { along: X, soft: 0.1, fall: 0.2, tint: COOL }),                      // strip light, far side
  // the four low cards an upright face mirrors from the views at 142 and 192 to 232 (see the note at the top)
  box(dirOf(40, -20), [0.5, 0.32], 1.2, { soft: 0.34, fall: 0.8 }),                                       // +x faces from the front view (142)
  box(dirOf(142, -24), [0.5, 0.34], 1.05, { soft: 0.34, fall: 0.8, tint: WARM }),                             // -z faces from the default rig view (192) and the rear view
  box(dirOf(220, -22), [0.5, 0.32], 1.0, { soft: 0.34, fall: 0.8, tint: WARM }),                           // -z faces from the front view
  box(dirOf(314, -23), [0.5, 0.32], 1.15, { soft: 0.34, fall: 0.8 }),                                       // -x faces from the default rig view and the rear view
  // upright strips: a clean line down the rounded edges and on anything turned about y or z
  box(dirOf(78, 14), [0.09, 0.8], 2.6, { soft: 0.08, fall: 0.25 }),
  box(dirOf(262, 18), [0.11, 0.8], 2.6, { soft: 0.09, fall: 0.25, tint: COOL }),
];

const vec = (v) => `vec3(${v.x.toFixed(5)}, ${v.y.toFixed(5)}, ${v.z.toFixed(5)})`;
const num = (n) => n.toFixed(4);
const boxGlsl = (b) => `col += softBox(d, ${vec(b.c)}, ${vec(b.u)}, ${vec(b.v)}, vec2(${num(b.half[0])}, ${num(b.half[1])}), ${num(b.soft)}, ${num(b.fall)}) * ${num(b.level)} * vec3(${b.tint.map(num).join(', ')});`;

const studioShader = () => ({
  vertexShader: 'varying vec3 vDir; void main() { vDir = position; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }',
  fragmentShader: `
    varying vec3 vDir;
    float softBox(vec3 d, vec3 c, vec3 u, vec3 v, vec2 half_, float soft, float fall) {
      float w = dot(d, c);
      if (w <= 0.05) return 0.0;
      vec2 p = vec2(dot(d, u), dot(d, v)) / w;
      vec2 m = 1.0 - smoothstep(half_ - soft, half_ + soft, abs(p));
      return m.x * m.y * clamp(1.0 - fall * (0.5 - 0.5 * p.y / half_.y), 0.0, 1.0);
    }
    void main() {
      vec3 d = normalize(vDir);
      // the room: dim above, and a pale sweep under the horizon (the light floor of a product set), darkest straight down under the model
      vec3 col = mix(vec3(0.20, 0.21, 0.23), vec3(0.085, 0.09, 0.105), smoothstep(0.0, 0.75, d.y));
      float sweep = smoothstep(0.06, -0.14, d.y) * (1.0 - 0.65 * smoothstep(-0.35, -0.95, d.y));
      col = mix(col, vec3(0.34, 0.335, 0.325), sweep);
      ${BOXES.map(boxGlsl).join('\n      ')}
      gl_FragColor = vec4(col, 1.0);
    }`,
});

/** The studio as a scene for PMREMGenerator.fromScene: one sphere whose shader paints the room and its soft boxes (linear HDR values). */
export function twinStudio() {
  const scene = new Scene();
  scene.add(new Mesh(new SphereGeometry(10, 64, 32), new ShaderMaterial({ ...studioShader(), side: BackSide, depthWrite: false, toneMapped: false })));
  return scene;
}

// ---------------------------------------------------------------- lights, shadow, floor

/** Everything that casts or receives a shadow, with the exploded parts (mm). */
const SHADOW_BOX = { min: [-250, -16, -235], max: [210, 180, 110] };
const AREA_RADIUS = 45;                  // radius of the key's light disc at its distance: what gives the accumulated shadow its soft edge
const KEY_AZ = 166, KEY_EL = 47;         // 26 degrees beside the default view (192), 24 beside the front view (142), 42 beside the cutaway (208), well above
const KEY_DISTANCE = 480;
const THEMES = {
  // the same lights and shadow flags in both themes, so a theme change never recompiles a shader
  light: { key: 2.9, rim: 0.8, fill: 0.25, hemi: 0.1, floor: 0.2, env: 0.76, bench: '#9a9b9f' },
  dark: { key: 2.5, rim: 1.8, fill: 0.15, hemi: 0.06, floor: 0.42, env: 0.66, bench: '#3a3e45' },
};

/** Sets the shadow camera to just hold SHADOW_BOX as seen from the key (all jitter positions included). */
function frameShadow(key, position, target) {
  const z = position.clone().sub(target).normalize();
  const x = new Vector3(0, 1, 0).cross(z).normalize(), y = z.clone().cross(x);
  const lo = [Infinity, Infinity, Infinity], hi = [-Infinity, -Infinity, -Infinity];
  const p = new Vector3();
  for (let i = 0; i < 8; i++) {
    p.set(...[0, 1, 2].map((k) => ((i >> k) & 1 ? SHADOW_BOX.max[k] : SHADOW_BOX.min[k]))).sub(position);
    [p.dot(x), p.dot(y), -p.dot(z)].forEach((v, k) => { lo[k] = Math.min(lo[k], v); hi[k] = Math.max(hi[k], v); });
  }
  const pad = AREA_RADIUS * 0.6;         // moving the light round its disc tilts the view a little
  Object.assign(key.shadow.camera, { left: lo[0] - pad, right: hi[0] + pad, bottom: lo[1] - pad, top: hi[1] + pad, near: Math.max(1, lo[2] - pad), far: hi[2] + pad });
  key.shadow.camera.updateProjectionMatrix();
}

/**
 * The lights and floor. group: add to the scene. key: the one light with a shadow. jitterKey(u, v), u and v in [-1, 1], moves the key inside its
 * area disc ((0, 0) = rest); averaging frames drawn at several positions gives a soft area shadow. envIntensity: what scene.environmentIntensity
 * should be for the current theme (the engine owns the scene).
 */
export function createStage({ target }) {
  const group = new Group(); group.name = 'torqva-stage';
  const at = (az, el, d) => dirOf(az, el).multiplyScalar(d).add(target);

  const hemi = new HemisphereLight(0xeef2f8, 0x4a4640, THEMES.light.hemi);
  const key = new DirectionalLight(0xfff5ea, THEMES.light.key);
  const rest = at(KEY_AZ, KEY_EL, KEY_DISTANCE);
  key.position.copy(rest); key.target.position.copy(target);
  key.castShadow = true;
  key.shadow.mapSize.set(2048, 2048); key.shadow.bias = -0.0002; key.shadow.normalBias = 0.5; key.shadow.radius = 4;
  frameShadow(key, rest, target);
  const rim = new DirectionalLight(0xd4e1ff, THEMES.light.rim); rim.position.copy(at(356, 48, KEY_DISTANCE)); rim.target = key.target;    // cool edge from behind; high enough that flat tops do not mirror it into the default views
  const fill = new DirectionalLight(0xeaf0ff, THEMES.light.fill); fill.position.copy(at(268, 16, KEY_DISTANCE)); fill.target = key.target;   // lifts the rear end, the shadow side of the default view

  const floor = new Mesh(new PlaneGeometry(1400, 1400), new ShadowMaterial({ opacity: THEMES.light.floor }));
  floor.name = 'floor'; floor.rotation.x = -Math.PI / 2; floor.position.y = -16.05; floor.receiveShadow = true;
  // the bench: a plain matt surface (the simplest material there is: it covers most of the picture) that fades out all round, so the rig stands on something and the page shows beyond it. A setting, not part of the rig.
  const bench = new Mesh(new PlaneGeometry(2 * BENCH.rx, 2 * BENCH.rz).rotateX(-Math.PI / 2), new MeshLambertMaterial({ transparent: true }));
  bench.name = 'bench'; bench.position.set(BENCH.x, floor.position.y, BENCH.z); bench.receiveShadow = true; bench.renderOrder = -1;
  bench.material.onBeforeCompile = (s) => {
    s.vertexShader = `varying vec3 vBench;\n${s.vertexShader.replace('#include <begin_vertex>', '#include <begin_vertex>\nvBench = (modelMatrix * vec4(position, 1.0)).xyz;')}`;
    s.fragmentShader = `varying vec3 vBench;\n${s.fragmentShader.replace('#include <color_fragment>', `#include <color_fragment>\ndiffuseColor.a *= ${benchFade('vBench')};`)}`;
  };
  bench.material.customProgramCacheKey = () => 'bench';
  floor.visible = false;
  group.add(hemi, key, key.target, rim, fill, floor, bench);

  // the two directions across the light, for the disc
  const towards = rest.clone().sub(target).normalize();
  const across = new Vector3(0, 1, 0).cross(towards).normalize(), up = towards.clone().cross(across);

  const stage = {
    group, key, floor, bench, envIntensity: THEMES.light.env,
    setTheme({ dark } = {}) {
      const t = dark ? THEMES.dark : THEMES.light;
      key.intensity = t.key; rim.intensity = t.rim; fill.intensity = t.fill; hemi.intensity = t.hemi; floor.material.opacity = t.floor;
      bench.material.color.set(t.bench);
      stage.envIntensity = t.env;
    },
    /** The bench, or only the shadow the model throws (pictures with a transparent background). */
    showBench(on) { bench.visible = on; floor.visible = !on; },
    setHeight(y) { floor.position.y = bench.position.y = y; },
    setShadowSize(px) {
      if (key.shadow.mapSize.x === px) return;
      key.shadow.mapSize.set(px, px);
      key.shadow.map?.dispose(); key.shadow.map = null;          // made again at the new size on the next shadow pass
    },
    jitterKey(u = 0, v = 0) {
      const k = AREA_RADIUS / Math.max(1, Math.hypot(u, v));     // a corner of the square is pulled onto the disc
      key.position.copy(rest).addScaledVector(across, u * k).addScaledVector(up, v * k);
    },
    dispose() {
      key.shadow.map?.dispose(); key.shadow.map = null;
      for (const m of [floor, bench]) { m.geometry.dispose(); m.material.dispose(); }
    },
  };
  return stage;
}
