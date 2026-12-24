// Image pipeline of the 3D twin: one multisampled scene pass, ambient occlusion from that pass's own depth, tone mapping, and an average over many
// slightly different images once nothing moves. Rasterisation only: no ray or path tracing.
//
//   frame()   one complete image (used while the camera or the shaft moves in the presets that shade moving images)
//   sample()  adds one image to the running average and shows the average so far. The engine shifts the camera by a fraction of a pixel (smooth edges),
//             the key light inside its area (soft shadows) and, for depth of field, the camera inside its lens before each one.
//
// Ambient occlusion reads the depth of the picture itself, so it is right in the section views too: removed material leaves no shading behind.
import {
  AddEquation, CustomBlending, DepthTexture, FloatType, GLSL1, GLSL3, HalfFloatType, Matrix4, NearestFilter, NoBlending, OneFactor, RawShaderMaterial, UnsignedIntType, WebGLRenderTarget,
} from 'three';
import { GTAOPass } from 'three/addons/postprocessing/GTAOPass.js';
import { FullScreenQuad } from 'three/addons/postprocessing/Pass.js';

const VERT = /* glsl */`precision highp float; attribute vec3 position; attribute vec2 uv; varying vec2 vUv; void main() { vUv = uv; gl_Position = vec4(position.xy, 0.0, 1.0); }`;
// picture x occlusion, tone mapped, still linear. The floor is transparent (it only carries shadow), so there the occlusion becomes extra shadow opacity.
const COMPOSE = /* glsl */`precision highp float;
uniform sampler2D tPicture, tOcclusion; uniform float uOcclusion, uWeight; varying vec2 vUv;
#include <tonemapping_pars_fragment>
void main() {
  vec4 c = texture2D(tPicture, vUv);
  float cut = clamp((c.a - 1.0) * 4.0, 0.0, 1.0);           // flat section faces (sectionCap.js) take no occlusion
  c.a = min(c.a, 1.0);
  float o = mix(1.0, texture2D(tOcclusion, vUv).r, uOcclusion * (1.0 - cut));
  c.rgb = NeutralToneMapping(max(c.rgb, 0.0) * o);
  c.a = c.a + (1.0 - c.a) * (1.0 - o) * 0.55;
  gl_FragColor = vec4(c.rgb, clamp(c.a, 0.0, 1.0)) * uWeight;
}`;
const SHOW = /* glsl */`precision highp float;
uniform sampler2D tMean; uniform float uScale; varying vec2 vUv;
float grain(vec2 p) { return fract(52.9829189 * fract(dot(p, vec2(0.06711056, 0.00583715)))) - 0.5; }
void main() {
  vec4 c = texture2D(tMean, vUv) * uScale;
  c.rgb /= max(c.a, 1e-4);                                  // the canvas is blended over the page after the gamma step, so gamma applies to the plain colour (else edges glow)
  vec3 s = mix(c.rgb * 12.92, 1.055 * pow(max(c.rgb, vec3(1e-6)), vec3(1.0 / 2.4)) - 0.055, step(0.0031308, c.rgb));
  gl_FragColor = vec4((s + grain(gl_FragCoord.xy) / 255.0) * c.a, c.a);      // half a step of noise: smooth gradients show no bands
}`;

