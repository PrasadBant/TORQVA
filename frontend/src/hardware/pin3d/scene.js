// Scene model of the 3D hardware twin. PURE: no Three.js, no DOM. It turns what the backend already reports into the things the 3D view draws and the side panel
// explains, and it is the single place where the two other pin views and the 3D view agree on what a selection means.
//
//   pins       GET /hardware/pins          every signal, its GPIO, direction, class, bus, verification (parsed from firmware pinmap.h by hardware_registry.py)
//   inventory  useInventory(stream).data   per-component state, evidence, measurements (hardware_registry.py descriptor + states)
//
// No GPIO number, signal name or component name is written in the frontend. What IS written here is presentation: which side of the controller a registry group sits on,
// the spacing of the bench, and a one-line plain-language description per component id. A component the registry adds later lands in the bay of its registry group and
// gets its registry text.
//
// What the data does not say, the model does not draw: the development board is NOT_VERIFIED (so pads are in logical GPIO order, never a header drawing), and power,
// ground and motor-power wiring are not recorded by the firmware (so none is drawn and the panel says so).
import { stateMeta } from '../hwUtil.js';

export const PAD_PITCH = 2.54;
const INTERNAL_RESERVED = /flash|psram|not present|outside/i;   // module-internal or non-existent GPIOs: not pads a person could wire to

/** Which wires a filter shows. `power` is deliberately empty: the firmware records no power or ground connection. */
export const FILTERS = [
  { key: 'all', label: 'All connections' },
  { key: 'power', label: 'Power and ground' },
  { key: 'sensors', label: 'Measurement sensors' },
  { key: 'buses', label: 'Communication buses' },
  { key: 'motor', label: 'Motor and driver' },
  { key: 'peripherals', label: 'Peripherals' },
  { key: 'selected', label: 'Selected only' },
];
const BUS_CLASSES = new Set(['i2c', 'spi', 'i2s', 'onewire']);

/** One plain sentence per component id for a first-time user. A registry component without an entry falls back to the registry's own description. */
export const BEGINNER = {
  esp32: 'The controller. It reads the sensors, drives the motor driver and talks to this computer over USB or Wi-Fi.',
  motor: 'The RS-775 DC motor. The rig turns it; its power wiring is not recorded by the firmware, so no wire is drawn for it.',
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

/** The three viewing modes. Overview draws no wiring; Inspect draws only what the selection touches; Full wiring draws every configured connection (the filter applies). */
export const MODES = [
  { key: 'overview', label: 'Overview', hint: 'All hardware, no wiring' },
  { key: 'inspect', label: 'Inspect', hint: 'Select a part or pin to see only its connections' },
  { key: 'full', label: 'Full wiring', hint: 'Every configured connection' },
];

/** Which side of the controller a registry group is benched on (presentation only). A group this table does not know goes in front, with the peripherals. */
const GROUP_SIDE = { Controller: 'centre', Sensors: 'back' };
/** Used only when the inventory does not describe a component (it has not loaded, or the registry omitted it): where its id has always been benched. */
const FALLBACK_GROUP = { esp32: 'Controller', motor: 'Motor and drive', bts7960: 'Motor and drive', a3144: 'Sensors', ina219: 'Sensors', ds18b20: 'Sensors', adxl345: 'Sensors', inmp441: 'Sensors', rc522: 'Peripherals', sh1106: 'Peripherals', leds: 'Peripherals', buzzer: 'Peripherals' };
const GROUP_LABEL = { Sensors: 'Measurement sensors', 'Motor and drive': 'Motor and driver' };

/** Bench dimensions in millimetres: the controller is drawn larger than the modules for readability (the panel says the models are not to scale). */
export const BENCH = { espScale: 2.0, itemGap: 12, plateMargin: 6, plateGap: 10, corridorMin: 22, trackPitch: 2.1, maxBayWidth: 240 };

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

  return {
    board: { module: pins?.board?.module || 'ESP32-S3', devBoard: pins?.board?.development_board || { status: 'NOT_VERIFIED', text: '' } },
    pads, components, byId, bays, wires, unwired, notFitted, classes: pins?.classes || {}, source: pins?.source?.path || null, findings: pins?.findings || [],
    powerGround: { recorded: false, text: 'Power, ground and motor-power wiring are not recorded by the firmware, so none is drawn. Only the signal wires from the firmware pin table are shown.' },
    counts: { pads: pads.length, wires: wires.length, components: components.length, verifiedWires: wires.filter((w) => w.verified).length },
  };
}

export const isController = (model, id) => { const c = model?.byId?.[id]; return !!c && (c.kind === 'controller' || c.group === 'Controller'); };

