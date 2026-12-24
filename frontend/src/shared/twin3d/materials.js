// Material library of the 3D twin (physically based; colours in sRGB).
import { MeshPhysicalMaterial } from 'three';
import { pcbTexture, silkTexture } from './look.js';
import { createFinish } from './finish.js';
import { TILE, createSurfaces, supplyLabel } from './surfaces.js';

/** Material names of the five status LEDs, LED1..LED5 (the engine lights them individually). */
export const LED_MATS = ['ledHall', 'ledTemp', 'ledAccel', 'ledIna', 'ledMic'];
/** Colour of each LED when lit (representative: the real LED colours are not documented). */
export const LED_LIT = { ledHall: '#34d27a', ledTemp: '#f0a82c', ledAccel: '#3b82f6', ledIna: '#ef4444', ledMic: '#e5e7eb' };

/** Material library (physically based; colours in sRGB). */
export const MATERIALS = {
  // the motor (its geometry carries UVs in millimetres: u along the direction of the finish, v across it). Metals carry measured-like base colours.
  canSteel: { color: '#babbba', metalness: 1, roughness: 0.3 }, ringSteel: { color: '#95989c', metalness: 1, roughness: 0.42 }, capSteel: { color: '#bbbcbb', metalness: 1, roughness: 0.36 },
  shaftSteel: { color: '#cbccce', metalness: 1, roughness: 0.17 }, bearingSteel: { color: '#c3c5c7', metalness: 1, roughness: 0.22 }, bearingShield: { color: '#a3a7aa', metalness: 1, roughness: 0.38 },
  laminate: { color: '#96999e', metalness: 1, roughness: 0.45 }, slotLiner: { color: '#b9a27a', metalness: 0, roughness: 0.55 }, wire: { color: '#b56a3d', metalness: 1, roughness: 0.34 },
  commutatorCu: { color: '#c58761', metalness: 1, roughness: 0.3 }, insulator: { color: '#4a3526', metalness: 0, roughness: 0.45 }, spring: { color: '#c6c8ca', metalness: 1, roughness: 0.26 },
  moulded: { color: '#1d1f22', metalness: 0, roughness: 0.42 }, tinned: { color: '#cbc9c4', metalness: 1, roughness: 0.34 }, ink: { color: '#23262b', metalness: 0, roughness: 0.6 }, redMark: { color: '#b3261e', metalness: 0, roughness: 0.4 },
  vent: { color: '#0d0f12', metalness: 0, roughness: 0.9 },
  labelPSU: { color: '#ffffff', metalness: 0, roughness: 0.5 },          // printed rating label (labelTexture)
  ferrite: { color: '#3b3d42', metalness: 0, roughness: 0.68 },
  copper: { color: '#c98a63', metalness: 1, roughness: 0.32 },
  dark: { color: '#191b1e', metalness: 0, roughness: 0.55 },
  carbon: { color: '#26272a', metalness: 0.25, roughness: 0.62 },
  brass: { color: '#cfae62', metalness: 1, roughness: 0.3 },
  alu: { color: '#c3c6c9', metalness: 1, roughness: 0.34 },
  nickel: { color: '#d2ccc0', metalness: 1, roughness: 0.24 },
  basePlate: { color: '#464a50', metalness: 0.15, roughness: 0.58 },      // powder-coated plate: mid grey, so it stands back in both themes
  bracket: { color: '#a9acae', metalness: 1, roughness: 0.42 },           // satin (bead-blasted) aluminium
  rubber: { color: '#18191b', metalness: 0, roughness: 0.95 },
  fastener: { color: '#55585d', metalness: 1, roughness: 0.38 },
  pcbBlack: { color: '#161a1f', metalness: 0.1, roughness: 0.55 },
  pcbRed: { color: '#8e2b25', metalness: 0.1, roughness: 0.5 },
  pcbBlue: { color: '#21499a', metalness: 0.1, roughness: 0.5 },
  pcbPurple: { color: '#3b3390', metalness: 0.1, roughness: 0.5 },
  pcbGreen: { color: '#24553c', metalness: 0.1, roughness: 0.55 },
  chip: { color: '#121418', metalness: 0.2, roughness: 0.4 },
  gold: { color: '#e3bd66', metalness: 1, roughness: 0.3 },
  shield: { color: '#c2c2be', metalness: 1, roughness: 0.34 },
  terminal: { color: '#2b6fb0', metalness: 0.05, roughness: 0.55 },
  heatsink: { color: '#a3a6a9', metalness: 1, roughness: 0.4 },
  glass: { color: '#050608', metalness: 0, roughness: 0.07 },
  ledHall: { color: '#1d5a33', metalness: 0, roughness: 0.25 }, ledTemp: { color: '#7a5418', metalness: 0, roughness: 0.25 }, ledAccel: { color: '#1d3a7a', metalness: 0, roughness: 0.25 },
  ledIna: { color: '#7a1d1d', metalness: 0, roughness: 0.25 }, ledMic: { color: '#6d7078', metalness: 0, roughness: 0.25 },
  keyBlue: { color: '#1b4aa8', metalness: 0.05, roughness: 0.4 }, silkRC522: { color: '#f4f4f0', metalness: 0, roughness: 0.6 }, silkINMP441: { color: '#f4f4f0', metalness: 0, roughness: 0.6 },
  psu: { color: '#9b9ea1', metalness: 1, roughness: 0.46 },
  stainless: { color: '#bdbebd', metalness: 1, roughness: 0.3 },
  fr4: { color: '#8f8a5a', metalness: 0, roughness: 0.62 },        // glass-epoxy core, seen on the milled board edges
  wireRed: { color: '#a3211b', metalness: 0, roughness: 0.55 }, wireBlack: { color: '#1d1f22', metalness: 0, roughness: 0.6 },
  wireGrey: { color: '#7e848d', metalness: 0, roughness: 0.6 }, wirePurple: { color: '#6b5fa8', metalness: 0, roughness: 0.6 },
  wireBlue: { color: '#285d9c', metalness: 0, roughness: 0.6 }, wireGreen: { color: '#2a7a4d', metalness: 0, roughness: 0.6 }, wireOrange: { color: '#c06f28', metalness: 0, roughness: 0.6 },
  usb: { color: '#2b2e33', metalness: 0, roughness: 0.65 },
};
/** Physically based extras per material (clear coat on enamel, solder mask, glass and lenses). */
const PHYSICAL = {
  // Few distinct feature sets on purpose: every combination of clearcoat / anisotropy / map is its own shader program to compile.
  wire: { clearcoat: 1, clearcoatRoughness: 0.12 },
  pcbBlack: { clearcoat: 0.7, clearcoatRoughness: 0.28 }, pcbRed: { clearcoat: 0.7, clearcoatRoughness: 0.28 },
  pcbBlue: { clearcoat: 0.7, clearcoatRoughness: 0.28 }, pcbPurple: { clearcoat: 0.7, clearcoatRoughness: 0.28 }, pcbGreen: { clearcoat: 0.7, clearcoatRoughness: 0.28 },
  chip: { clearcoat: 0.35, clearcoatRoughness: 0.5, roughness: 0.5 },
  glass: { clearcoat: 1, clearcoatRoughness: 0.03 },
  ledHall: { clearcoat: 1, clearcoatRoughness: 0.05 }, ledTemp: { clearcoat: 1, clearcoatRoughness: 0.05 }, ledAccel: { clearcoat: 1, clearcoatRoughness: 0.05 }, ledIna: { clearcoat: 1, clearcoatRoughness: 0.05 }, ledMic: { clearcoat: 1, clearcoatRoughness: 0.05 },
  keyBlue: { clearcoat: 0.8, clearcoatRoughness: 0.2 },
  terminal: { clearcoat: 0.3, clearcoatRoughness: 0.4 },
  wireRed: { roughness: 0.45 }, wireBlack: { roughness: 0.5 },
};
/** Finishes. Few distinct combinations on purpose: each one is another shader program to compile. */
// turned / drawn metal: lines in the roughness. No anisotropy: its direction comes from the UVs triangle by triangle, which drew spokes on the
// end faces and the disc; the long highlights on round parts come from the strip lights instead.
const TURNED = new Set(['canSteel', 'ringSteel', 'capSteel', 'shaftSteel', 'bearingSteel', 'bearingShield', 'commutatorCu', 'alu']);
// grained surfaces on millimetre UVs: strength of the normal map
const GRAIN = { ferrite: 0.35, carbon: 0.25, moulded: 0.1 };
const PLATE = { size: [380, 220], grain: 24 };        // the base plate's UVs run 0..1 over its faces (mm, see buildBase)

