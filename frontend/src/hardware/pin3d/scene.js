// Scene model of the 3D hardware twin. PURE: no Three.js, no DOM. It turns what the backend already reports into the things the 3D view draws and the side panel
// explains, and it is the single place where the two other pin views and the 3D view agree on what a selection means.
//
//   pins         GET /hardware/pins          every signal, its GPIO, direction, class, bus, verification (parsed from firmware pinmap.h by hardware_registry.py)
//   pins.wiring  (same payload)              power, ground, passives and the motor-power path as DOCUMENTED intent (docs, with source quotes), not verified on the rig
//   inventory    useInventory(stream).data   per-component state, evidence, measurements (hardware_registry.py descriptor + states)
//
// No GPIO number, signal name or component name is written in the frontend. What IS written here is presentation: which side of the controller a registry group sits on,
// and a one-line plain-language description per component id. A component the registry adds later lands in the bay (and on the breadboard) of its registry group and
// gets its registry text. The breadboard workspace (boards, holes, jumpers, passives, cables, nets, layout) is breadboard.js.
//
// What the data does not say, the model does not draw: the development board is NOT_VERIFIED (so pads are in logical GPIO order, never a header drawing). The firmware
// records no power, ground or motor-power connection; what the documentation states about them is drawn as a second, distinct source ("documented intent, not verified
// on the rig") and nothing else.
import { stateMeta } from '../hwUtil.js';
import { signalCategory } from '../pinStyle.js';
import { ILLUSTRATIVE_TEXT, holeStrip, isHoleOn, normaliseWiring, parseHole, planWorkspace, resolveNet, stripIdOf, netOfHole } from './breadboard.js';

export const PAD_PITCH = 2.54;
const INTERNAL_RESERVED = /flash|psram|not present|outside/i;   // module-internal or non-existent GPIOs: not pads a person could wire to

/**
 * Which connections a filter shows. Firmware signal wires never show under `power` or `documented`: the firmware records no power or ground connection. `power` shows the
 * documented power / ground jumpers and motor-power cables; `documented` shows those plus the documented passives.
 */
export const FILTERS = [
  { key: 'all', label: 'All connections' },
  { key: 'power', label: 'Power and ground' },
  { key: 'sensors', label: 'Measurement sensors' },
  { key: 'buses', label: 'Communication buses' },
  { key: 'motor', label: 'Motor and driver' },
  { key: 'peripherals', label: 'Peripherals' },
  { key: 'documented', label: 'Documented power & passives' },
  { key: 'selected', label: 'Selected only' },
];
const BUS_CLASSES = new Set(['i2c', 'spi', 'i2s', 'onewire']);
const MOTOR_SIDE_GROUPS = new Set(['Motor and drive', 'Motor power']);

/** One plain sentence per component id for a first-time user. A registry component without an entry falls back to the registry's own description. */
export const BEGINNER = {
  esp32: 'The controller. It reads the sensors, drives the motor driver and talks to this computer over USB or Wi-Fi.',
  motor: 'The RS-775 DC motor. The rig turns it; the firmware records none of its power wiring, so any motor-power cable shown is documented intent, not verified.',
  bts7960: 'The motor driver. It switches the motor supply on and off very quickly (PWM) to set the motor speed.',
  a3144: 'The Hall sensor. It pulses once per magnet passing, which the controller turns into shaft speed (RPM).',
  ina219: "Measures the motor's electrical voltage and current.",
  ds18b20: 'A digital thermometer on the motor housing.',
  adxl345: 'A 3-axis accelerometer that measures vibration.',
  inmp441: 'A digital microphone. The controller derives sound features from it; raw audio is never sent.',
  rc522: 'An RFID reader. A registered card presented to it starts or stops the motor through the normal authenticated path.',
  sh1106: 'A small status display. It only shows information; nothing is read back from it.',
  leds: 'Five status LEDs, one per sensor, mirroring each sensor-health state.',
  buzzer: 'Sounds on a new sensor fault and while a protective trip is latched.',
};

/**
 * The five viewing modes (the V2 studio spec). Every mode but Inspect draws what the filter allows; Inspect draws only what the selection touches. Beginner and
 * Engineering keep their wiring when something is selected (the selection highlights, the engine fades the rest).
 */
export const MODES = [
  { key: 'overview', label: 'Overview', hint: 'The whole rig with every connection and component labels' },
  { key: 'beginner', label: 'Beginner', hint: 'Top-down breadboard view with large labels and plain language' },
  { key: 'realistic', label: 'Realistic 3D', hint: 'The full assembly, free camera' },
  { key: 'inspect', label: 'Inspect', hint: 'Select a part, pin or wire to see only its connections' },
  { key: 'engineering', label: 'Engineering', hint: 'GPIO, nets, protocols, direction and verification in a table' },
];
export const MODE_KEYS = MODES.map((m) => m.key);
/** True for every mode that draws the filtered wiring (all but Inspect). */
export const isWiringMode = (mode) => MODE_KEYS.includes(mode) && mode !== 'inspect';

