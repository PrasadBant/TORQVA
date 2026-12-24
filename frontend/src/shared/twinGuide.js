// Plain-language guide to every component of the Digital Twin, for a reader who has never studied motors. Pure text plus references to readings the page
// already shows: it holds no value, makes no diagnosis and says for each part how sure the model is that it looks like this on the real rig.
//
// Sources: firmware/lib/torqva_core/drivers/pinmap.h (what the firmware is configured for), docs/hardware/ (build notes), docs/reports/
// digital-twin-photorealistic-v1/REFERENCES.md (outer motor sizes). How a brushed permanent-magnet motor works is general engineering knowledge.

/** How a part's presence and shape are supported. None of these means "seen on the rig": nothing in the repository verifies the wiring or the layout. */
export const PRESENCE = {
  configured: { label: 'Fitted by configuration', text: 'The current firmware is configured for it. The wiring and the position on the rig are not verified.' },
  documented: { label: 'Fitted by documentation', text: 'Named in the hardware notes. Its size, shape and position in the model are illustrative.' },
  outline: { label: 'Outer motor part', text: 'Its outline follows a data sheet of a 775-size motor, not a measurement of this motor.' },
  internal: { label: 'Illustrative internal part', text: 'Typical of this kind of motor. Nobody has opened or measured this motor for the model.' },
};
/** What the rig knows about the part itself. */
export const SIGNAL = {
  measured: { label: 'Measured', text: 'This part produces a measurement.' },
  commanded: { label: 'Commanded, not measured', text: 'The value shown is what the firmware was told to do, not a measurement.' },
  reported: { label: 'State reported', text: 'The controller reports its state. It is not a physical measurement.' },
  indirect: { label: 'Not measured itself', text: 'Sensors elsewhere on the rig can show an effect of it. They cannot prove which part is the cause.' },
  none: { label: 'No reading', text: 'No sensor of the rig relates to it.' },
};

// Readings that may show a problem: [component, [reading keys]]. The two modes name some readings differently, so the first key that exists is used.
const RPM = ['hall', ['rpm']], CURRENT = ['ina', ['current']], VOLTAGE = ['ina', ['voltage']], POWER = ['ina', ['power']], HOUSING = ['temp', ['housing']],
  VIB = ['accel', ['vibration', 'vib_rms']], SOUND = ['mic', ['sound_dbfs']], DUTY = ['driver', ['duty']], LEDS = ['leds', ['leds_on']], KEYS = ['rfid', ['rfid_keys']];

const g = (presence, signal, where, what, how, why, signs, reads = []) => ({ presence, signal, where, what, how, why, signs, reads });

