// Component metadata for the Digital Twin: one stable id per physical component, what it is, what it measures and where the 3D model places it.
// Pure data, shared by the 3D scene (twin3d/), the inspection panel and the tests. A future CAD model can replace the procedural geometry and keep
// these ids, anchors and explode vectors. Positions are in millimetres in the rig frame: x along the motor shaft (towards the disc), y up from the
// top of the base plate, z away from the viewer of the front view (the electronics side is -z).
//
// Evidence: parts and interfaces from firmware/lib/torqva_core/drivers/pinmap.h and docs/hardware/hardware.md; the disc + magnet + Hall arrangement and the
// base from docs/hardware/TORQVA_WIRING.md (rig build notes); the RS-775 envelope is taken from the data sheet of a commercial 775-size motor (twin3d/motorSpec.js), not from this unit.
// None of the positions is measured on the real rig and the wiring is not verified, so the model is ILLUSTRATIVE, not a CAD-accurate twin.

/** Shaft axis of the motor in the rig frame (mm). */
export const AXIS = { y: 58, z: 25 };

/** Exploded-view offsets (mm at full explosion) per scene node. Everything that turns moves only along the shaft axis. */
export const EXPLODE = {
  // the motor comes apart along its shaft: the can stays on the bracket, the rest is drawn out of its open end in assembly order; the split ring lifts off
  can: [0, 0, 0], ring: [0, 50, 0], stator: [-68, 0, 0], rotor: [-146, 0, 0], rearBell: [-178, 0, 0], bearRear: [-198, 0, 0], bearFront: [14, 0, 0],
  screws: [16, 0, 0], disc: [50, 0, 0], hall: [84, 0, 0],
  accel: [0, 92, 0], temp: [0, 84, -22], base: [0, 0, 0], bracket: [0, 0, 0],
  driver: [0, 36, 0], ina: [0, 44, 0], controller: [0, 40, 0], oled: [0, 52, 0], psu: [0, 26, 0], harness: [0, 0, 0],
  rfid: [0, 44, 0], rfidKey: [0, 44, 0], mic: [0, 60, 0], leds: [0, 48, 0], buzzer: [0, 48, 0],
};

// GPIO assignments of the current firmware (firmware/lib/torqva_core/drivers/pinmap.h). The inventory tests parse that header and compare, so this table
// cannot drift from it silently. `bus` groups the signals of one interface for the wiring view; `net` is the signal name on the board.
export const PINS = {
  driver: [['R_EN', 18, 'digital'], ['L_EN', 21, 'digital'], ['RPWM', 38, 'pwm'], ['LPWM', 39, 'pwm (not driven: forward only)']],
  hall: [['HALL_INPUT', 9, 'digital']],
  ina: [['INA_SDA', 7, 'i2c-1'], ['INA_SCL', 8, 'i2c-1']],
  temp: [['TEMP_DATA', 6, '1-wire']],
  accel: [['ADXL_SDA', 16, 'i2c-0'], ['ADXL_SCL', 17, 'i2c-0']],
  oled: [['OLED_SDA', 4, 'i2c-oled'], ['OLED_SCL', 5, 'i2c-oled']],
  leds: [['LED_MOTOR', 10, 'digital'], ['LED_TEMP', 11, 'digital'], ['LED_ACCEL', 12, 'digital'], ['LED_INA', 13, 'digital'], ['LED_MIC', 42, 'digital']],
  buzzer: [['BUZZER', 14, 'digital']],
  rfid: [['RFID_SS', 1, 'spi'], ['RFID_SCK', 2, 'spi'], ['RFID_MOSI', 3, 'spi'], ['RFID_MISO', 40, 'spi'], ['RFID_RST', 41, 'digital']],
  mic: [['MIC_BCLK', 47, 'i2s'], ['MIC_WS', 48, 'i2s'], ['MIC_DIN', 46, 'i2s']],
};
/** Offset (mm) the RFID key slides by, from its resting place beside the reader to just above the reader, while an RFID event is shown. */
export const KEY_PRESENT = [0, 14, -55];
/** Order of the five sensor-status LEDs (LED1..LED5) as the firmware reports them in `sensor_health_leds`, with the sensor each one belongs to. */
export const LED_ORDER = [['ledHall', 'LED1', 'hall', 'Hall speed sensor'], ['ledTemp', 'LED2', 'temp', 'DS18B20 temperature'], ['ledAccel', 'LED3', 'accel', 'ADXL345 accelerometer'],
  ['ledIna', 'LED4', 'ina', 'INA219 voltage / current'], ['ledMic', 'LED5', 'mic', 'INMP441 microphone']];