/** Which side of the controller a registry group is benched on (presentation only). A group this table does not know goes in front, with the peripherals. */
const GROUP_SIDE = { Controller: 'centre', Sensors: 'back' };
/** Used only when the inventory does not describe a component (it has not loaded, or the registry omitted it): where its id has always been benched. */
const FALLBACK_GROUP = { esp32: 'Controller', motor: 'Motor and drive', bts7960: 'Motor and drive', a3144: 'Sensors', ina219: 'Sensors', ds18b20: 'Sensors', adxl345: 'Sensors', inmp441: 'Sensors', rc522: 'Peripherals', sh1106: 'Peripherals', leds: 'Peripherals', buzzer: 'Peripherals' };
const GROUP_LABEL = { Sensors: 'Measurement sensors', 'Motor and drive': 'Motor and driver' };

const uniq = (a) => [...new Set(a)];
const sentence = (t) => String(t || '').split(/(?<=\.)\s/)[0];

/**
 * Build the scene model. `pins` is required (the API payload), `inventory` is optional (the composed inventory; without it the model still has every wired
 * component, just without live state).
 */
export function buildSceneModel(pins, inventory = null) {
  const rows = pins?.rows || [];
  const items = Object.fromEntries((inventory?.items || []).map((i) => [i.id, i]));
  const gpioInfo = Object.fromEntries((pins?.gpios || []).map((g) => [g.gpio, g]));
  const notFitted = (pins?.not_fitted || []).map((n) => n.name);

  // ---- components: every registry component (with or without pins) in the order of the registry, then any wired component the registry did not list
  const order = uniq([...(inventory?.items || []).map((i) => i.id), ...rows.map((r) => r.component)]);
  const components = order.map((id) => {
    const item = items[id] || null;
    const cRows = rows.filter((r) => r.component === id);
    const name = item?.name || cRows[0]?.component_name || id;
    const meta = stateMeta(item?.state);
    const group = item?.group || FALLBACK_GROUP[id] || null;
    return {
      id, name, short: item?.short || name, group, kind: item?.kind || null, item, rows: cRows,
      side: group ? (GROUP_SIDE[group] || 'front') : 'front',
      state: item?.state || null, stateLabel: item?.state_label || 'No state reported', tone: item ? meta.tone : 'off', glyph: item ? meta.glyph : '–',
      verification: item?.verification?.status || cRows[0]?.verification || 'verification_required',
      beginner: BEGINNER[id] || sentence(item?.detail) || name, protocol: item?.protocol || cRows[0]?.protocol || null, bus: item?.bus || cRows[0]?.bus || null,
      address: item?.address || cRows[0]?.address || null, electrical: item?.electrical || cRows[0]?.electrical || null, wired: cRows.length > 0,
    };
  });
  const byId = Object.fromEntries(components.map((c) => [c.id, c]));

  // ---- bays: the registry's groups, in the order they first appear. The controller stands in the middle; sensors go behind it, everything else in front.
  const bays = [];
  components.forEach((c) => {
    const key = c.group || 'Other';
    let b = bays.find((x) => x.key === key);
    if (!b) { b = { key, label: GROUP_LABEL[key] || key, side: c.side, ids: [] }; bays.push(b); }
    b.ids.push(c.id);
    c.bay = key; c.slot = b.ids.length - 1;
  });
  const bayRank = Object.fromEntries(bays.map((b, i) => [b.key, i]));

  // ---- pads: every assigned GPIO plus the reserved ones that really are pins on a board (strapping, USB, UART); never flash / PSRAM / non-existent GPIOs
  const usersByGpio = {};
  rows.forEach((r) => { if (r.gpio != null) (usersByGpio[r.gpio] ||= []).push(r); });
  const padGpios = (pins?.gpios || []).filter((g) => g.state === 'assigned' || (g.state === 'reserved' && !INTERNAL_RESERVED.test(g.reason || '')) || g.state === 'free').map((g) => g.gpio).sort((a, b) => a - b);
  // A pad's row is the side of the controller its first user stands on, and along the row pads are grouped by the part they serve (in the bench's left-to-right order, a part's
  // own pins in its header order), so a part's wires reach a contiguous cluster and do not cross its neighbours'. This is a LOGICAL layout: it says nothing about where the
  // real board's header pins are. Pads nobody uses follow, in GPIO order, on the shorter row.
  const rowOf = (gpio) => { const u = (usersByGpio[gpio] || [])[0]; return u && byId[u.component] ? (byId[u.component].side === 'back' ? 0 : 1) : null; };
  const rank = (gpio) => { const u = (usersByGpio[gpio] || [])[0]; const c = u && byId[u.component]; return c ? [bayRank[c.bay], c.slot, c.rows.indexOf(u)] : [1e9, 0, gpio]; };
  const cmp = (a, b) => { const x = rank(a), y = rank(b); return x[0] - y[0] || x[1] - y[1] || x[2] - y[2]; };
  const lanes = [[], []];
  const spare = [];
  padGpios.forEach((g) => { const r = rowOf(g); if (r == null) spare.push(g); else lanes[r].push(g); });
  lanes.forEach((l) => l.sort(cmp));
  spare.forEach((g) => { (lanes[0].length <= lanes[1].length ? lanes[0] : lanes[1]).push(g); });
  const pads = [];
  lanes.forEach((l, row) => l.forEach((gpio, col) => {
    const g = gpioInfo[gpio]; const users = usersByGpio[gpio] || [];
    pads.push({ id: `gpio-${gpio}`, gpio, state: g.state, reason: g.reason || null, strapping: !!g.strapping, users, row, col, classes: uniq(users.map((u) => u.class)) });
  }));
  pads.sort((a, b) => a.gpio - b.gpio);

  // ---- wires: exactly one per row that has a GPIO. A row without one (UNCONFIGURED) draws nothing and says so.
  const wires = rows.filter((r) => r.gpio != null && byId[r.component]).map((r, i) => ({
    id: r.pin_name, gpio: r.gpio, component: r.component, signal: r.signal, pinName: r.pin_name, cls: r.class, direction: r.direction, protocol: r.protocol, bus: r.bus,
    address: r.address, verified: r.verification === 'physically_verified', verification: r.verification, lane: i,
    shared: (usersByGpio[r.gpio] || []).length > 1, group: byId[r.component].group,
  }));
  const unwired = rows.filter((r) => r.gpio == null).map((r) => ({ component: r.component, signal: r.signal, pinName: r.pin_name }));

  // ---- documented wiring (a second source, never mixed with the firmware's): parts the docs name that the registry does not report (the 24 V PSU) are kept apart
  // from `components` (they have no state, no pins and are not inventory parts)
  const wiring = normaliseWiring(pins?.wiring);
  const documented = wiring.status !== 'absent';
  const documentedParts = wiring.componentsExtra.filter((x) => x && x.id && !byId[x.id]).map((x) => ({
    id: x.id, name: x.name || x.id, short: x.short || x.name || x.id, group: x.group || 'Motor power', kind: x.kind || null, item: null, rows: [], side: 'motor', documented: true,
    state: null, stateLabel: 'Documented part: the firmware does not report it', tone: 'off', glyph: '–', verification: 'documented_not_verified',
    beginner: sentence(x.detail) || x.name || x.id, protocol: null, bus: null, address: null, electrical: null, wired: false, source: x.source || null,
  }));
  const model = {
    board: { module: pins?.board?.module || 'ESP32-S3', devBoard: pins?.board?.development_board || { status: 'NOT_VERIFIED', text: '' } },
    pads, components, byId, bays, wires, unwired, notFitted, classes: pins?.classes || {}, source: pins?.source?.path || null, findings: pins?.findings || [],
    wiring, documentedParts, documentedById: Object.fromEntries(documentedParts.map((p) => [p.id, p])),
    powerGround: {
      recorded: false, documented,
      text: documented
        ? 'The firmware records no power or ground connection. The power, ground, passive and motor-power wiring drawn here is documented intent (docs), not verified on the rig; only the signal wires come from the firmware pin table.'
        : 'Power, ground and motor-power wiring are not recorded by the firmware, so none is drawn. Only the signal wires from the firmware pin table are shown.',
    },
    illustrativeText: wiring.breadboard?.text ? `${ILLUSTRATIVE_TEXT} ${wiring.breadboard.text}` : ILLUSTRATIVE_TEXT,
    counts: { pads: pads.length, wires: wires.length, components: components.length, verifiedWires: wires.filter((w) => w.verified).length },
  };
  // ---- the breadboard workspace: boards, placements, jumpers, passives, cables, nets, strips (breadboard.js)
  Object.assign(model, planWorkspace(model));
  Object.assign(model, buildConnections(model));
  return model;
}