export const GUIDE = {
  motor: g('documented', 'indirect', 'In the middle of the rig, held by the bracket.', 'Turns electrical power into rotation.',
    'Current in copper coils is pushed sideways by magnets. The coils sit on the shaft, so the push turns the shaft.', 'It is the machine that TORQVA watches: every other part feeds it, holds it or measures it.',
    ['Turns slower than asked', 'Gets hotter than usual', 'Shakes or sounds different', 'Draws more current for the same work'], [RPM, CURRENT, HOUSING, VIB]),
  'm-ring': g('outline', 'indirect', 'Around the front half of the casing.', 'Adds steel around the magnets.', 'Steel guides magnetism the way a pipe guides water. More steel lets less of it escape.',
    'A stronger field gives more turning force for the same current.', ['A loose sleeve can rattle'], [VIB, SOUND]),
  'm-can': g('outline', 'indirect', 'The outside of the motor.', 'Holds all the parts in line and protects them.', 'A formed steel tube. It never turns. Its slots let air in, and it closes the magnetic path between the two magnets.',
    'If it is not held firmly, the shaft no longer runs true.', ['Hot to the touch', 'Strong shaking', 'Blocked air slots'], [HOUSING, VIB]),
  'm-screws': g('outline', 'indirect', 'Through the bracket into the front face.', 'Clamp the motor to its bracket.', 'Two screws press the front face flat against the bracket.', 'The motor pushes back when it turns the shaft. Without a firm hold it would twist.',
    ['Shaking grows', 'Rattling'], [VIB, SOUND]),
  'm-endcap': g('outline', 'indirect', 'The rear cover of the motor.', 'Closes the back and holds the brushes, the terminals and the rear bearing.', 'A pressed steel cover fixed in the end of the casing. It never turns.',
    'It keeps the brushes exactly over the commutator.', ['Buzzing at the back', 'Smell of heat near the brushes'], [HOUSING, SOUND]),
  'm-terminals': g('outline', 'indirect', 'Two metal tabs at the back.', 'Connect the motor to its two supply wires.', 'Each tab leads to one brush inside. Current enters by one and leaves by the other.',
    'A poor contact here wastes power as heat.', ['Warm or dark connector', 'Motor cuts out when touched or shaken'], [CURRENT, VOLTAGE]),
  'm-bearing-front': g('internal', 'indirect', 'In the round boss at the front.', 'Holds the output end of the shaft and lets it turn easily.', 'Small steel balls roll between two rings, so the shaft rolls instead of rubbing.',
    'It carries the weight and pull of the disc.', ['Grinding or whining sound', 'More shaking', 'More current at the same speed'], [VIB, SOUND, CURRENT]),
  'm-magnets': g('internal', 'indirect', 'Fixed inside the casing, one on each side.', 'Make a steady magnetic field across the motor.', 'They are permanent magnets, so they need no electricity. One side is a north pole and the other a south pole.',
    'The coils can only push against this field. No field means no turning force.', ['Weaker motor after strong heating', 'Higher current for the same load'], [CURRENT, RPM, HOUSING]),
  'm-armature': g('internal', 'indirect', 'On the shaft, between the magnets.', 'The turning iron core that carries the coils.', 'It is a stack of thin steel sheets with slots for the wire. Thin sheets stop unwanted currents that would only make heat.',
    'It brings the magnetic field close to the coils and passes their push to the shaft.', ['Shaking once per turn if it is out of balance'], [VIB, RPM]),
  'm-windings': g('internal', 'indirect', 'Copper wire wound in the slots of the rotor core.', 'Carry the current that makes the turning force.', 'A wire with current in a magnetic field is pushed sideways. Many turns of wire add their pushes together.',
    'This is where electricity becomes force. It is also where most of the heat is made.', ['Overheating', 'Weak or uneven turning', 'Burnt smell'], [CURRENT, HOUSING, RPM]),
  'm-commutator': g('internal', 'indirect', 'A ring of copper bars at the back of the shaft.', 'Switches the current from coil to coil as the shaft turns.', 'It turns under the still brushes. Each bar touches a brush for a moment and passes the current to its coil.',
    'Without switching, the push would reverse every half turn and the shaft would only rock back and forth.', ['Sparking at the back', 'Uneven speed', 'Electrical noise'], [CURRENT, RPM]),
  'm-brushes': g('internal', 'indirect', 'On both sides of the commutator, fixed in the end cap.', 'Pass current from the still wires to the turning copper ring.', 'Springs press two carbon blocks lightly on the copper. The blocks slide while the ring turns.',
    'They are made to wear slowly, so they are often the first part of a brushed motor to wear out.', ['Sparking', 'Motor starts badly or cuts out', 'Black dust'], [CURRENT, RPM, SOUND]),
  'm-bearing-rear': g('internal', 'indirect', 'In the middle of the end cap.', 'Holds the rear end of the shaft.', 'Like the front bearing: balls or a smooth bush let the shaft turn with little friction.',
    'It keeps the commutator centred under the brushes.', ['Noise from the back', 'More shaking'], [VIB, SOUND]),
  'm-shaft': g('outline', 'indirect', 'Through the whole motor and out of the front.', 'Brings the rotation out of the motor.', 'A steel rod fixed to the rotor core. When the core is pushed round, the rod turns with it.',
    'It is the output: whatever the motor drives is fixed here.', ['Wobbling disc', 'Shaking that grows with speed'], [RPM, VIB]),
  shaft: g('documented', 'indirect', 'At the front end of the motor.', 'The part that turns: the shaft with its disc.', 'The motor turns the shaft, the hub grips the shaft, and the disc turns with the hub.', 'This is the mechanical output, and its speed is what the Hall sensor counts.',
    ['Wobble', 'Shaking once per turn when weight is uneven', 'Speed drops under load'], [RPM, VIB]),
  's-disc': g('documented', 'indirect', 'On the front end of the shaft.', 'Turns with the shaft and carries the magnet.', 'A split ring is screwed tight on the shaft and holds the disc square to it.', 'Uneven weight on the disc is an easy way to show what imbalance does.',
    ['Shaking once per turn', 'Disc slips on the shaft'], [VIB, RPM]),
  's-magnet': g('documented', 'indirect', 'Near the edge of the disc.', 'Marks one point of the turning disc.', 'Each time it passes the Hall sensor, the sensor switches once.', 'If it were missing, the rig could not count turns.',
    ['Speed reading drops to zero while the disc still turns'], [RPM]),
  base: g('documented', 'indirect', 'Under everything.', 'Holds the motor and the electronics in place.', 'The motor is bolted to a bracket, and the bracket to a stiff plate.', 'A soft or loose mount shakes more and hides what the motor itself is doing.',
    ['Shaking grows', 'Rattling', 'Parts creep out of place'], [VIB, SOUND]),
  'b-plate': g('documented', 'indirect', 'The flat plate at the bottom.', 'A stiff floor for the rig.', 'Its weight and its rubber feet take up shaking.', 'It must be clamped to the bench so that the motor cannot twist the rig.', ['Rig moves on the bench', 'Rattling feet'], [VIB]),
  'b-bracket': g('documented', 'indirect', 'Upright plate at the front of the motor.', 'Holds the motor by its front face.', 'The motor face sits flat on it and two screws clamp it.', 'It takes the full twisting force of the motor.', ['Shaking grows with speed', 'Loose screws'], [VIB]),
  'b-cradle': g('documented', 'indirect', 'Under the rear of the motor.', 'Supports the back of the motor.', 'A block with a soft liner fits the round casing.', 'It keeps the motor level.', ['Motor sags or buzzes on the block'], [VIB]),
  hall: g('configured', 'measured', 'On a post facing the disc.', 'Measures how fast the shaft turns.', 'It switches when a magnet comes close. The controller times the switches and works out turns per minute (rpm).',
    'Speed is the most direct sign that the motor does what it was asked.', ['Speed reads zero or jumps', 'Reading missing or invalid'], [RPM]),
  temp: g('configured', 'measured', 'Held against the motor casing.', 'Measures the temperature of the motor casing.', 'A small chip in a steel tip measures its own temperature and sends it as a number.',
    'A motor that works too hard or cools badly gets hot. The coils inside can be much hotter than the casing.', ['Reading missing', 'Reading does not rise when the motor warms up'], [HOUSING]),
  accel: g('configured', 'measured', 'On top of the motor.', 'Measures shaking.', 'A tiny weight on springs inside the chip moves when the motor shakes, in three directions. It says nothing about speed or current.',
    'Imbalance, loose mounting and worn bearings usually show up as shaking first.', ['Flat line while the motor runs', 'Reading missing or invalid'], [VIB]),
  ina: g('configured', 'measured', 'In the supply line, before the driver.', 'Measures the voltage and the current of the motor supply.', 'The current flows through a tiny resistor. The chip measures the very small voltage across it. Power is worked out from the two.',
    'A motor that is overloaded or stuck draws more current. This is the supply current into the driver, not the current in one motor coil.', ['Current reads zero while the motor turns', 'Reading missing'], [CURRENT, VOLTAGE, POWER]),
  mic: g('configured', 'measured', 'On a small post facing the motor.', 'Listens to the motor.', 'A tiny membrane moves with the sound. The controller reports how loud it is and which tones it hears. The level is not calibrated.',
    'Bearings and brushes often sound different before they fail.', ['Level never changes', 'Reading missing'], [SOUND]),
  rfid: g('configured', 'reported', 'At the end of the plate.', 'Reads the key that may start or stop the motor.', 'It sends out a weak radio field. A key held close answers with its number.', 'It lets a person with a registered key use the rig without the website.',
    ['Key is not recognised', 'Reader reported as not healthy'], [KEYS]),
  rfidKey: g('configured', 'reported', 'Drawn beside the reader. The real key can be anywhere.', 'Identifies its owner to the reader.', 'It has no battery. The radio field of the reader powers its small chip.', 'Only registered keys do anything.', ['Not recognised by the reader'], [KEYS]),
  controller: g('configured', 'reported', 'On the front of the plate.', 'The small computer of the rig.', 'It reads every sensor many times a second, sends the readings to the website and passes on the commands of the operator to the driver.',
    'Without it there are no readings and no control.', ['No connection', 'Readings stop or become old'], [LEDS]),
  driver: g('configured', 'commanded', 'Between the supply and the motor, under the finned metal block.', 'Decides how much power reaches the motor.', 'It switches the supply on and off thousands of times a second. On for longer means more power. This share is called duty.',
    'The controller is far too weak to run a motor directly. The driver does the heavy work.', ['Very hot metal block', 'Motor does not react to commands'], [DUTY, CURRENT]),
  psu: g('documented', 'indirect', 'Drawn on the base plate, next to the current sensor. In practice it can stand beside the rig.', 'Supplies 24 volts for the motor.', 'It turns mains power into low, steady voltage.', 'The controller has its own supply over USB, so readings go on when the motor power is off.',
    ['Voltage sags when the motor works hard', 'Motor stops and starts'], [VOLTAGE, CURRENT]),
  oled: g('configured', 'none', 'On a small stand by the controller.', 'Shows short messages on the rig itself.', 'Each dot of the screen makes its own light. The controller writes the text.', 'It helps someone standing at the rig. The screen in the model stays dark because its content is not sent to the website.', ['Dark or frozen screen']),
  leds: g('configured', 'reported', 'On the strip beside the controller.', 'One light for each sensor: lit means healthy.', 'The controller switches each light on while that sensor works.', 'A quick look tells which sensor needs attention.', ['A light stays off'], [LEDS]),
  buzzer: g('configured', 'none', 'At the end of the light strip.', 'Beeps when a sensor stops working.', 'A small disc bends back and forth and makes a tone.', 'It warns people who are not looking at the screen. The model never plays a sound.', ['No beep when a sensor is unplugged']),
  harness: g('documented', 'indirect', 'Across the plate.', 'Connects all the parts.', 'Thick wires carry motor power. Thin wires carry signals.', 'Most faults of a self-built rig are loose or wrong connections.', ['Readings come and go', 'Motor cuts out', 'Warm connector'], [CURRENT, VOLTAGE]),
  'w-power': g('documented', 'indirect', 'From the supply through the INA219 to the driver.', 'Brings 24 volts to the driver.', 'Current flows out through one wire and back through the other.', 'The INA219 sits in this line, so its reading is the current in these wires.', ['Voltage drops at high current', 'Warm wire'], [CURRENT, VOLTAGE]),
  'w-motor': g('documented', 'indirect', 'From the driver to the back of the motor.', 'Carry the motor current.', 'The driver sends the current in fast pulses. The motor smooths them out.', 'The current here is not measured. It differs from the supply current while the driver switches.', ['Motor cuts out when the wires move'], [CURRENT, DUTY]),
  'w-signal': g('configured', 'indirect', 'Thin wires to the controller.', 'Carry readings and control signals.', 'Low voltages switch on and off to send numbers.', 'They must stay away from the motor wires, which can disturb them.', ['A sensor drops out', 'Readings jump'], [LEDS]),
  'w-usb': g('configured', 'none', 'From the controller off the front of the plate.', 'Links the rig to the computer.', 'It powers the controller and carries readings and commands. The rig can also use Wi-Fi.', 'Without a link the website cannot know what the rig is doing.', ['Website shows the device as not connected']),
};