// kind: sensor | actuator | controller | structure | power | wiring. `node` is the scene node whose explode offset moves the anchor.
// anchor: where the marker sits on the part; normal: its outward direction (used to dim markers on the far side of the model).
export const COMPONENTS = [
  { id: 'hall', kind: 'sensor', name: 'Speed sensor', part: 'A3144 Hall-effect sensor', node: 'hall', anchor: [55.5, 88, AXIS.z], normal: [1, 0.25, 0.2],
    role: 'Switches once per revolution as the magnet in the disc passes, so the firmware can time the pulses and report shaft speed (rpm).',
    placement: 'On a post facing the disc face, a few millimetres from the magnet path (build notes: 2–5 mm gap). Not measured on the rig.' },
  { id: 'temp', kind: 'sensor', name: 'Housing temperature', part: 'DS18B20 one-wire probe', node: 'temp', anchor: [2, AXIS.y + 19.6, AXIS.z - 19.6], normal: [0, 0.7, -0.7],
    role: 'Digital temperature probe held against the motor can; reports the motor housing temperature.',
    placement: 'Strapped to the can. The real position is not documented; drawn on the upper quarter facing the electronics.' },
  { id: 'accel', kind: 'sensor', name: 'Accelerometer', part: 'ADXL345 accelerometer', node: 'accel', anchor: [14, AXIS.y + 25.4, AXIS.z], normal: [0, 1, -0.15],
    role: 'Reports raw 3-axis acceleration including gravity (about 1 g at rest). The firmware also computes a windowed vibration RMS of the gravity-removed signal from its 400 Hz FIFO samples.',
    placement: 'Mounting position not verified; drawn on top of the can.' },
  { id: 'ina', kind: 'sensor', name: 'Voltage and current', part: 'INA219 current / voltage monitor', node: 'ina', anchor: [-47, 8, -69], normal: [0, 1, -0.3],
    role: 'High-side monitor in the 24 V motor supply: bus voltage and shunt current. The firmware computes power from the two.',
    placement: 'In the supply line between the 24 V supply and the motor driver (docs/hardware/HARDWARE_WIRING.md).' },
  { id: 'driver', kind: 'actuator', name: 'Motor driver', part: 'BTS7960 / IBT-2 driver', node: 'driver', anchor: [5, 30, -75], normal: [0, 1, -0.3],
    role: 'H-bridge that drives the motor from the PWM duty the firmware commands. Forward only: the firmware never drives LPWM.',
    placement: 'On the base beside the motor; wiring from pinmap.h, not verified.' },
  { id: 'controller', kind: 'controller', name: 'Controller', part: 'ESP32-S3 with SH1106 OLED', node: 'controller', anchor: [84, 7.8, -95], normal: [0, 0.3, -1],
    role: 'Runs the TORQVA firmware (ESP32-S3 N16R8): reads the sensors, drives the motor on operator commands and talks to the backend over USB serial or the Wi-Fi link.',
    placement: 'ESP32-S3 DevKitC-1 class board on stand-offs. Layout illustrative.' },
  { id: 'oled', kind: 'indicator', name: 'OLED display', part: 'SH1106 128×64 OLED', node: 'oled', anchor: [122, 21, -45], normal: [0, 0.3, -1],
    role: 'Local status annunciation on the board (software I²C). It is not a control surface. The firmware does not transmit the screen contents, so the twin can only show a reconstruction from telemetry.',
    placement: 'Small stand beside the controller. Position illustrative.', related: ['controller'] },
  { id: 'leds', kind: 'indicator', name: 'Sensor status LEDs', part: 'Five sensor-health LEDs (GPIO 10, 11, 12, 13, 42)', node: 'leds', anchor: [64, 5, -58], normal: [0, 1, 0],
    role: 'One LED per sensor: Hall speed, DS18B20 temperature, ADXL345 accelerometer, INA219 power, INMP441 microphone. Lit state is the firmware-reported health (sensor_health_leds); the twin never lights one itself.',
    placement: 'Strip board beside the controller. LED colours are representative: the colours of the real LEDs are not documented.', related: ['controller'] },
  { id: 'buzzer', kind: 'indicator', name: 'Buzzer', part: 'Sensor-fault buzzer (GPIO 14)', node: 'buzzer', anchor: [92, 8, -58], normal: [0, 1, 0],
    role: 'Sounds for two seconds on a sensor fault. The twin shows only a visual indicator and never plays sound.',
    placement: 'On the LED strip board. Position illustrative.', related: ['controller'] },
  { id: 'rfid', kind: 'sensor', name: 'RFID reader', part: 'RC522 RFID reader (SPI)', node: 'rfid', anchor: [176, 7.4, -61], normal: [0, 1, -0.3],
    role: 'Reads the registered key. A registered key starts the motor at 1500 RPM or stops it, through the same firmware command path as the website; an unregistered key does nothing. Key identifiers are shown pseudonymised.',
    placement: 'Flat on stand-offs at the end of the base. Layout illustrative: the real mounting is not documented.', related: ['rfidKey', 'controller'] },
  { id: 'rfidKey', kind: 'accessory', name: 'RFID key', part: 'Registered RFID key', node: 'rfidKey', anchor: [172, 5.5, -16], normal: [0, 1, -0.3],
    role: 'The physical key presented to the reader. Its drawn position is illustrative: the twin does not know where the real key is. It moves to the reader only to show a reported RFID event (or a labelled simulation event) and never sends a command.',
    placement: 'Drawn at rest beside the reader.', related: ['rfid'] },
  { id: 'mic', kind: 'sensor', name: 'Microphone', part: 'INMP441 I²S MEMS microphone', node: 'mic', anchor: [170, 37, 25], normal: [-1, 0.4, -0.3],
    role: 'Digital microphone: the firmware analyses 1024-point FFT frames and reports a relative level in dBFS (uncalibrated, not dB SPL), RMS, peak, crest factor, dominant frequency and band energies.',
    placement: 'On a short post facing the motor. Position illustrative: the real mounting is not documented.' },
  { id: 'motor', kind: 'structure', name: 'DC motor', part: 'RS-775 24 V brushed DC motor', node: 'can', anchor: [6, AXIS.y + 6.4, AXIS.z - 20.8], normal: [0, 0.3, -0.95],
    role: 'Permanent-magnet brushed motor: steel can with two ferrite magnets, a wound armature, commutator and carbon brushes in the rear end bell.',
    placement: 'Bolted through its front face to an angle bracket on the base. Internals are drawn from the motor type, not from this unit.', related: ['hall', 'ina', 'temp', 'accel'] },
  { id: 'shaft', kind: 'structure', name: 'Shaft and disc', part: 'Output shaft, hub and disc with magnet', node: 'disc', anchor: [51, AXIS.y - 26, AXIS.z - 26], normal: [0.8, -0.2, -0.5],
    role: 'The rotating output: 5 mm shaft, clamping hub and a disc carrying the magnet the Hall sensor sees.',
    placement: 'Disc size is illustrative. Rotation direction depends on the (unverified) motor polarity and is drawn one way only.', related: ['hall'] },
  { id: 'base', kind: 'structure', name: 'Base and bracket', part: 'Rigid base plate and motor bracket', node: 'base', anchor: [-150, 0, 60], normal: [0, 1, 0],
    role: 'Rigid base the motor is screwed to, clamped to the bench (build notes). Material and size are illustrative.',
    placement: 'The build notes call for plywood, MDF or metal; drawn as a dark plate.' },
  { id: 'psu', kind: 'power', name: '24 V supply', part: '24 V DC motor supply', node: 'psu', anchor: [-120, 38, -75], normal: [0, 1, -0.3],
    role: 'Separate, current-limited 24 V supply for the motor. Logic is powered from USB. Not monitored by the twin except through the INA219.',
    placement: 'Drawn on the base for compactness; in practice a bench supply.', related: ['ina'] },
  { id: 'harness', kind: 'wiring', name: 'Wiring', part: 'Power and signal wiring', node: 'harness', anchor: [128, 2.4, -105], normal: [0, 1, -0.3],
    role: 'Power: supply → INA219 (high side) → BTS7960 → motor terminals. Signals: each sensor and the driver to the ESP32-S3; the RC522 on the SPI bus (GPIO 1, 2, 3, 40, 41) and the INMP441 on the I²S bus (GPIO 47, 48, 46).',
    placement: 'Routes are a representative layout drawn for readability: the pin assignments follow pinmap.h, the cable paths, colours and connectors of the real rig are not documented and not verified. Hidden in the exploded view; the Wiring switch hides it.', related: ['ina', 'driver', 'controller', 'rfid', 'mic'] },
];