export const isController = (model, id) => { const c = model?.byId?.[id]; return !!c && (c.kind === 'controller' || c.group === 'Controller'); };
/** A registry component or a documented-only part (the PSU), by id. */
export const partById = (model, id) => model?.byId?.[id] || model?.documentedById?.[id] || null;

/**
 * Does this firmware wire draw in this mode? Inspect draws what the selection touches: a part's wires, a pin's wires, or the one wire (a controller
 * selection lights its pads and partner parts instead, because "every wire" is a wiring mode). Every other mode draws every wire the filter allows. A wire is drawn as its
 * signal jumper (model.jumpers, `jumper.wire`) on the breadboard workspace.
 */
export function wireShown(model, wire, mode, filter, sel) {
  if (isWiringMode(mode)) return wireVisible(model, wire, filter, sel);
  if (mode !== 'inspect') return false;
  const r = resolveSelection(model, sel);
  if (!r.any) return false;
  if (r.kind === 'component' && isController(model, sel.component)) return false;
  return r.wires.has(wire.id);
}

/** The mode a selection change leads to: choosing something in Realistic 3D or Overview opens Inspect, clearing in Inspect returns to Overview; Beginner and Engineering stay. */
export function modeAfterSelection(mode, hasSelection) {
  if ((mode === 'realistic' || mode === 'overview') && hasSelection) return 'inspect';
  if (mode === 'inspect' && !hasSelection) return 'overview';
  return mode;
}

/** Does this firmware wire show under the filter? (`sel` is the shared selection.) Never under `power` or `documented`: the firmware records no power connection. */
export function wireVisible(model, wire, filter, sel) {
  switch (filter) {
    case 'power': return false;
    case 'documented': return false;
    case 'sensors': return wire.group === 'Sensors';
    case 'buses': return BUS_CLASSES.has(wire.cls);
    case 'motor': return wire.group === 'Motor and drive';
    case 'peripherals': return wire.group === 'Peripherals';
    case 'selected': { const r = resolveSelection(model, sel); return r.wires.has(wire.id); }
    default: return true;
  }
}