/**
 * Where everything stands on the bench, in millimetres (x right, z towards the viewer). `sizes` is the footprint { w, d } of each built part by id, with the controller
 * already at its drawn size. Pure geometry: the controller in the middle, the sensor bay behind it, the other bays in front, each bay a tidy row (wrapping if it grows too wide),
 * and a wiring corridor between the controller and each row that is wide enough for that side's wires.
 */
export function layoutBench(model, sizes) {
  const sz = (id) => sizes[id] || { w: 24, d: 18 };
  const ctl = model.components.find((c) => c.side === 'centre');
  const esp = ctl ? sz(ctl.id) : { w: 70 * BENCH.espScale, d: 28 * BENCH.espScale };
  const pos = {}; const plates = [];
  if (ctl) { pos[ctl.id] = [0, 0]; plates.push({ key: ctl.bay, label: ctl.short, cx: 0, cz: 0, w: esp.w + 2 * BENCH.plateMargin, d: esp.d + 2 * BENCH.plateMargin, side: 'centre', ids: [ctl.id] }); }
  const out = { pos, plates, corridor: {}, rowZ: {} };
  ['back', 'front'].forEach((side) => {
    const bays = model.bays.filter((b) => b.side === side);
    if (!bays.length) return;
    // each bay: items flow left to right and wrap into lines before the bay gets too wide
    const laid = bays.map((b) => {
      const lines = [[]];
      let w = 0;
      b.ids.forEach((id) => { const s = sz(id); const line = lines[lines.length - 1]; if (line.length && w + BENCH.itemGap + s.w > BENCH.maxBayWidth) { lines.push([]); w = 0; } lines[lines.length - 1].push(id); w += (lines[lines.length - 1].length > 1 ? BENCH.itemGap : 0) + s.w; });
      const dims = lines.map((l) => ({ ids: l, w: l.reduce((a, id) => a + sz(id).w, 0) + (l.length - 1) * BENCH.itemGap, d: Math.max(...l.map((id) => sz(id).d)) }));
      return { b, dims, w: Math.max(...dims.map((l) => l.w)), d: dims.reduce((a, l) => a + l.d, 0) + (dims.length - 1) * BENCH.itemGap };
    });
    const rowD = Math.max(...laid.map((l) => l.d)) + 2 * BENCH.plateMargin;
    const rowW = laid.reduce((a, l) => a + l.w + 2 * BENCH.plateMargin, 0) + (laid.length - 1) * BENCH.plateGap;
    const tracks = model.pads.filter((p) => p.users.length && (side === 'back' ? p.row === 0 : p.row === 1)).length;
    const corridor = Math.max(BENCH.corridorMin, 10 + tracks * BENCH.trackPitch);
    const sgn = side === 'back' ? -1 : 1;
    const zc = sgn * (esp.d / 2 + corridor + rowD / 2);
    let x = -rowW / 2;
    laid.forEach((l) => {
      const pw = l.w + 2 * BENCH.plateMargin;
      const cx = x + pw / 2;
      let z0 = zc - l.d / 2;                                           // lines run front to back inside the bay
      l.dims.forEach((line) => { let lx = cx - line.w / 2; line.ids.forEach((id) => { pos[id] = [lx + sz(id).w / 2, z0 + line.d / 2]; lx += sz(id).w + BENCH.itemGap; }); z0 += line.d + BENCH.itemGap; });
      plates.push({ key: l.b.key, label: l.b.label, cx, cz: zc, w: pw, d: rowD, side, ids: l.b.ids });
      x += pw + BENCH.plateGap;
    });
    out.corridor[side] = { near: sgn * (esp.d / 2), far: sgn * (esp.d / 2 + corridor), tracks };
    out.rowZ[side] = { z: zc, d: rowD };
  });
  const xs = plates.flatMap((p) => [p.cx - p.w / 2, p.cx + p.w / 2]); const zs = plates.flatMap((p) => [p.cz - p.d / 2, p.cz + p.d / 2]);
  out.bounds = { minX: Math.min(...xs), maxX: Math.max(...xs), minZ: Math.min(...zs), maxZ: Math.max(...zs) };
  return out;
}

/**
 * Does this wire draw in this mode? Overview draws none. Inspect draws what the selection touches: a part's wires, a pin's wires, or the one wire (a controller selection
 * lights its pads and partner parts instead, because "every wire" is Full wiring). Full wiring draws every wire the filter allows.
 */
export function wireShown(model, wire, mode, filter, sel) {
  if (mode === 'full') return wireVisible(model, wire, filter, sel);
  if (mode !== 'inspect') return false;
  const r = resolveSelection(model, sel);
  if (!r.any) return false;
  if (r.kind === 'component' && isController(model, sel.component)) return false;
  return r.wires.has(wire.id);
}

/** The mode a selection change leads to: choosing something in Overview opens Inspect, clearing in Inspect returns to Overview, Full wiring stays. */
export function modeAfterSelection(mode, hasSelection) {
  if (mode === 'overview' && hasSelection) return 'inspect';
  if (mode === 'inspect' && !hasSelection) return 'overview';
  return mode;
}