/**
 * The parts inside and on the motor: selectable on their own, always children of the `motor` component. They are not in COMPONENTS, because they carry no
 * reading, no wiring and no evidence of their own (the rig has one sensor on the housing, none inside). `basis` says how the drawn shape is supported; see
 * twin3d/motorSpec.js. `observed`: the components whose readings relate to this part, never a reading OF this part.
 */
// Where a motor label points. `anchor` is on the part's own surface; `alt` is a second such point for a part with two ends or two sides, used when the first faces away.
// `cut` is [x, radius] inside a part the motor section cuts: in the cutaway the label points at its section face. `inside`: covered while the motor is closed.
export const MOTOR_PARTS = [
  { id: 'm-can', name: 'Casing', part: 'Drawn steel can with the front face', node: 'can', anchor: [-22, AXIS.y + 15, AXIS.z - 15], normal: [0, 0.7, -0.7], cut: [-16, 20.8], material: 'Plated steel (typical)', basis: 'Outer size from a 775 data sheet',
    role: 'Holds the magnets, the front bearing and the end cap, and is the surface the motor is bolted by. Its curved and side slots let cooling air through.', related: ['temp', 'accel'] },
  { id: 'm-ring', name: 'Flux ring', part: 'Split steel sleeve round the can', node: 'ring', anchor: [16, AXIS.y + 15.8, AXIS.z - 15.8], normal: [0, 0.7, -0.7], cut: [16, 21.9], material: 'Steel (typical)', basis: 'Diameter from a 775 data sheet, length scaled from its drawing',
    role: 'Thickens the can over the magnets. Many motors of this size carry one; whether this motor does is not documented.', related: ['temp'] },
  { id: 'm-magnets', name: 'Magnets', part: 'Two arc-shaped permanent magnets', node: 'stator', anchor: [16, AXIS.y + 19.8, AXIS.z], normal: [0, 1, -0.2], cut: [16, 18.2], inside: true, material: 'Ferrite (typical)', basis: 'Representative: not visible from outside',
    role: 'Fixed to the inside of the can. They make the steady magnetic field the armature turns in.' },
  { id: 'm-armature', name: 'Rotor core', part: 'Laminated steel armature core', node: 'rotor', anchor: [6.5, AXIS.y + 15, AXIS.z], normal: [0, 1, -0.2], inside: true, material: 'Electrical steel laminations (typical)', basis: 'Representative: the slot count of this motor is not known',
    role: 'Turns with the shaft and carries the windings in its slots. It is built from thin insulated sheets to limit eddy currents.', related: ['hall'] },
  { id: 'm-windings', name: 'Windings', part: 'Enamelled copper coils', node: 'rotor', anchor: [-12, AXIS.y + 11.5, AXIS.z], normal: [-0.2, 1, -0.2], inside: true, material: 'Enamelled copper wire (typical)', basis: 'Representative: turns, wire size and connection are not known',
    role: 'Turn with the armature. The force on their current in the magnetic field is what drives the shaft.', related: ['ina', 'hall'] },
  { id: 'm-commutator', name: 'Commutator', part: 'Segmented copper ring', node: 'rotor', anchor: [-27.5, AXIS.y + 5.9, AXIS.z], normal: [0, 1, -0.2], inside: true, material: 'Copper segments on an insulating core (typical)', basis: 'Representative: the segment count is not known',
    role: 'Turns with the shaft and slides under the two fixed brushes.', related: ['ina'] },
  { id: 'm-shaft', name: 'Armature shaft', part: '5 mm steel shaft', node: 'rotor', anchor: [44, AXIS.y + 2.5, AXIS.z], normal: [0.9, 0.5, 0], alt: { anchor: [-43, AXIS.y + 2.5, AXIS.z], normal: [-0.9, 0.5, 0] }, material: 'Ground steel (typical)', basis: 'Diameter and projection from a 775 data sheet',
    role: 'Carries the armature in the two bearings and brings the rotation out to the hub and disc.', related: ['hall'] },
  { id: 'm-brushes', name: 'Brushes', part: 'Two carbon brushes with holders and springs', node: 'rearBell', anchor: [-25, AXIS.y + 2.1, AXIS.z - 9], normal: [0, 0.5, -0.85], alt: { anchor: [-25, AXIS.y + 2.1, AXIS.z + 9], normal: [0, 0.5, 0.85] }, inside: true, material: 'Carbon brush, brass holder (typical)', basis: 'Representative: the brush gear of this motor is not documented',
    role: 'Stay still in the end cap and are pressed on the commutator by springs. They wear with use.', related: ['ina'] },
  { id: 'm-bearing-front', name: 'Front bearing', part: 'Shaft bearing in the front boss', node: 'bearFront', anchor: [36.6, AXIS.y + 7.4, AXIS.z], normal: [0.9, 0.5, -0.2], cut: [34.2, 7.4], material: 'Bearing steel (typical)', basis: 'Representative: drawn as a shielded ball bearing, but some 775 motors use sintered bushings',
    role: 'Holds the output end of the shaft and lets it turn. The rig has no bearing sensor: the accelerometer on the housing measures the vibration of the whole motor.', related: ['accel', 'temp'] },
  { id: 'm-bearing-rear', name: 'Rear bearing', part: 'Shaft bearing in the end cap', node: 'bearRear', anchor: [-41, AXIS.y + 7.4, AXIS.z], normal: [-0.9, 0.5, -0.2], cut: [-38.7, 7.4], inside: true, material: 'Bearing steel (typical)', basis: 'Representative: drawn as a shielded ball bearing, but some 775 motors use sintered bushings',
    role: 'Holds the rear end of the shaft behind the commutator. The rig has no bearing sensor.', related: ['accel', 'temp'] },
  { id: 'm-endcap', name: 'End cap', part: 'Rear cover with the brush gear', node: 'rearBell', anchor: [-35.2, AXIS.y + 17, AXIS.z], normal: [-0.9, 0.4, 0], cut: [-34.9, 17], material: 'Plated steel (typical)', basis: 'Boss size from a 775 data sheet, slots scaled from its drawing',
    role: 'Closes the can at the back and carries the rear bearing, the brush holders and the terminals.', related: ['temp'] },
  { id: 'm-terminals', name: 'Terminals', part: 'Two blade terminals', node: 'rearBell', anchor: [-39.5, AXIS.y, AXIS.z - 17.7], normal: [-0.6, 0.2, -0.7], alt: { anchor: [-39.5, AXIS.y, AXIS.z + 17.7], normal: [-0.6, 0.2, 0.7] }, material: 'Tinned brass (typical)', basis: 'Size and spacing from a 775 data sheet',
    role: 'Fixed in the end cap; the two motor wires connect here.', related: ['driver', 'ina'] },
  { id: 'm-screws', name: 'Mounting screws', part: 'Two M4 screws', node: 'screws', anchor: [39.8, AXIS.y + 2.8, AXIS.z - 14.5], normal: [1, 0.1, -0.3], material: 'Steel (typical)', basis: 'Thread and spacing from a 775 data sheet, head drawn as a socket cap',
    role: 'Clamp the front face of the motor to the bracket.' },
].map((p) => ({ kind: 'motorpart', parent: 'motor', placement: `${p.basis}. Drawn from the motor type, not from this unit.`, ...p }));