/** Colour of the section face of each material where it differs from the surface colour: flat, readable and still telling the material. */
const CAP = {
  canSteel: '#b7bcc2', ringSteel: '#a7adb4', capSteel: '#b1b6bc', shaftSteel: '#c9cdd2', bearingSteel: '#c2c7cc', bearingShield: '#9aa1a8', laminate: '#8f969f',
  wire: '#c4713c', commutatorCu: '#cf8a5f', ferrite: '#50545c', carbon: '#3d4046', moulded: '#4a4e55', insulator: '#7a5b40', brass: '#c4a45c',
};

const PCB_SEED = { pcbBlack: 3, pcbRed: 5, pcbBlue: 9, pcbPurple: 13, pcbGreen: 17 };

/** One library per rig: make(name) gives a new material (each part is highlighted on its own), capColor(name) the colour of its section face. */
export function createMaterials() {
  const pcbTex = Object.fromEntries(Object.entries(PCB_SEED).map(([k, seed]) => [k, pcbTexture(MATERIALS[k].color, seed)]));
  const silk = { silkRC522: silkTexture('RC522'), silkINMP441: silkTexture('INMP441') };
  const surfaces = createSurfaces(), finish = createFinish(), label = supplyLabel();
  const grain = (m, strength, ru, rv) => {
    const rough = surfaces.get('grain', ru, rv);
    if (!rough) return;
    m.roughnessMap = rough; m.roughness = Math.min(1, m.roughness / 0.8);
    m.normalMap = surfaces.get('bump', ru, rv); m.normalScale.set(strength, strength);
  };
  return {
    make(mat) {
      const m = new MeshPhysicalMaterial({ ...MATERIALS[mat], ...(PHYSICAL[mat] || {}), envMapIntensity: 1 });
      if (pcbTex[mat]) { m.map = pcbTex[mat]; m.color.set('#ffffff'); }
      if (silk[mat]) { m.map = silk[mat]; m.color.set('#ffffff'); m.transparent = true; m.alphaTest = 0.4; m.polygonOffset = true; m.polygonOffsetFactor = -2; }
      if (mat === 'labelPSU') { if (label) m.map = label; else m.color.set('#e9ebee'); }
      if (TURNED.has(mat)) {
        const t = surfaces.get('turned', 1 / TILE.turned);
        if (t) { m.roughnessMap = t; m.roughness /= 0.8; }
      }
      if (mat in GRAIN) grain(m, GRAIN[mat], 1 / TILE.grain, 1 / TILE.grain);
      if (mat === 'basePlate') grain(m, 0.12, PLATE.size[0] / PLATE.grain, PLATE.size[1] / PLATE.grain);
      if (mat === 'laminate') m.map = surfaces.get('lamination', 1 / TILE.lamination);
      if (mat === 'wire') m.map = surfaces.get('enamel', 1 / TILE.enamel);
      return finish.patch(m, mat, { fades: mat === 'usb' });       // the USB cable runs off over the bench and fades out with it
    },
    capColor: (mat) => CAP[mat] || MATERIALS[mat].color,
    dispose() { [...Object.values(pcbTex), ...Object.values(silk)].forEach((t) => t?.dispose()); label?.dispose(); surfaces.dispose(); finish.dispose(); },
  };
}