// Direction of the surface at each pixel, from the depth of its neighbours (on each axis the side that continues the surface, so edges stay sharp). Made once
// per image: without it the occlusion shaders repeat this inside their sampling loops, which more than doubled the start-up compile time.
const VERT3 = /* glsl */`precision highp float; in vec3 position; in vec2 uv; out vec2 vUv; void main() { vUv = uv; gl_Position = vec4(position.xy, 0.0, 1.0); }`;
const NORMAL = /* glsl */`precision highp float; precision highp sampler2D;
uniform sampler2D tDepth; uniform mat4 uUnproject; in vec2 vUv; out vec4 outColor;
float at(ivec2 p) { return texelFetch(tDepth, p, 0).x; }
vec3 view(vec2 uv, float d) { vec4 p = uUnproject * vec4(vec3(uv, d) * 2.0 - 1.0, 1.0); return p.xyz / p.w; }
void main() {
  vec2 px = 1.0 / vec2(textureSize(tDepth, 0)); ivec2 p = ivec2(gl_FragCoord.xy);
  float c = at(p);
  if (c >= 1.0) { outColor = vec4(0.5, 0.5, 1.0, 1.0); return; }
  float l = at(p - ivec2(1, 0)), r = at(p + ivec2(1, 0)), b = at(p - ivec2(0, 1)), t = at(p + ivec2(0, 1));
  bool left = abs(2.0 * l - at(p - ivec2(2, 0)) - c) < abs(2.0 * r - at(p + ivec2(2, 0)) - c), below = abs(2.0 * b - at(p - ivec2(0, 2)) - c) < abs(2.0 * t - at(p + ivec2(0, 2)) - c);
  vec3 o = view(vUv, c);
  vec3 dx = left ? o - view(vUv - vec2(px.x, 0.0), l) : view(vUv + vec2(px.x, 0.0), r) - o, dy = below ? o - view(vUv - vec2(0.0, px.y), b) : view(vUv + vec2(0.0, px.y), t) - o;
  outColor = vec4(normalize(cross(dx, dy)) * 0.5 + 0.5, 1.0);
}`;
const quadMaterial = (fragmentShader, uniforms, extra = {}) => new RawShaderMaterial({ glslVersion: GLSL1, vertexShader: VERT, fragmentShader, uniforms, depthTest: false, depthWrite: false, blending: NoBlending, toneMapped: false, ...extra });
const halton = (i, b) => { let f = 1, r = 0; for (let n = i + 1; n > 0; n = Math.floor(n / b)) { f /= b; r += f * (n % b); } return r; };
/** Evenly spread point k of a unit disc. */
const disc = (k, b0, b1) => { const r = Math.sqrt(halton(k, b0)), a = 2 * Math.PI * halton(k, b1); return [r * Math.cos(a), r * Math.sin(a)]; };
/** Offsets of averaged image k: sub-pixel shift (pixels, -0.5..0.5), point on the light, point on the lens (unit discs). Image 0 is not shifted. */
export function sampleOffsets(k) {
  if (k === 0) return { pixel: [0, 0], light: [0, 0], lens: [0, 0] };
  return { pixel: [halton(k, 2) - 0.5, halton(k, 3) - 0.5], light: disc(k, 5, 7), lens: disc(k, 11, 13) };
}

export class Pipeline {
  constructor(renderer, scene, camera) {
    this.renderer = renderer; this.scene = scene;
    this.scene3d = new WebGLRenderTarget(1, 1, { type: HalfFloatType, samples: 4, depthTexture: new DepthTexture(1, 1, UnsignedIntType) });
    const meanType = renderer.extensions?.has?.('EXT_float_blend') && renderer.extensions.has('EXT_color_buffer_float') ? FloatType : HalfFloatType;
    this.mean = new WebGLRenderTarget(1, 1, { type: meanType, depthBuffer: false });
    this.ao = new GTAOPass(scene, camera, 1, 1);
    this.ao.output = GTAOPass.OUTPUT.Off;                                       // only its occlusion map is used: composed below together with the tone mapping
    this.surface = new WebGLRenderTarget(1, 1, { type: HalfFloatType, depthBuffer: false, minFilter: NearestFilter, magFilter: NearestFilter });
    this.normals = quadMaterial(NORMAL, { tDepth: { value: this.scene3d.depthTexture }, uUnproject: { value: new Matrix4() } }, { glslVersion: GLSL3, vertexShader: VERT3 });
    this.ao.setGBuffer(this.scene3d.depthTexture, this.surface.texture);
    this.ao.normalRenderTarget.setSize = () => {};                              // its own normal buffer is never drawn: keep it at one pixel
    this.ao.updateGtaoMaterial({ radius: 9, distanceExponent: 1.4, thickness: 6, scale: 1.25, samples: 16, distanceFallOff: 1 });
    this.ao.updatePdMaterial({ lumaPhi: 10, depthPhi: 2, normalPhi: 3, radius: 5, rings: 2, samples: 16 });
    this.compose = quadMaterial(COMPOSE, { tPicture: { value: this.scene3d.texture }, tOcclusion: { value: this.ao.gtaoMap }, uOcclusion: { value: 1 }, uWeight: { value: 1 }, toneMappingExposure: { value: 1 } });
    this.add = quadMaterial(COMPOSE, this.compose.uniforms, { blending: CustomBlending, blendEquation: AddEquation, blendSrc: OneFactor, blendDst: OneFactor, blendSrcAlpha: OneFactor, blendDstAlpha: OneFactor, transparent: true });
    this.show = quadMaterial(SHOW, { tMean: { value: this.mean.texture }, uScale: { value: 1 } });
    this.quad = new FullScreenQuad(null);
  }
  /** The render target the scene is drawn into: programs compiled ahead must be compiled for it. */
  get target() { return this.scene3d; }
  setSize(w, h) {
    if (w === this.w && h === this.h) return;
    this.w = w; this.h = h;
    this.scene3d.setSize(w, h); this.mean.setSize(w, h); this.surface.setSize(w, h); this.ao.setSize(w, h);
  }
  setOcclusion(samples) { if (samples !== this.aoSamples) { this.aoSamples = samples; this.ao.updateGtaoMaterial({ samples }); } }