// ------------------------------------------------------------------------------------------------------------------------------ jumpers, passives, cables
const groupsTouched = (model, item) => {
  const ids = item.type === 'cable' ? [item.from?.component, item.to?.component] : item.type === 'passive' ? (item.ends || []).map((e) => e?.component) : [item.component];
  const boardRole = item.board ? (model.boards || []).find((b) => b.id === item.board)?.role : null;
  return { groups: new Set(ids.filter(Boolean).map((id) => partById(model, id)?.group).filter(Boolean)), boardRole };
};

/**
 * Does a jumper, passive or cable show under the filter (every mode but Inspect)? Signal jumpers follow their firmware wire exactly. Documented items (power / ground jumpers,
 * passives, cables) show under `all`, `documented` and the group they serve; `power` shows the power / ground jumpers and the motor-power cables, never a passive and
 * never a signal jumper.
 */
export function itemVisible(model, item, filter, sel) {
  if (!item) return false;
  if (item.type === 'jumper' && item.kind === 'signal') { const w = model.wires.find((x) => x.id === item.wire); return w ? wireVisible(model, w, filter, sel) : false; }
  const t = item.type;
  switch (filter) {
    case 'all': return true;
    case 'power': return t === 'jumper' || t === 'cable';
    case 'documented': return t === 'jumper' || t === 'cable' || t === 'passive';
    case 'sensors': case 'peripherals': {
      const { groups, boardRole } = groupsTouched(model, item);
      return boardRole === filter || groups.has(filter === 'sensors' ? 'Sensors' : 'Peripherals');
    }
    case 'motor': { if (t === 'cable') return true; const { groups } = groupsTouched(model, item); return [...groups].some((g) => MOTOR_SIDE_GROUPS.has(g)); }
    case 'buses': return t === 'passive' && (item.endNets || []).some((n) => BUS_CLASSES.has(model.nets?.[n]?.cls));
    case 'selected': { const r = resolveSelection(model, sel); return (t === 'jumper' ? r.jumpers : t === 'passive' ? r.passives : r.cables).has(item.id); }
    default: return true;
  }
}

/**
 * Does a jumper / passive / cable (item.type 'jumper' | 'passive' | 'cable') draw in this mode? Like wires (passives are documented intent, not
 * parts the firmware knows), Inspect draws what the selection's complete path touches, every other mode draws what the filter allows.
 */
export function itemShown(model, item, mode, filter, sel) {
  if (!item) return false;
  if (item.type === 'jumper' && item.kind === 'signal') { const w = model.wires.find((x) => x.id === item.wire); return w ? wireShown(model, w, mode, filter, sel) : false; }
  if (isWiringMode(mode)) return itemVisible(model, item, filter, sel);
  if (mode !== 'inspect') return false;
  const r = resolveSelection(model, sel);
  if (!r.any) return false;
  if (r.kind === 'component' && isController(model, sel.component)) return false;
  return (item.type === 'jumper' ? r.jumpers : item.type === 'passive' ? r.passives : r.cables).has(item.id);
}

// ------------------------------------------------------------------------------------------------------------------------------ selection
const newSets = (any = false) => ({ any, kind: null, components: new Set(), wires: new Set(), pads: new Set(), holes: new Set(), jumpers: new Set(), passives: new Set(), cables: new Set(), nets: new Set() });
const passiveById = (model, id) => (model.passives || []).find((p) => p.id === id) || null;
const cableById = (model, id) => (model.cables || []).find((c) => c.id === id) || null;
const boardById = (model, id) => (model.boards || []).find((b) => b.id === id) || null;

/** Light a net's complete path. `parts`: also add the parts on it (a net or hole selection), not for a wire/part selection whose parts are already decided. */
function addNet(out, model, netId, parts) {
  const r = resolveNet(model, netId);
  if (!r) return;
  out.nets.add(netId);
  r.holes.forEach((h) => out.holes.add(h)); r.jumpers.forEach((j) => out.jumpers.add(j)); r.wires.forEach((w) => out.wires.add(w)); r.pads.forEach((p) => out.pads.add(p));
  r.cables.forEach((c) => out.cables.add(c));
  r.passives.forEach((id) => { out.passives.add(id); (passiveById(model, id)?.holes || []).forEach((h) => out.holes.add(h)); });
  if (parts) r.components.forEach((c) => out.components.add(c));
}

/** A part's own path: its signal nets, the strips of every header pin, its rail jumpers and the feed of those rails, its passives and cables. */
function addPart(out, model, id) {
  model.wires.filter((w) => w.component === id).forEach((w) => addNet(out, model, `sig:${w.id}`, false));
  const pl = model.placements?.[id]; const b = pl && boardById(model, pl.board);
  if (pl && b) pl.pins.forEach((p) => { holeStrip(b, p.holeId).forEach((h) => out.holes.add(h)); if (p.net) out.nets.add(p.net); });
  (model.jumpers || []).forEach((j) => {
    if (j.kind === 'signal' || j.component !== id || !j.from?.hole) return;
    out.jumpers.add(j.id); out.holes.add(j.from.hole); out.holes.add(j.to.hole);
    const feed = (model.jumpers || []).find((f) => f.board === j.board && f.net === j.net && f.from?.component && f.to?.hole && stripIdOf(f.to.hole) === stripIdOf(j.from.hole));
    if (feed) { out.jumpers.add(feed.id); out.holes.add(feed.to.hole); }
  });
  (model.passives || []).forEach((p) => { if ((p.ends || []).some((e) => e?.component === id)) { out.passives.add(p.id); (p.holes || []).forEach((h) => out.holes.add(h)); (p.endNets || []).forEach((n) => n && out.nets.add(n)); } });
  (model.cables || []).forEach((c) => { if (c.from?.component === id || c.to?.component === id) { out.cables.add(c.id); if (c.net) out.nets.add(c.net); } });
}