/** The readings a guide entry refers to, looked up in the page's own parts: [{ part, reading | null }]. Nothing is computed. */
export function guideReadings(id, parts) {
  return (GUIDE[id]?.reads || []).map(([part, keys]) => {
    const p = parts.find((x) => x.id === part);
    return { part, keys, reading: p?.readings.find((r) => keys.includes(r.key)) || null };
  });
}

/**
 * How it works: from the electrical input to the turning shaft. `demo` names the moving drawing of the step (twin3d/streams.js) and `view` what is opened for it.
 * `look`: direction of the camera [azimuth, polar] where the arrows can only be read from one side (field and push lie across the shaft: seen from its end).
 * All movement in the tour is an illustration at a made-up slow speed; no step shows a live value.
 */
export const HOW_STEPS = [
  { id: 'supply', focus: null, view: { subject: 'rig' }, demo: 'supply', title: 'Electricity comes in', text: 'The supply gives 24 volts. Current flows through the INA219, which measures it, and on to the driver.' },
  { id: 'driver', focus: 'driver', view: { subject: 'rig' }, demo: 'motor', title: 'The driver sets the amount', text: 'The driver switches the current on and off very fast. The longer it is on, the more power the motor gets. The controller tells it how long.' },
  { id: 'brushes', focus: 'm-brushes', view: { subject: 'motor', cutaway: true }, demo: 'contact', title: 'Current enters the turning part', text: 'Two still carbon blocks, the brushes, press on a copper ring on the shaft. Current slides from the blocks into the ring and on to the coils.' },
  { id: 'field', focus: 'm-magnets', view: { subject: 'motor', cutaway: true }, demo: 'field', look: [-58, 66], title: 'Magnets make a field', text: 'Two magnets sit inside the casing. Their magnetism always points the same way, across the coils. It needs no electricity.' },
  { id: 'force', focus: 'm-windings', view: { subject: 'motor', cutaway: true }, demo: 'force', look: [-80, 60], title: 'The field pushes the coils', text: 'A wire that carries current in a magnetic field is pushed sideways. Above the shaft the push goes one way and below it the other way, so the shaft is turned.' },
  { id: 'commutator', focus: 'm-commutator', view: { subject: 'motor', cutaway: true }, demo: 'commutate', look: [-80, 60], title: 'The ring keeps it turning', text: 'As the shaft turns, the next copper bars reach the brushes. Fresh coils take over, so the push always goes the same way round.' },
  { id: 'rotation', focus: null, view: { subject: 'motor', xray: true }, demo: 'rotate', look: [-66, 62], title: 'The shaft turns, the casing stays', text: 'Coils, copper ring and shaft turn together in the two bearings. The casing, the magnets and the brushes stay still.' },
  { id: 'output', focus: 'shaft', view: { subject: 'rig' }, demo: 'output', title: 'Rotation comes out', text: 'The shaft turns the disc: this is the useful output. A magnet on the disc passes the Hall sensor once per turn, and TORQVA counts the turns.' },
];

/** Guided inspection: one component at a time, from the outside of the motor to its core and back out through the shaft. */
export const INSPECT_STEPS = [
  ['motor', {}], ['m-ring', {}], ['m-can', {}], ['m-endcap', {}], ['m-terminals', {}], ['m-screws', { subject: 'rig' }], ['m-bearing-front', { cutaway: true }], ['m-magnets', { cutaway: true }], ['m-armature', { cutaway: true }],
  ['m-windings', { cutaway: true }], ['m-commutator', { cutaway: true }], ['m-brushes', { cutaway: true }], ['m-bearing-rear', { cutaway: true }], ['m-shaft', { xray: true }], ['shaft', { subject: 'rig' }],
].map(([id, view]) => ({ id, focus: id, view: { subject: 'motor', ...view } }));