/** Does this wire show under the filter? (`sel` is the shared selection.) */
export function wireVisible(model, wire, filter, sel) {
  switch (filter) {
    case 'power': return false;
    case 'sensors': return wire.group === 'Sensors';
    case 'buses': return BUS_CLASSES.has(wire.cls);
    case 'motor': return wire.group === 'Motor and drive';
    case 'peripherals': return wire.group === 'Peripherals';
    case 'selected': { const r = resolveSelection(model, sel); return r.wires.has(wire.id); }
    default: return true;
  }
}

/**
 * What a selection highlights, shared with the Wiring diagram and the table so the three views agree. The shape is the one PinMapping already keeps:
 *   { gpio[, component] }            a pin: that pad, every wire on it, and the components wired to it (the wiring diagram and the GPIO grid also name the first component)
 *   { component }                    a component: all of its wires and the pads they reach
 *   { component, signal, gpio }      one wire: the wire, its pad and its component
 */
export function resolveSelection(model, sel) {
  const empty = { any: false, kind: null, components: new Set(), wires: new Set(), pads: new Set() };
  if (!sel) return empty;
  const out = { any: true, kind: null, components: new Set(), wires: new Set(), pads: new Set() };
  if (sel.signal) {
    const w = model.wires.find((x) => x.pinName === sel.signal);
    if (!w) return { ...empty, any: false };
    out.kind = 'wire'; out.wires.add(w.id); out.pads.add(w.gpio); out.components.add(w.component);
  } else if (sel.gpio != null) {
    out.kind = 'pin'; out.pads.add(sel.gpio);
    model.wires.filter((w) => w.gpio === sel.gpio).forEach((w) => { out.wires.add(w.id); out.components.add(w.component); });
  } else if (sel.component && model.byId[sel.component]) {
    out.kind = 'component'; out.components.add(sel.component);
    // The controller owns no signal rows of its own: everything wired to it is related to it.
    const isController = model.byId[sel.component].kind === 'controller' || model.byId[sel.component].group === 'Controller';
    model.wires.filter((w) => isController || w.component === sel.component).forEach((w) => { out.wires.add(w.id); out.pads.add(w.gpio); if (isController) out.components.add(w.component); });
  } else return { ...empty, any: false };
  if (!out.components.size && !out.wires.size && !out.pads.size) return { ...empty, any: false };
  return out;
}

/** Search a component, a GPIO number or a signal name. Results carry the selection to apply (the 3D view focuses it, the other views highlight it). */
export function searchModel(model, query, limit = 8) {
  const q = String(query || '').trim().toLowerCase();
  if (!q) return [];
  const out = [];
  const num = /^(?:gpio|io)?\s*(\d{1,2})$/.exec(q);
  if (num) { const g = Number(num[1]); const p = model.pads.find((x) => x.gpio === g); if (p) out.push({ key: `pad-${g}`, kind: 'pin', label: `GPIO ${g}`, detail: p.users.length ? p.users.map((u) => `${model.byId[u.component]?.short || u.component} ${u.signal}`).join(', ') : p.state === 'reserved' ? `reserved: ${p.reason}` : 'unassigned', sel: { gpio: g, component: p.users[0]?.component } }); }
  model.components.forEach((c) => {
    if (`${c.name} ${c.short} ${c.id}`.toLowerCase().includes(q)) out.push({ key: `c-${c.id}`, kind: 'component', label: c.short, detail: c.name, sel: { component: c.id } });
  });
  model.wires.forEach((w) => {
    if (`${w.signal} ${w.pinName}`.toLowerCase().includes(q)) out.push({ key: `w-${w.id}`, kind: 'signal', label: `${w.signal}`, detail: `${model.byId[w.component]?.short || w.component} · GPIO ${w.gpio}`, sel: { gpio: w.gpio, component: w.component, signal: w.pinName } });
  });
  return out.slice(0, limit);
}

/** Everything the side panel states about a selection, as plain data (the panel formats it). */
export function describeSelection(model, sel) {
  const r = resolveSelection(model, sel);
  if (!r.any) return null;
  if (r.kind === 'component') {
    const c = model.byId[sel.component];
    return { kind: 'component', component: c, wires: model.wires.filter((w) => r.wires.has(w.id)) };
  }
  if (r.kind === 'wire') {
    const w = model.wires.find((x) => x.id === sel.signal);
    return { kind: 'wire', wire: w, component: model.byId[w.component], pad: model.pads.find((p) => p.gpio === w.gpio) };
  }
  const pad = model.pads.find((p) => p.gpio === sel.gpio);
  return { kind: 'pin', pad, wires: model.wires.filter((w) => r.wires.has(w.id)), components: [...r.components].map((id) => model.byId[id]) };
}