/**
 * What a selection highlights, shared with the Wiring diagram and the table so the three views agree. The shapes PinMapping keeps (other views ignore unknown keys):
 *   { gpio[, component] }            a pin: that pad, every wire on it, the components wired to it, and each wire's jumper and breadboard strip
 *   { component }                    a component: all of its wires and the pads they reach, its strips, rail jumpers, passives and cables
 *   { component, signal, gpio }      one wire: the wire, its pad, its component, its jumper, strip holes and the module pin (the complete path)
 *   { hole }                         a breadboard hole: its strip, and the complete path of the net on it (an empty strip is "no connection")
 *   { net } | { passive } | { cable } a net's complete path; a passive with its holes and end parts; a motor-power cable with its end parts
 * Always returns every set (components, wires, pads, holes, jumpers, passives, cables, nets), possibly empty.
 */
export function resolveSelection(model, sel) {
  const empty = newSets(false);
  if (!sel || !model) return empty;
  const out = newSets(true);
  if (sel.signal) {
    const w = model.wires.find((x) => x.pinName === sel.signal);
    if (!w) return empty;
    out.kind = 'wire'; out.wires.add(w.id); out.pads.add(w.gpio); out.components.add(w.component);
    addNet(out, model, `sig:${w.id}`, false);
  } else if (sel.gpio != null) {
    out.kind = 'pin'; out.pads.add(sel.gpio);
    model.wires.filter((w) => w.gpio === sel.gpio).forEach((w) => { out.wires.add(w.id); out.components.add(w.component); addNet(out, model, `sig:${w.id}`, false); });
  } else if (sel.hole) {
    const p = parseHole(sel.hole); const b = p && boardById(model, p.board);
    if (!b || !isHoleOn(b, sel.hole)) return empty;
    out.kind = 'hole';
    holeStrip(b, sel.hole).forEach((h) => { out.holes.add(h); (model.holeUse?.[h] || []).forEach((o) => { if (o.type === 'pin') out.components.add(o.component); }); });
    const net = netOfHole(model, sel.hole);
    if (net) addNet(out, model, net, true);
  } else if (sel.net) {
    if (!model.nets?.[sel.net]) return empty;
    out.kind = 'net'; addNet(out, model, sel.net, true);
  } else if (sel.passive) {
    const p = passiveById(model, sel.passive);
    if (!p) return empty;
    out.kind = 'passive'; out.passives.add(p.id);
    (p.holes || []).forEach((h) => out.holes.add(h));
    (p.ends || []).forEach((e) => { if (e?.component && partById(model, e.component)) out.components.add(e.component); });
    (p.endNets || []).forEach((n) => n && out.nets.add(n));
  } else if (sel.cable) {
    const c = cableById(model, sel.cable);
    if (!c) return empty;
    out.kind = 'cable'; out.cables.add(c.id);
    [c.from?.component, c.to?.component].forEach((id) => { if (id && partById(model, id)) out.components.add(id); });
    if (c.net) out.nets.add(c.net);
  } else if (sel.component && partById(model, sel.component)) {
    out.kind = 'component'; out.components.add(sel.component);
    if (isController(model, sel.component)) {
      // The controller owns no signal rows of its own: everything wired to it is related to it, and it feeds the documented rails.
      model.wires.forEach((w) => { out.wires.add(w.id); out.pads.add(w.gpio); out.components.add(w.component); addNet(out, model, `sig:${w.id}`, false); });
      (model.jumpers || []).forEach((j) => { if (j.from?.component === sel.component) { out.jumpers.add(j.id); if (j.to?.hole) out.holes.add(j.to.hole); out.nets.add(j.net); } });
      (model.cables || []).forEach((c) => { if (c.from?.component === sel.component || c.to?.component === sel.component) { out.cables.add(c.id); if (c.net) out.nets.add(c.net); } });
    } else {
      model.wires.filter((w) => w.component === sel.component).forEach((w) => { out.wires.add(w.id); out.pads.add(w.gpio); });
      addPart(out, model, sel.component);
    }
  } else return empty;
  const sizes = [out.components, out.wires, out.pads, out.holes, out.jumpers, out.passives, out.cables, out.nets].reduce((a, s) => a + s.size, 0);
  return sizes ? out : empty;
}

// ------------------------------------------------------------------------------------------------------------------------------ search
const compact = (s) => String(s || '').toLowerCase().replace(/Ω|ω|ohms?/g, '').replace(/\s+/g, '');