/** Pieces of the other components that can be selected on their own. Like the motor parts they carry no reading and no evidence of their own. */
export const RIG_PARTS = [
  { id: 's-disc', parent: 'shaft', name: 'Hub and disc', part: 'Clamping hub with the disc', node: 'disc', anchor: [49.8, AXIS.y - 26, AXIS.z - 19], normal: [0.9, -0.2, -0.4], material: 'Aluminium (drawn)', basis: 'The build notes name a disc; its size and holes are illustrative',
    role: 'Turns with the shaft and carries the magnet.' },
  { id: 's-magnet', parent: 'shaft', name: 'Disc magnet', part: 'Small magnet for the Hall sensor', node: 'disc', anchor: [51.3, AXIS.y + 30, AXIS.z], normal: [1, 0.2, -0.1], material: 'Neodymium (hardware notes)', basis: 'The hardware notes name one magnet; its size and place on the disc are illustrative',
    role: 'Passes the Hall sensor once per revolution.' },
  { id: 'b-plate', parent: 'base', name: 'Base plate', part: 'Plate with four rubber feet', node: 'base', anchor: [-150, 0, 60], normal: [0, 1, 0], material: 'Plywood, MDF or metal (build notes)', basis: 'Size and material are illustrative', role: 'Carries everything and keeps the motor from twisting.' },
  { id: 'b-bracket', parent: 'base', name: 'Motor bracket', part: 'Angle bracket at the motor face', node: 'bracket', anchor: [35, 84, AXIS.z - 22], normal: [1, 0.2, -0.3], material: 'Aluminium (drawn)', basis: 'The mounting of the real motor is not documented; the bracket is illustrative', role: 'Holds the motor by its front face.' },
  { id: 'b-cradle', parent: 'base', name: 'Rear support', part: 'Block with a rubber liner under the can', node: 'base', anchor: [-26, 16, AXIS.z - 19], normal: [-0.2, 0.2, -1], material: 'Aluminium and rubber (drawn)', basis: 'Illustrative: not documented on the rig', role: 'Supports the rear end of the motor.' },
  { id: 'w-power', parent: 'harness', name: 'Supply wiring', part: '24 V supply, through the INA219, to the driver', node: 'harness', anchor: [-37, 3.4, -96], normal: [0, 1, -0.3], material: 'Stranded copper wire (drawn)', basis: 'Order of connection from the hardware notes; route, colour and connectors are illustrative', role: 'Brings the motor supply to the driver. The INA219 measures the current in this wiring.' },
  { id: 'w-motor', parent: 'harness', name: 'Motor leads', part: 'Two wires from the driver to the motor terminals', node: 'harness', anchor: [-68, 14, 23], normal: [-0.6, 0.6, -0.4], material: 'Stranded copper wire (drawn)', basis: 'Order of connection from the hardware notes; route, colour and connectors are illustrative', role: 'Carry the switched motor current. No sensor measures the current in these two wires.' },
  { id: 'w-signal', parent: 'harness', name: 'Signal wiring', part: 'Low-voltage wires between the boards', node: 'harness', anchor: [36, 2.6, -52], normal: [0, 1, -0.2], material: 'Thin jumper wires (drawn)', basis: 'Signals from the firmware pin map; routes, colours and connectors are illustrative', role: 'Connects each sensor and the driver inputs to the controller.' },
  { id: 'w-usb', parent: 'harness', name: 'USB cable', part: 'USB link to the computer', node: 'harness', anchor: [20, 4, -108], normal: [0, 0.8, -0.6], material: 'Shielded cable (drawn)', basis: 'The interface is documented; the route is illustrative', role: 'Powers the controller and carries telemetry and commands to the backend computer.' },
].map((p) => ({ kind: 'rigpart', placement: `${p.basis}.`, ...p }));

