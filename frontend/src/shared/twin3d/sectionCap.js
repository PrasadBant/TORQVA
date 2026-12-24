// Section faces of the cutaway. The solids are closed, so where a clipping plane removes the near half, the pixels that show a back face are exactly the
// pixels of the cut. This material is drawn on the back faces only and colours them as the flat cut itself: the view ray is intersected with the active
// section plane, which gives the place of the hatching. The depth stays that of the back face, so the wall of a cavity, which lies in front of it, wins:
// a hollow part must not look solid. It is a drawing convention (engineering hatching), not a photo of a cut part.
// The alpha of CAP_ALPHA tells the image pipeline that the pixel is a flat cut: its depth is not the cut's, so it takes no ambient occlusion.
import { BackSide, Color, ShaderMaterial, Vector4 } from 'three';

export const CAP_ALPHA = 1.25;                                   // a canvas clamps it to 1
const VERT = /* glsl */`
#include <clipping_planes_pars_vertex>
varying vec3 vWorld;
void main() {
  vec4 world = modelMatrix * vec4(position, 1.0);
  vWorld = world.xyz;
  vec4 mvPosition = viewMatrix * world;
  gl_Position = projectionMatrix * mvPosition;
  #include <clipping_planes_vertex>
}`;
const FRAG = /* glsl */`
#include <common>
#include <clipping_planes_pars_fragment>
uniform vec3 uColor; uniform vec4 uPlane; uniform vec3 uTint; uniform float uOrtho; uniform vec3 uViewDir;
varying vec3 vWorld;
void main() {
  #include <clipping_planes_fragment>
  vec3 dir = uOrtho > 0.5 ? uViewDir : normalize(vWorld - cameraPosition);
  float dn = dot(uPlane.xyz, dir);
  float t = abs(dn) < 1e-4 ? 0.0 : -(dot(uPlane.xyz, vWorld) + uPlane.w) / dn;      // from the back face to the cut plane, along the view ray
  vec3 p = vWorld + dir * t;
  // hatching at 45 degrees in the plane, 1.5 mm pitch, faded out before it would alias
  vec3 n = normalize(uPlane.xyz), a = normalize(abs(n.x) > 0.9 ? cross(n, vec3(0.0, 1.0, 0.0)) : cross(n, vec3(1.0, 0.0, 0.0))), b = cross(n, a);
  float h = (dot(p, a) + dot(p, b)) / 1.5, w = fwidth(h);
  float line = 1.0 - smoothstep(0.10, 0.10 + w * 1.5, abs(fract(h) - 0.5));
  vec3 col = uColor * (0.92 - 0.30 * line * (1.0 - smoothstep(0.25, 0.6, w)));
  gl_FragColor = vec4(col + uTint, ${CAP_ALPHA});
  #include <tonemapping_fragment>
  #include <colorspace_fragment>
}`;

/** color: the material's own colour; clip: the mesh's clipping planes; active: the section plane being shown (shared, updated by the engine). */
export function createCap(color, clip, active) {
  const base = new Color(color), l = base.getHSL({}).l;
  base.multiplyScalar(l > 0.5 ? 0.8 : 1).lerp(new Color('#8a8f96'), l < 0.12 ? 0.25 : 0);       // very dark materials keep a readable face
  const m = new ShaderMaterial({
    vertexShader: VERT, fragmentShader: FRAG, side: BackSide, clipping: true, clippingPlanes: clip,
    uniforms: { uColor: { value: base }, uTint: { value: new Color(0, 0, 0) }, uPlane: active?.plane || { value: new Vector4(0, -1, 0, 1e6) }, uOrtho: active?.ortho || { value: 0 }, uViewDir: active?.viewDir || { value: null } },
  });
  return m;
}