  /** Scene + occlusion into the (tone mapped, linear) mean buffer. weight 1 replaces it; otherwise it is added. */
  draw(camera, { occlusion = true, weight = 1, first = true }) {
    const r = this.renderer, ao = this.ao;
    r.setRenderTarget(this.scene3d); r.clear(); r.render(this.scene, camera);
    if (occlusion) {
      ao.camera = camera;
      const persp = camera.isPerspectiveCamera ? 1 : 0;
      if (ao.gtaoMaterial.defines.PERSPECTIVE_CAMERA !== persp) for (const m of [ao.gtaoMaterial, ao.pdMaterial]) { m.defines.PERSPECTIVE_CAMERA = persp; m.needsUpdate = true; }
      this.normals.uniforms.uUnproject.value.copy(camera.projectionMatrixInverse);
      r.setRenderTarget(this.surface); this.quad.material = this.normals; this.quad.render(r);
      ao.render(r, null, this.scene3d);
    }
    const u = this.compose.uniforms;
    u.uOcclusion.value = occlusion ? 1 : 0; u.uWeight.value = weight; u.toneMappingExposure.value = r.toneMappingExposure;
    const auto = r.autoClear;
    r.setRenderTarget(this.mean); r.autoClear = false;
    if (first) r.clear();
    this.quad.material = first ? this.compose : this.add; this.quad.render(r);
    r.autoClear = auto;
  }
  present(scale) {
    const r = this.renderer;
    this.show.uniforms.uScale.value = scale;
    r.setRenderTarget(null); this.quad.material = this.show; this.quad.render(r);
  }
  /** One complete image. */
  frame(camera, occlusion) { this.draw(camera, { occlusion }); this.present(1); }
  /** Image k of n of the average, then show the average of the first k + 1. */
  sample(camera, occlusion, k, n, show = true) { this.draw(camera, { occlusion, weight: 1 / n, first: k === 0 }); if (show) this.present(n / (k + 1)); }

  /** Materials to compile ahead of the first frame. */
  warmMaterials() { return [this.normals, this.ao.gtaoMaterial, this.ao.pdMaterial, this.compose, this.add, this.show]; }
  dispose() {
    const ao = this.ao;
    ao.dispose(); ao.gtaoMaterial.dispose(); ao.blendMaterial.dispose();        // GTAOPass.dispose() leaves those two, which the kept renderer would then hold
    this.compose.dispose(); this.add.dispose(); this.show.dispose(); this.normals.dispose(); this.surface.dispose(); this.quad.dispose();
    this.scene3d.depthTexture.dispose(); this.scene3d.dispose(); this.mean.dispose();
  }
}
