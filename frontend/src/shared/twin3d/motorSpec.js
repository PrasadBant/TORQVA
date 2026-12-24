// Dimensions of the drawn motor (millimetres, rig frame of ../twinParts.js: x along the shaft, the mounting face at x = 31, the output end towards +x).
//
// Where each group comes from (docs/reports/digital-twin-photorealistic-v1/REFERENCES.md):
//   DATASHEET       dimensioned on the outline drawing of a commercial 775-size motor (Transmotec 775 series, data sheet page 26)
//   SCALED          visible on that drawing but not dimensioned: scaled from it, about +/- 1 mm
//   REPRESENTATIVE  not visible from outside and not sourced: typical of a two-pole brushed permanent-magnet motor, drawn for understanding only
// RS-775 is a size family, not one motor. Nothing here was measured on the motor of this rig.
export const SPEC_SOURCE = {
  faceX: 'DATASHEET', backX: 'DATASHEET', can: 'DATASHEET', ring: 'SCALED', boss: 'DATASHEET', rearBoss: 'DATASHEET', shaft: 'DATASHEET', screws: 'DATASHEET', terminals: 'DATASHEET',
  faceSlots: 'SCALED', sideSlots: 'SCALED', capSlots: 'SCALED', magnets: 'REPRESENTATIVE', core: 'REPRESENTATIVE', windings: 'REPRESENTATIVE', commutator: 'REPRESENTATIVE', brushes: 'REPRESENTATIVE', bearings: 'REPRESENTATIVE',
};
export const MOTOR = {
  faceX: 31, backX: -35,                                                 // body length 66
  can: { r: 21.2, wall: 1.1, corner: 2.6 },                              // diameter 42.4; wall and corner radius scaled
  ring: { r: 22.3, rIn: 21.25, x0: -7.7, x1: 29.2, gapAt: -90, gapDeg: 15 },     // diameter 44.6 max; a split sleeve round the front part of the can
  boss: { r: 8.75, x1: 36.8 },                                           // diameter 17.5, 5.8 high
  rearBoss: { r: 8.75, x0: -41.5 },                                      // diameter 17.5, 6.5 high
  shaft: { r: 2.5, x0: -44, x1: 50 },                                    // diameter 5, 19 beyond the mounting face, 94 overall
  screws: { r: 2, at: 14.5 },                                            // two M4 holes 29 apart, on the z axis of the rig (a = +/- 90 degrees)
  terminals: { at: 17.5, w: 4.8, t: 0.5, x0: -44.2 },                    // blades 35 apart, on the z axis as well
  faceSlots: { r: 13.5, w: 4.6, deg: 32, at: [45, 135, 225, 315] },      // curved ventilation slots in the front face
  sideSlots: { x: -16.8, w: 6.2, len: 13, at: [-62, -118, 62, 118] },    // rounded ventilation slots in the can, behind the ring
  capSlots: { r: 14, w: 3, deg: 50, at: [45, 135, 225, 315] },
  magnets: { rIn: 15.7, rOut: 19.95, x0: -12, x1: 26, arcDeg: 124, at: [0, 180] },
  core: { r: 15.1, x0: -9, x1: 22 },
  windings: { x0: -15.5, x1: 27.5 },                                     // extent of the end turns
  commutator: { r: 5.6, x0: -30.5, x1: -19 },
  brushes: { x: -25, w: 6, d: 4.2 },
  bearings: { r: 8, front: [31.8, 36.6], rear: [-41, -36.4] },
};
/** Armature slots, coils and commutator segments. ONE constant on purpose: the real count of this motor is not known. */
export const SLOTS = 5;