/** Search a component, a GPIO number, a signal or protocol, a documented net ("3.3 V", "GND", "24 V"), a passive ("4.7k", "pull-up"), a cable or a hole ("12e"). */
export function searchModel(model, query, limit = 8) {
  const q = String(query || '').trim().toLowerCase();
  if (!q) return [];
  const out = [];
  const num = /^(?:gpio|io)?\s*(\d{1,2})$/.exec(q);
  if (num) { const g = Number(num[1]); const p = model.pads.find((x) => x.gpio === g); if (p) out.push({ key: `pad-${g}`, kind: 'pin', label: `GPIO ${g}`, detail: p.users.length ? p.users.map((u) => `${model.byId[u.component]?.short || u.component} ${u.signal}`).join(', ') : p.state === 'reserved' ? `reserved: ${p.reason}` : 'unassigned', sel: { gpio: g, component: p.users[0]?.component } }); }
  const hole = /^(?:hole\s*)?(\d{1,2})\s*([a-j])$/.exec(q);
  if (hole) {
    (model.boards || []).forEach((b) => {
      const id = `${b.id}:${Number(hole[1])}${hole[2]}`;
      if (!isHoleOn(b, id)) return;
      const n = netOfHole(model, id);
      out.push({ key: `h-${id}`, kind: 'hole', label: `Hole ${Number(hole[1])}${hole[2]}`, detail: `${b.label} · ${n ? model.nets[n].label : 'no connection'} · illustrative`, sel: { hole: id } });
    });
  }
  model.components.forEach((c) => {
    if (`${c.name} ${c.short} ${c.id}`.toLowerCase().includes(q)) out.push({ key: `c-${c.id}`, kind: 'component', label: c.short, detail: c.name, sel: { component: c.id } });
  });
  (model.documentedParts || []).forEach((c) => {
    if (`${c.name} ${c.short} ${c.id}`.toLowerCase().includes(q)) out.push({ key: `c-${c.id}`, kind: 'component', label: c.short, detail: `${c.name} (documented)`, sel: { component: c.id } });
  });
  model.wires.forEach((w) => {
    if (`${w.signal} ${w.pinName} ${w.protocol || ''} ${CLASS_WORDS[w.cls] || ''}`.toLowerCase().includes(q)) out.push({ key: `w-${w.id}`, kind: 'signal', label: `${w.signal}`, detail: `${model.byId[w.component]?.short || w.component} · GPIO ${w.gpio}`, sel: { gpio: w.gpio, component: w.component, signal: w.pinName } });
  });
  const cq = compact(q);
  Object.values(model.nets || {}).filter((n) => n.documented).forEach((n) => {
    if (`${n.id} ${n.label} ${n.voltage || ''} ${n.kind}`.toLowerCase().includes(q) || compact(`${n.id} ${n.label} ${n.voltage || ''}`).includes(cq)) out.push({ key: `n-${n.id}`, kind: 'net', label: n.label, detail: 'documented net · not verified on the rig', sel: { net: n.id } });
  });
  (model.passives || []).forEach((p) => {
    if (compact(`${p.label} ${p.value} ${p.kind} ${p.id}`).includes(cq)) out.push({ key: `p-${p.id}`, kind: 'passive', label: p.label || p.id, detail: `${p.value || p.kind} · documented`, sel: { passive: p.id } });
  });
  (model.cables || []).forEach((c) => {
    const name = (e) => `${partById(model, e?.component)?.short || e?.component || '?'} ${e?.terminal || ''}`.trim();
    const label = `${name(c.from)} → ${name(c.to)}`;
    if (`${label} ${c.id} cable`.toLowerCase().includes(q)) out.push({ key: `cable-${c.id}`, kind: 'cable', label, detail: 'motor-power cable · documented', sel: { cable: c.id } });
  });
  return out.slice(0, limit);
}

