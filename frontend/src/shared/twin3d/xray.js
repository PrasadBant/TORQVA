// See-through casing for the X-ray view: only the outline glows (surfaces seen edge-on), so the parts inside keep their own look. Drawn after them, writes no
// depth, and is clipped like the part it stands for. An illustration: the real casing is steel.
import { AdditiveBlending, Color, FrontSide, NormalBlending, ShaderMaterial } from 'three';

/** Motor parts drawn see-through, and how strongly their outline shows. */
export const XRAY_PARTS = { 'm-can': 0.75, 'm-ring': 0.5, 'm-endcap': 0.6, 'm-magnets': 0.55 };

export function createGhost(strength, clippingPlanes) {
  return new ShaderMaterial({
    transparent: true, depthWrite: false, side: FrontSide, clipping: !!clippingPlanes, clippingPlanes: clippingPlanes || null,
    uniforms: { uColor: { value: new Color('#7fa6d8') }, uStrength: { value: strength } },
    vertexShader: /* glsl */`
      #include <clipping_planes_pars_vertex>
      varying vec3 vN; varying vec3 vV;
      void main() { vec4 mvPosition = modelViewMatrix * vec4(position, 1.0); vN = normalMatrix * normal; vV = -mvPosition.xyz; gl_Position = projectionMatrix * mvPosition;
        #include <clipping_planes_vertex>
      }`,
    fragmentShader: /* glsl */`
      #include <common>
      #include <clipping_planes_pars_fragment>
      uniform vec3 uColor; uniform float uStrength; varying vec3 vN; varying vec3 vV;
      void main() {
        #include <clipping_planes_fragment>
        float edge = pow(1.0 - abs(dot(normalize(vN), normalize(vV))), 2.4);
        gl_FragColor = vec4(uColor, clamp(0.05 + edge * uStrength, 0.0, 0.9));
        #include <tonemapping_fragment>
        #include <colorspace_fragment>
      }`,
  });
}
export const setGhostTheme = (m, dark) => { m.uniforms.uColor.value.set(dark ? '#8fb6ea' : '#3f5f8c'); m.blending = dark ? AdditiveBlending : NormalBlending; };