export const COMPONENT = Object.fromEntries([...COMPONENTS, ...MOTOR_PARTS, ...RIG_PARTS].map((c) => [c.id, c]));
/** Components that carry no sensor reading of their own (selectable for identification only). Indicators (LEDs, OLED, buzzer) are supplied by the mode mapping with their reported state. */
export const STRUCTURE_IDS = COMPONENTS.filter((c) => !['sensor', 'actuator', 'controller', 'indicator'].includes(c.kind)).map((c) => c.id);
export const KIND_LABEL = { sensor: 'Sensor', actuator: 'Actuator (motor driver)', controller: 'Controller', structure: 'Mechanical part', power: 'Power supply', wiring: 'Wiring', motorpart: 'Motor part', rigpart: 'Part of the rig', indicator: 'Indicator', accessory: 'Accessory' };

/** Where a component's marker is at explode factor `f` (0 assembled, 1 fully exploded). */
export function anchorAt(id, f = 0) {
  const c = COMPONENT[id];
  if (!c) return null;
  const e = EXPLODE[c.node] || [0, 0, 0];
  return [c.anchor[0] + e[0] * f, c.anchor[1] + e[1] * f, c.anchor[2] + e[2] * f];
}

// Animation speed is the reported speed divided by this factor, so a 1500 rpm shaft turns once every 1.6 s instead of 25 times a second.
export const SPIN_SCALE = 40;
/** Presentation angular velocity (rad/s) for a reported speed; 0 for anything that is not a finite positive number. */
export const spinRate = (rpm) => (typeof rpm === 'number' && Number.isFinite(rpm) && rpm > 0 ? ((2 * Math.PI * rpm) / 60) / SPIN_SCALE : 0);
/** Advance the drawn shaft angle by one frame. Driven by elapsed time, so the rate does not depend on the frame rate; long gaps are clamped. */
export function advanceAngle(angle, rpm, dtSeconds) {
  const dt = Math.min(Math.max(dtSeconds || 0, 0), 0.1);
  return (angle + spinRate(rpm) * dt) % (2 * Math.PI);
}