// ------------------------------------------------------------------------------------------------------------------------------ the panel
/** Everything the side panel states about a selection, as plain data (the panel formats it). */
export function describeSelection(model, sel) {
  const r = resolveSelection(model, sel);
  if (!r.any) return null;
  const jumperOf = (wireId) => (model.jumpers || []).find((j) => j.kind === 'signal' && j.wire === wireId) || null;
  if (r.kind === 'component') {
    const c = partById(model, sel.component);
    return {
      kind: 'component', component: c, wires: model.wires.filter((w) => r.wires.has(w.id)), placement: model.placements?.[c.id] || null,
      nets: [...r.nets].map((id) => model.nets?.[id]).filter(Boolean), passives: (model.passives || []).filter((p) => r.passives.has(p.id)), cables: (model.cables || []).filter((x) => r.cables.has(x.id)),
      unknowns: (model.wiring?.unknowns || []).filter((u) => u.component === c.id),
    };
  }
  if (r.kind === 'wire') {
    const w = model.wires.find((x) => x.id === sel.signal);
    const jumper = jumperOf(w.id); const pl = model.placements?.[w.component]; const pin = pl?.pins.find((p) => p.terminal === w.pinName) || null;
    return {
      kind: 'wire', wire: w, component: model.byId[w.component], pad: model.pads.find((p) => p.gpio === w.gpio), jumper, net: model.nets?.[`sig:${w.id}`] || null,
      modulePin: pin ? { component: w.component, terminal: pin.terminal, hole: pin.holeId, board: pl.board } : null, holes: [...r.holes], passives: (model.passives || []).filter((p) => r.passives.has(p.id)), illustrative: !!pin,
    };
  }
  if (r.kind === 'hole') {
    const p = parseHole(sel.hole); const b = boardById(model, p.board); const strip = holeStrip(b, sel.hole);
    const netId = netOfHole(model, sel.hole);
    const occupants = strip.flatMap((h) => (model.holeUse?.[h] || []).map((o) => ({ hole: h, ...o })));
    const pinOcc = occupants.find((o) => o.type === 'pin') || null;
    const pin = pinOcc ? model.placements?.[pinOcc.component]?.pins.find((x) => x.terminal === pinOcc.terminal) || null : null;
    return {
      kind: 'hole', hole: sel.hole, board: b, strip, stripId: stripIdOf(sel.hole), net: netId ? model.nets[netId] : null, occupants,
      pin: pinOcc ? { component: pinOcc.component, terminal: pinOcc.terminal, kind: pinOcc.kind, unknown: pin?.unknown || null } : null,
      path: netId ? resolveNet(model, netId) : null, illustrative: true, text: model.illustrativeText,
    };
  }
  if (r.kind === 'net') return { kind: 'net', net: model.nets[sel.net], path: resolveNet(model, sel.net) };
  if (r.kind === 'passive') { const p = passiveById(model, sel.passive); return { kind: 'passive', passive: p, source: p.source || null, ends: (p.ends || []).map((e, i) => ({ ...e, net: p.endNets?.[i] || null, part: e?.component ? partById(model, e.component) : null })) }; }
  if (r.kind === 'cable') { const c = cableById(model, sel.cable); return { kind: 'cable', cable: c, source: c.source || null, from: partById(model, c.from?.component), to: partById(model, c.to?.component), note: model.wiring?.motorPower?.note || null }; }
  const pad = model.pads.find((p) => p.gpio === sel.gpio);
  return { kind: 'pin', pad, wires: model.wires.filter((w) => r.wires.has(w.id)), components: [...r.components].map((id) => model.byId[id]), jumpers: (model.jumpers || []).filter((j) => r.jumpers.has(j.id)) };
}

// ------------------------------------------------------------------------------------------------------------------------------ connections
// ONE authoritative list of every connection the studio explains (guide, table, search): the firmware signal wires (source 'firmware') and the documented power, ground,
// motor-power, passive records (source 'documented'). Nothing is added that neither source states; what the docs say they do NOT document is `undocumented`.
const CLASS_WORDS = { i2c: 'i2c i²c', spi: 'spi', i2s: 'i2s i²s', onewire: '1-wire onewire', pwm: 'pwm', pulse: 'pulse', gpio_out: 'indicator output' };
const SIGNAL_PURPOSE = {
  pwm: (c) => `Carries a PWM or enable control signal from the controller to ${c}.`,
  pulse: (c) => `Brings a pulse signal from ${c} into the controller.`,
  sda: (c) => `The I²C data line between the controller and ${c}.`,
  scl: (c) => `The I²C clock line between the controller and ${c}.`,
  spi: (c, r) => `The SPI ${r.pin_name || r.signal} line between the controller and ${c}.`,
  i2s: (c, r) => `The I²S ${r.pin_name || r.signal} line carrying digital audio from ${c} to the controller.`,
  onewire: (c) => `The 1-Wire data line between ${c} and the controller.`,
  digital: (c) => `A digital line between the controller and ${c}.`,
};
const NET_PURPOSE = {
  power: (c, t, n) => `Supplies ${c} (${t}) from the ${n.label} rail.`,
  ground: (c, t) => `Connects ${c} (${t}) to the common ground.`,
  motor_power: (c, t) => `Carries the 24 V motor supply to ${c} (${t}).`,
};
const normVerification = (v) => (v === 'physically_verified' ? 'physically_verified' : 'verification_required');

function buildConnections(model) {
  const ctl = model.components.find((c) => c.kind === 'controller' || c.group === 'Controller')?.id || 'esp32';
  const label = (id, pin) => `${partById(model, id)?.short || id}${pin ? ` ${pin}` : ''}`;
  const end = (id, pin, text) => ({ component: id || null, pin: pin || null, label: text || (id ? label(id, pin) : 'not documented') });
  const connections = [];
  // firmware signals
  model.wires.forEach((w) => {
    const c = model.byId[w.component]; const cat = signalCategory({ class: w.cls, signal: w.signal, pin_name: w.pinName });
    const row = (c.rows || []).find((r) => r.pin_name === w.pinName) || {};
    connections.push({
      id: `sig:${w.id}`, kind: 'signal', category: cat.key, cls: w.cls, component: w.component, components: [ctl, w.component],
      from: end(ctl, `GPIO ${w.gpio}`, `GPIO ${w.gpio}`), to: end(w.component, w.pinName, `${c.short} ${w.pinName}`),
      gpio: w.gpio, signal: w.pinName, signalName: w.signal, net: `sig:${w.id}`, protocol: w.protocol || null, direction: w.direction || null, bus: w.bus || null, address: w.address || null,
      purpose: (SIGNAL_PURPOSE[cat.key] || SIGNAL_PURPOSE.digital)(c.short, row), voltage: null, electrical: c.electrical || null,
      source: 'firmware', verification: normVerification(w.verification), strapping: !!model.pads.find((p) => p.gpio === w.gpio)?.strapping, sel: { gpio: w.gpio, component: w.component, signal: w.pinName },
    });
  });
  // documented power / ground: one record per member of a power or ground net. Motor-power nets are drawn as their cables (below), so they are not repeated here.
  (model.wiring?.nets || []).forEach((n) => {
    if (n.kind === 'motor_power') return;
    const cat = signalCategory({ kind: n.kind }); const o = n.origin || {};
    (n.members || []).forEach((m) => {
      const c = partById(model, m.component);
      connections.push({
        id: `net:${n.id}:${m.component}:${m.terminal}`, kind: cat.key === 'ground' ? 'ground' : 'power', category: cat.key, cls: null, component: m.component, components: [o.component, m.component].filter(Boolean),
        from: end(o.component, o.terminal), to: end(m.component, m.terminal), gpio: null, signal: n.label || n.id, net: n.id, protocol: null, direction: null, bus: null, address: null,
        purpose: (NET_PURPOSE[cat.key] || NET_PURPOSE.power)(c?.short || m.component, m.terminal, n) + (m.note ? ` Note: ${m.note}` : ''), voltage: n.voltage || null, electrical: c?.electrical || null,
        source: 'documented', verification: 'documented_not_verified', sel: { net: n.id },
      });
    });
  });
  // documented motor-power cables
  (model.cables || []).forEach((cb) => {
    const net = cb.net ? model.nets?.[cb.net] : null; const cat = net ? signalCategory({ kind: net.kind === 'ground' ? 'ground' : 'motor_power' }) : signalCategory({ kind: 'motor_power' });
    const isReg = (id) => !!id && !!model.byId[id] && !isController(model, id);
    const owner = [cb.to?.component, cb.from?.component].find(isReg) || [cb.to?.component, cb.from?.component].find((id) => id && !isController(model, id)) || cb.to?.component;
    connections.push({
      id: `cable:${cb.id}`, kind: 'motor_power', category: cat.key, cls: null, component: owner, components: [cb.from?.component, cb.to?.component].filter(Boolean),
      from: end(cb.from?.component, cb.from?.terminal), to: end(cb.to?.component, cb.to?.terminal), gpio: null, signal: net?.label || 'Motor power cable', net: cb.net || null, protocol: null, direction: null, bus: null, address: null,
      purpose: `A documented motor-circuit cable from ${label(cb.from?.component, cb.from?.terminal)} to ${label(cb.to?.component, cb.to?.terminal)}.`,
      voltage: net?.voltage || null, electrical: partById(model, owner)?.electrical || null, source: 'documented', verification: 'documented_not_verified', sel: { cable: cb.id },
    });
  });
  // documented passives
  (model.passives || []).forEach((p) => {
    const e = p.ends || [];
    const side = (x) => (x?.net ? end(null, null, model.nets?.[x.net]?.label || x.net) : x?.component ? end(x.component, x.terminal) : end(null, null, 'other end not documented'));
    const first = e.find((x) => x?.component);
    const row = first ? model.wires.find((w) => w.component === first.component && (w.pinName === first.pin_name || w.pinName === first.terminal)) : null;
    const netIds = (p.endNets || []).filter(Boolean);
    connections.push({
      id: `passive:${p.id}`, kind: 'passive', category: 'digital', cls: null, component: first?.component || null, components: [...new Set(e.map((x) => x?.component).filter(Boolean))],
      from: side(e[0]), to: side(e[1]), gpio: row ? row.gpio : null, signal: p.label || p.id, net: netIds[0] || null, protocol: null, direction: null, bus: null, address: null,
      purpose: `Documented ${p.kind || 'passive part'}${p.value ? ` (${p.value})` : ''}: ${p.label || p.id}.`, value: p.value || null, voltage: null, electrical: partById(model, first?.component)?.electrical || null,
      source: 'documented', verification: 'documented_not_verified', sel: { passive: p.id },
    });
  });
  const undocumented = (model.wiring?.unknowns || []).map((u, i) => ({ id: `unknown:${u.component || 'rig'}:${u.terminal || i}`, component: u.component || null, terminal: u.terminal || null, text: u.text || '', source: u.source || null }));
  return { connections, undocumented, controllerId: ctl };
}

/** Connections that involve a component (it is the module, a net member, a cable or passive end). */
export const connectionsOf = (model, componentId) => (model?.connections || []).filter((c) => c.components.includes(componentId));

const aliasOf = (c) => `${CLASS_WORDS[c.cls] || ''} ${c.protocol || ''} ${c.category}`.toLowerCase();
/** Search the connection list by GPIO number ("7", "gpio 7", "io7"), signal, component, pin or protocol ("i2c", "spi", "pwm", "1-wire", "i2s"). Case-insensitive. */
export function searchConnections(model, query) {
  const q = String(query || '').trim().toLowerCase();
  if (!q) return [];
  const list = model?.connections || [];
  const num = /^(?:gpio|io)?\s*(\d{1,2})$/.exec(q);
  if (num) return list.filter((c) => c.gpio === Number(num[1]));
  return list.filter((c) => {
    const comp = c.component ? partById(model, c.component) : null;
    const hay = `${c.signal} ${c.signalName || ''} ${c.from.label} ${c.to.label} ${c.from.pin || ''} ${c.to.pin || ''} ${comp ? `${comp.name} ${comp.short} ${comp.id}` : ''} ${c.component || ''} ${c.bus || ''} ${aliasOf(c)}`.toLowerCase();
    return hay.includes(q);
  });
}
