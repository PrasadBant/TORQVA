// Breadboard wiring workspace of the 3D hardware twin. PURE: no Three.js, no DOM. It turns the scene model (scene.js: components, firmware wires) and the documented wiring
// (pins.wiring from the backend registry) into breadboards, module placements, jumpers, seated passives, motor-power cables and electrical nets.
//
// What is a fact and what is a drawing:
//   - Signal jumpers: exactly one per firmware wire (a pin-table row with a GPIO). Nothing else is a signal connection.
//   - Power / ground jumpers, passives and motor-power cables: only what the documentation states (pins.wiring, each item with its source). "Documented intent, not
//     verified on the rig." Where the docs are silent (an `unknowns` entry, e.g. the A3144 VCC rail) the pin is drawn and left unconnected.
//   - Breadboards, hole numbers, rail assignment and jumper routes are ILLUSTRATIVE: a teaching layout (TORQVA_WIRING.md: "Breadboard for bench tests only; final build
//     soldered"). Every board, hole and jumper carries illustrative: true.
//   - Motor power (PSU, INA219 VIN+/VIN−, BTS7960, motor, bulk capacitor) never touches a breadboard: it is a separate "Motor power" zone with cables.
//
// Board geometry (board-local millimetres; x right, z towards the viewer; the board centre is the origin):
//   - Main grid: columns 1..cols at x = (col − (cols+1)/2)·2.54. Rows a–e at z = −13.97 … −3.81 (a is the far/top edge), a 7.62 mm centre channel, rows f–j at +3.81 … +13.97.
//     A strip is the 5 holes a–e or f–j of one column; the channel isolates the two halves.
//   - Rails: two pairs, `top` (−z) and `bottom` (+z). In each pair the INNER rail (nearer the rows, |z| = 19.05) is "+" and the OUTER rail (|z| = 21.59) is "−".
//     Rail holes come in groups of 5 with a one-pitch gap (830: 10 groups = 50 holes per rail; 400: 5 groups = 25). CHOICE: each rail is modelled CONTINUOUS end to end
//     (one strip per rail); some real 830 boards split the rails in the middle; the layout is illustrative either way.
//   - Hole ids: `${boardId}:${col}${row}` (e.g. bb-sensors:12e); rail holes `${boardId}:rail-${edge}${polarity}:${k}` (e.g. bb-sensors:rail-bottom+:7), polarity "+" or "-".
//     Strip ids: `${boardId}:${col}a-e`, `${boardId}:${col}f-j`, rails `${boardId}:${edge}${polarity}` (= rail.id).
//   - Holes are never materialised per board (an 830 board has 830): ids, strips and positions are computed on demand.
//
// Module placement: one header row per module, consecutive columns, in the half of the board NEAREST the controller (back board: row f; front board: row e). The module
// body overhangs the channel away from the controller (placement.bodyDir, in z), the free holes of the near half take the jumpers and passive legs, and the near-edge
// rail pair carries the documented power nets.

export const PITCH = 2.54;
const ROWS = 'abcdefghij';
const ROW_Z = Object.fromEntries([...ROWS].map((r, i) => [r, (i < 5 ? -(1.5 + (4 - i)) : 1.5 + (i - 5)) * PITCH]));
const RAIL_Z = { '+': 7.5 * PITCH, '-': 8.5 * PITCH };

/** Standard solderless breadboards. 830 = 63 × 10 + 4 rails × 50; 400 = 30 × 10 + 4 rails × 25. */
export const BOARD_SPECS = {
  full: { kind: 'full', label: '830-point breadboard', holes: 830, cols: 63, rows: ROWS, railHoles: 50, railGroups: 10, w: 165.1, d: 54.6, pitch: PITCH },
  half: { kind: 'half', label: '400-point breadboard', holes: 400, cols: 30, rows: ROWS, railHoles: 25, railGroups: 5, w: 82.6, d: 54.6, pitch: PITCH },
};

/** Workspace spacing in millimetres (presentation). espScale: the controller is drawn larger than the modules for readability; trackPitch: spacing of jumper tracks. */
export const WORKSPACE = { espScale: 2.0, plateMargin: 6, corridorMin: 22, trackPitch: 2.1, boardGap: 14, zoneGap: 26, itemGap: 12, moduleGapCols: 2, minSlotCols: 8, anchorW: 18, anchorGap: 10 };

/** Per board side: the header row, the free near-half rows (jumpers take the outermost first, passive legs the middle), the near rail edge and the body direction. */
const SIDES = {
  back: { headerRow: 'f', jumperRows: ['j', 'i', 'h', 'g'], passiveRows: ['h', 'g', 'i', 'j'], railEdge: 'bottom', farEdge: 'top', bodyDir: -1 },
  front: { headerRow: 'e', jumperRows: ['a', 'b', 'c', 'd'], passiveRows: ['c', 'd', 'b', 'a'], railEdge: 'top', farEdge: 'bottom', bodyDir: 1 },
};
const ROLES = { sensors: { id: 'bb-sensors', label: 'Sensor breadboard', side: 'back' }, peripherals: { id: 'bb-peripherals', label: 'Peripheral breadboard', side: 'front' } };
export const MOTOR_GROUPS = new Set(['Motor and drive', 'Motor power']);
/** Documented terminals that are not header pins on a breadboard module (D4): CS/SDO are module straps, INA219 VIN± are screw terminals on the motor-power side. */
const NON_HEADER = new Set(['CS', 'SDO', 'VIN+', 'VIN-']);
export const ILLUSTRATIVE_TEXT = 'Breadboard positions, hole numbers, rail assignment and jumper routes are an illustrative teaching layout, not the rig\'s recorded wiring.';

const norm = (t) => String(t ?? '').replace(/[−–]/g, '-').trim().toUpperCase();
const uniq = (a) => [...new Set(a)];
const bid = (board) => (typeof board === 'string' ? board : board?.id);

// ------------------------------------------------------------------------------------------------------------------------------ wiring payload
/** The backend's pins.wiring, normalised. Absent → status "absent" and empty lists (nothing documented is drawn). */
export function normaliseWiring(w) {
  if (!w || typeof w !== 'object') {
    return { status: 'absent', text: null, sources: [], nets: [], passives: [], cables: [], unknowns: [], motorPower: { members: [], note: null }, breadboard: { documented: false, text: null }, componentsExtra: [] };
  }
  return {
    status: w.status || 'documented_not_verified', text: w.text || null, sources: [...(w.sources || [])],
    nets: (w.nets || []).filter((n) => n && n.id).map((n) => ({ ...n, members: [...(n.members || [])] })),
    passives: (w.passives || []).filter((p) => p && p.id).map((p) => ({ ...p, ends: [...(p.ends || [])] })),
    cables: (w.motor_power?.cables || []).filter((c) => c && c.id).map((c) => ({ ...c })),
    unknowns: [...(w.unknowns || [])],
    motorPower: { members: [...(w.motor_power?.members || [])], note: w.motor_power?.note || null },
    breadboard: { documented: false, text: null, ...(w.breadboard || {}) },
    componentsExtra: [...(w.components_extra || [])],
  };
}
const wiringOf = (model) => model?.wiring || normaliseWiring(null);

// ------------------------------------------------------------------------------------------------------------------------------ holes and strips
export const holeId = (board, col, row) => `${bid(board)}:${col}${row}`;
export const railHoleId = (board, rail, k) => `${bid(board)}:rail-${rail}:${k}`;

/** { board, type:'main', col, row } | { board, type:'rail', edge, polarity, rail, k } | null */
export function parseHole(id) {
  const s = String(id ?? '');
  let m = /^([^:]+):(\d{1,2})([a-j])$/.exec(s);
  if (m) return { board: m[1], type: 'main', col: Number(m[2]), row: m[3] };
  m = /^([^:]+):rail-(top|bottom)([+-]):(\d{1,2})$/.exec(s);
  if (m) return { board: m[1], type: 'rail', edge: m[2], polarity: m[3], rail: `${m[2]}${m[3]}`, k: Number(m[4]) };
  return null;
}

/** The strip a hole belongs to (a–e or f–j of its column, or its whole rail). */
export function stripIdOf(id) {
  const p = parseHole(id);
  if (!p) return null;
  return p.type === 'main' ? `${p.board}:${p.col}${p.row <= 'e' ? 'a-e' : 'f-j'}` : `${p.board}:${p.rail}`;
}

function parseStrip(sid) {
  const s = String(sid ?? '');
  let m = /^([^:]+):(\d{1,2})(a-e|f-j)$/.exec(s);
  if (m) return { board: m[1], type: 'main', col: Number(m[2]), half: m[3] };
  m = /^([^:]+):(top|bottom)([+-])$/.exec(s);
  if (m) return { board: m[1], type: 'rail', rail: `${m[2]}${m[3]}` };
  return null;
}

/** Is this hole on this board? */
export function isHoleOn(board, id) {
  const p = parseHole(id);
  if (!p || !board || p.board !== board.id) return false;
  return p.type === 'main' ? p.col >= 1 && p.col <= board.cols : p.k >= 0 && p.k < board.railHoles;
}

/** Every hole of a strip id on this board. */
export function holesOfStrip(board, sid) {
  const p = parseStrip(sid);
  if (!p || !board || p.board !== board.id) return [];
  if (p.type === 'main') return p.col >= 1 && p.col <= board.cols ? [...(p.half === 'a-e' ? 'abcde' : 'fghij')].map((r) => holeId(board, p.col, r)) : [];
  return Array.from({ length: board.railHoles }, (_, k) => railHoleId(board, p.rail, k));
}

/** The holes electrically connected to a hole by the board itself: the 5 holes of its half-column, or its whole rail. [] for a hole not on the board. */
export function holeStrip(board, id) { return isHoleOn(board, id) ? holesOfStrip(board, stripIdOf(id)) : []; }

/** Column position (fractional, 1-based column units) of rail hole k: groups of 5 with a one-pitch gap, centred on the board. */
export function railCol(board, k) { return (board.cols + 1) / 2 - (board.railGroups * 6 - 2) / 2 + Math.floor(k / 5) * 6 + (k % 5); }
export const colX = (board, col) => (col - (board.cols + 1) / 2) * PITCH;

/** Board-local position { x, z } in millimetres of a hole (see the geometry note at the top). null for a hole not on the board. */
export function holeLocal(board, id) {
  if (!isHoleOn(board, id)) return null;
  const p = parseHole(id);
  if (p.type === 'main') return { x: colX(board, p.col), z: ROW_Z[p.row] };
  return { x: colX(board, railCol(board, p.k)), z: (p.edge === 'top' ? -1 : 1) * RAIL_Z[p.polarity] };
}

// ------------------------------------------------------------------------------------------------------------------------------ boards and modules
const isCtl = (c) => !!c && (c.kind === 'controller' || c.group === 'Controller');
/** Which breadboard a component stands on: 'sensors' | 'peripherals' | null (controller plate or the motor-power zone). */
export function boardRole(c) {
  if (!c || isCtl(c) || MOTOR_GROUPS.has(c.group) || c.documented) return null;
  return c.group === 'Sensors' ? 'sensors' : 'peripherals';
}

function docTerminals(model, compId) {
  const W = wiringOf(model); const out = [];
  W.nets.forEach((n) => n.members.forEach((m) => { if (m && m.component === compId) out.push({ terminal: m.terminal, net: n.id, netKind: n.kind, source: m.source || n.source || null, unknown: null }); }));
  W.unknowns.forEach((u) => { if (u && u.component === compId && u.terminal) out.push({ terminal: u.terminal, net: null, netKind: null, source: u.source || null, unknown: u.text || 'NOT VERIFIED' }); });
  return out;
}

/**
 * The header of a module on a breadboard (D4): its documented power terminals (VCC first), then ground, then its firmware signal rows in registry order (terminal =
 * pin_name), then any other documented terminal. Module straps (CS, SDO) and motor-power screw terminals (VIN+, VIN−, anything on a motor-power net or cable) are not
 * header pins. Returns [{ terminal, kind: 'power'|'ground'|'signal'|'other', net, signal?, gpio?, source, unknown }].
 */
export function headerOrder(component, model) {
  if (!component) return [];
  const rows = component.rows || [];
  const wireIds = new Set((model?.wires || []).map((w) => w.id));
  const sigNames = new Set(rows.flatMap((r) => [norm(r.pin_name), norm(r.signal)]));
  const W = wiringOf(model);
  const motorTerms = new Set();
  W.nets.filter((n) => n.kind === 'motor_power').forEach((n) => n.members.forEach((m) => { if (m?.component === component.id) motorTerms.add(norm(m.terminal)); }));
  W.cables.forEach((c) => [c.from, c.to].forEach((e) => { if (e?.component === component.id) motorTerms.add(norm(e.terminal)); }));
  const power = []; const ground = []; const other = []; const seen = new Set();
  docTerminals(model, component.id).forEach((d) => {
    const t = norm(d.terminal);
    if (!t || seen.has(t) || sigNames.has(t) || motorTerms.has(t) || NON_HEADER.has(t.split(/[\s/]/)[0]) || d.netKind === 'motor_power') return;
    seen.add(t);
    const kind = d.netKind === 'ground' || /^(GND|VSS|-)$/.test(t) ? 'ground' : d.netKind === 'power' || /^(VCC|VDD|3V3|3\.3V|5V|VIN|\+)$/.test(t) ? 'power' : 'other';
    (kind === 'power' ? power : kind === 'ground' ? ground : other).push({ terminal: d.terminal, kind, net: d.net, source: d.source, unknown: d.unknown });
  });
  const signals = []; const seenSig = new Set();
  rows.forEach((r) => {
    if (seenSig.has(r.pin_name)) return; seenSig.add(r.pin_name);
    signals.push({ terminal: r.pin_name, kind: 'signal', signal: r.signal, gpio: r.gpio ?? null, net: wireIds.has(r.pin_name) ? `sig:${r.pin_name}` : null, source: r.source || null, unknown: null });
  });
  return [...power, ...ground, ...signals, ...other];
}

function boardsAndModules(model) {
  const boards = []; const modules = {}; const open = {}; const count = {};
  const W = wiringOf(model);
  (model?.components || []).forEach((c) => {
    const role = boardRole(c);
    if (!role) return;
    const pins = headerOrder(c, model);
    const need = Math.max(pins.length + WORKSPACE.moduleGapCols, WORKSPACE.minSlotCols);
    let b = open[role];
    if (!b || b.used + need > b.cols) {
      count[role] = (count[role] || 0) + 1;
      const R = ROLES[role]; const S = SIDES[R.side]; const spec = BOARD_SPECS.full;
      b = {
        id: count[role] === 1 ? R.id : `${R.id}-${count[role]}`, role, label: count[role] === 1 ? R.label : `${R.label} ${count[role]}`,
        kind: spec.kind, holes: spec.holes, cols: spec.cols, railHoles: spec.railHoles, railGroups: spec.railGroups, w: spec.w, d: spec.d, pitch: PITCH,
        side: R.side, headerRow: S.headerRow, railEdge: S.railEdge, bodyDir: S.bodyDir, ids: [], rails: [], illustrative: true, used: 0,
      };
      boards.push(b); open[role] = b;
    }
    b.ids.push(c.id); b.used += need; modules[c.id] = { id: c.id, board: b.id, pins, need };
  });
  // rails: the near-edge pair carries the first documented power and ground net of the board's modules (and of passives seated there), the far pair a second one
  const netKind = Object.fromEntries(W.nets.map((n) => [n.id, n.kind]));
  boards.forEach((b) => {
    const pins = b.ids.flatMap((id) => modules[id].pins);
    const passiveNets = W.passives.filter((p) => p.placement === 'breadboard' && p.ends.some((e) => e?.component && b.ids.includes(e.component))).flatMap((p) => p.ends.filter((e) => e?.net).map((e) => e.net));
    const nets = uniq([...pins.filter((p) => p.net && (p.kind === 'power' || p.kind === 'ground')).map((p) => p.net), ...passiveNets]);
    const power = nets.filter((n) => netKind[n] === 'power'); const ground = nets.filter((n) => netKind[n] === 'ground');
    const S = SIDES[b.side];
    b.rails = [S.railEdge, S.farEdge].flatMap((edge, i) => ['+', '-'].map((pol) => ({ id: `${b.id}:${edge}${pol}`, edge, polarity: pol, near: i === 0, net: (pol === '+' ? power : ground)[i] || null })));
    delete b.used;
  });
  return { boards, modules };
}

/** Which breadboards exist: a Sensor breadboard for the Sensors group, a Peripheral breadboard for the rest; more of each when the modules do not fit. Full-size (830). */
export function planBoards(model) { return boardsAndModules(model).boards; }

function placeAll(boards, modules) {
  const placements = {};
  boards.forEach((b) => {
    const S = SIDES[b.side];
    const mods = b.ids.map((id) => modules[id]);
    const extra = b.cols - mods.reduce((a, m) => a + m.need, 0);
    const each = mods.length ? Math.max(0, Math.floor(extra / mods.length)) : 0;
    let col0 = 1 + Math.max(0, Math.floor((extra - each * mods.length) / 2));
    mods.forEach((m) => {
      const s = m.need + each; const span = Math.min(m.pins.length, b.cols);
      const first = col0 + Math.floor((s - span) / 2);
      const pins = m.pins.slice(0, span).map((p, i) => ({ ...p, col: first + i, holeId: holeId(b, first + i, S.headerRow) }));
      placements[m.id] = {
        component: m.id, board: b.id, col: first, row: S.headerRow, span, pins, pinHole: Object.fromEntries(pins.map((p) => [p.terminal, p.holeId])),
        slot: { col0, col1: col0 + s - 1, w: s * PITCH, cx: colX(b, col0 + (s - 1) / 2) }, bodyDir: S.bodyDir, illustrative: true,
      };
      col0 += s;
    });
  });
  return placements;
}

/** Where each breadboard module's header sits: consecutive columns in one row, ≥ 2 empty columns between modules, deterministic. */
export function placeModules(model) { const { boards, modules } = boardsAndModules(model); return placeAll(boards, modules); }

const pinOf = (pl, terminal, pinName) => {
  if (!pl) return null;
  const a = norm(pinName); const t = norm(terminal);
  return pl.pins.find((p) => (a && norm(p.terminal) === a)) || pl.pins.find((p) => norm(p.terminal) === t || (p.signal != null && norm(p.signal) === t)) || null;
};

// ------------------------------------------------------------------------------------------------------------------------------ jumpers, passives, cables, nets
function planWiring(model, boards, placements) {
  const W = wiringOf(model);
  const boardById = Object.fromEntries(boards.map((b) => [b.id, b]));
  const netById = Object.fromEntries(W.nets.map((n) => [n.id, n]));
  const used = new Set(); const holeUse = {}; const stripNet = {};
  const use = (h, occ) => { used.add(h); (holeUse[h] ||= []).push(occ); };
  const freeIn = (b, col, rows, extra) => { for (const r of rows) { const h = holeId(b, col, r); if (!used.has(h) && !extra?.has(h)) return h; } return null; };
  const freeRail = (b, rail, col, extra) => {
    let best = null; let bd = Infinity;
    for (let k = 0; k < b.railHoles; k += 1) { const h = railHoleId(b, `${rail.edge}${rail.polarity}`, k); if (used.has(h) || extra?.has(h)) continue; const d = Math.abs(railCol(b, k) - col); if (d < bd - 1e-9) { bd = d; best = h; } }
    return best;
  };
  // module pins
  boards.forEach((b) => b.ids.forEach((id) => placements[id].pins.forEach((p) => {
    use(p.holeId, { type: 'pin', component: id, terminal: p.terminal, kind: p.kind });
    stripNet[stripIdOf(p.holeId)] = p.net || null;
  })));
  boards.forEach((b) => b.rails.forEach((r) => { if (r.net) stripNet[r.id] = r.net; }));

  const jumpers = [];
  // 1. one signal jumper per firmware wire: GPIO pad → a free hole in the strip of the module pin (or straight to the terminal of a part that is not on a breadboard)
  (model?.wires || []).forEach((w) => {
    const pl = placements[w.component]; const b = pl && boardById[pl.board];
    const pin = pl ? pl.pins.find((p) => p.terminal === w.pinName) : null;
    const base = { type: 'jumper', id: `j:${w.id}`, kind: 'signal', wire: w.id, net: `sig:${w.id}`, cls: w.cls, component: w.component, terminal: w.pinName, from: { gpio: w.gpio }, verified: !!w.verified, documented: false, illustrative: true, source: model?.source || null };
    const h = pin && b ? freeIn(b, pin.col, SIDES[b.side].jumperRows) : null;
    if (h) { use(h, { type: 'jumper', id: base.id, end: 'to' }); jumpers.push({ ...base, board: b.id, to: { hole: h } }); }
    else jumpers.push({ ...base, board: null, to: { component: w.component, terminal: w.pinName } });
  });
  // 2. documented power / ground: rail → the strip of each module pin the docs connect to that net
  boards.forEach((b) => b.ids.forEach((id) => placements[id].pins.forEach((p) => {
    if ((p.kind !== 'power' && p.kind !== 'ground') || !p.net) return;
    const rail = b.rails.find((r) => r.net === p.net); const net = netById[p.net];
    if (!rail || !net) return;
    const sh = freeIn(b, p.col, SIDES[b.side].jumperRows); const rh = freeRail(b, rail, p.col);
    if (!sh || !rh) return;
    const j = { type: 'jumper', id: `j:rail:${id}:${p.terminal}`, kind: net.kind === 'ground' ? 'ground' : 'power', net: p.net, component: id, terminal: p.terminal, board: b.id, from: { hole: rh }, to: { hole: sh }, verified: false, documented: true, illustrative: true, source: p.source || net.source || null };
    use(rh, { type: 'jumper', id: j.id, end: 'from' }); use(sh, { type: 'jumper', id: j.id, end: 'to' }); jumpers.push(j);
  })));
  // 3. passives: seated across two holes when both ends land on the same breadboard, otherwise anchored next to the part they serve
  const termNet = (component, terminal, pinName) => {
    const pin = pinOf(placements[component], terminal, pinName);
    if (pin) return pin.net;
    const row = (model?.wires || []).find((w) => w.component === component && (norm(w.pinName) === norm(pinName) || norm(w.pinName) === norm(terminal) || norm(w.signal) === norm(terminal)));
    if (row) return `sig:${row.id}`;
    const n = W.nets.find((x) => x.members.some((m) => m?.component === component && norm(m.terminal) === norm(terminal)));
    return n ? n.id : null;
  };
  const passives = W.passives.map((p) => {
    const ends = p.ends.map((e) => {
      if (e?.net) return { kind: 'net', net: e.net };
      const pl = placements[e?.component]; const pin = pinOf(pl, e?.terminal, e?.pin_name);
      return pin ? { kind: 'pin', board: pl.board, col: pin.col, pin, component: e.component } : { kind: 'off', component: e?.component || null };
    });
    let holes = null; let board = null;
    const pinEnds = ends.filter((e) => e.kind === 'pin');
    const b = pinEnds.length ? boardById[pinEnds[0].board] : null;
    // A passive the docs give only one end for keeps that one leg in its strip; the other leg is left open (never invented).
    if (p.placement === 'breadboard' && ends.length >= 1 && ends.length <= 2 && b && pinEnds.every((e) => e.board === b.id) && new Set(pinEnds.map((e) => e.col)).size === pinEnds.length) {
      const tmp = new Set(); const hs = [];
      for (const e of ends) {
        let h = null;
        if (e.kind === 'pin') h = freeIn(b, e.col, SIDES[b.side].passiveRows, tmp);
        else if (e.kind === 'net') { const rail = b.rails.find((r) => r.net === e.net); if (rail) h = freeRail(b, rail, pinEnds[0].col, tmp); }
        if (!h) { hs.length = 0; break; }
        tmp.add(h); hs.push(h);
      }
      if (hs.length === ends.length) { holes = hs; board = b.id; hs.forEach((h) => use(h, { type: 'passive', id: p.id })); }
    }
    const endNets = p.ends.map((e) => (e?.net ? e.net : termNet(e?.component, e?.terminal, e?.pin_name)));
    const openEnds = Math.max(0, 2 - p.ends.length);
    return { ...p, type: 'passive', holes, board, seated: !!holes && holes.length === 2, openEnds, anchor: holes ? null : (p.placement && p.placement !== 'breadboard' ? p.placement : null), endNets, documented: true, verified: false, illustrative: true };
  });
  // 4. the documented source of each rail's net: ESP32 3V3 / GND → the rail (a hole near the middle of the board, the side nearest the controller)
  boards.forEach((b) => b.rails.forEach((r) => {
    const n = r.net && netById[r.net]; const o = n?.origin;
    if (!o?.component) return;
    const rh = freeRail(b, r, (b.cols + 1) / 2);
    if (!rh) return;
    const j = { type: 'jumper', id: `j:pwr:${r.net}:${b.id}:${r.edge}${r.polarity}`, kind: n.kind === 'ground' ? 'ground' : 'power', net: r.net, board: b.id, component: o.component, terminal: o.terminal, from: { component: o.component, terminal: o.terminal }, to: { hole: rh }, verified: false, documented: true, illustrative: true, source: n.source || null };
    use(rh, { type: 'jumper', id: j.id, end: 'to' }); jumpers.push(j);
  }));
  const cables = W.cables.map((c) => ({ ...c, type: 'cable', zone: 'motor_power', documented: true, verified: false, illustrative: true }));

  // nets: documented nets and one signal net per firmware wire
  const nets = {};
  const memberOf = (component, terminal) => { const pin = pinOf(placements[component], terminal); return { hole: pin?.holeId || null, placed: !!pin }; };
  W.nets.forEach((n) => {
    nets[n.id] = { id: n.id, label: n.label || n.id, kind: n.kind || 'power', voltage: n.voltage || null, origin: n.origin || null, members: n.members.map((m) => ({ ...m, ...memberOf(m.component, m.terminal) })), strips: [], holes: [], jumpers: [], passives: [], cables: [], documented: true, source: n.source || null };
  });
  (model?.wires || []).forEach((w) => {
    const short = model.byId?.[w.component]?.short || w.component;
    nets[`sig:${w.id}`] = { id: `sig:${w.id}`, label: `${short} ${w.signal}`, kind: 'signal', wire: w.id, gpio: w.gpio, cls: w.cls, voltage: null, origin: null, members: [{ component: w.component, terminal: w.pinName, ...memberOf(w.component, w.pinName) }], strips: [], holes: [], jumpers: [], passives: [], cables: [], documented: false, source: model?.source || null };
  });
  const strips = {};
  Object.keys(holeUse).forEach((h) => { const s = stripIdOf(h); strips[s] ||= { id: s, board: parseHole(h).board, net: stripNet[s] ?? null }; });
  Object.entries(stripNet).forEach(([s, n]) => { if (n) strips[s] ||= { id: s, board: parseStrip(s).board, net: n }; });
  Object.values(strips).forEach((s) => { if (s.net && nets[s.net]) nets[s.net].strips.push(s.id); });
  Object.keys(holeUse).forEach((h) => { const n = strips[stripIdOf(h)]?.net; if (n && nets[n]) nets[n].holes.push(h); });
  jumpers.forEach((j) => { if (nets[j.net]) nets[j.net].jumpers.push(j.id); });
  passives.forEach((p) => uniq(p.endNets.filter(Boolean)).forEach((n) => { if (nets[n]) nets[n].passives.push(p.id); }));
  cables.forEach((c) => { if (nets[c.net]) nets[c.net].cables.push(c.id); });
  return { jumpers, passives, cables, nets, strips, holeUse };
}

/** Signal jumpers, documented power / ground jumpers, placed passives and motor-power cables: { jumpers, passives, cables }. */
export function planJumpers(model) {
  const { boards, modules } = boardsAndModules(model);
  const { jumpers, passives, cables } = planWiring(model, boards, placeAll(boards, modules));
  return { jumpers, passives, cables };
}

/** Everything the breadboard workspace adds to the scene model (scene.js calls this once per build). */
export function planWorkspace(model) {
  const { boards, modules } = boardsAndModules(model);
  const placements = placeAll(boards, modules);
  return { boards, placements, ...planWiring(model, boards, placements) };
}

// ------------------------------------------------------------------------------------------------------------------------------ queries
const boardOf = (model, id) => (model?.boards || []).find((b) => b.id === id) || null;

/** The holes of a strip id in this model (computed, never stored). */
export function stripHoles(model, sid) { const p = parseStrip(sid); const b = p && boardOf(model, p.board); return b ? holesOfStrip(b, sid) : []; }

/** The net on the strip of a hole, or null: "no connection" (nothing placed there, or only a pin the docs leave unconnected). */
export function netOfHole(model, id) {
  const p = parseHole(id); const b = p && boardOf(model, p.board);
  if (!b || !isHoleOn(b, id)) return null;
  return model.strips?.[stripIdOf(id)]?.net ?? null;
}

/** The complete electrical path of a net: every hole of its strips and rails, its jumpers, firmware wire, GPIO pad, parts, passives and cables. null for an unknown net. */
export function resolveNet(model, netId) {
  const n = model?.nets?.[netId];
  if (!n) return null;
  const holes = uniq([...n.strips.flatMap((s) => stripHoles(model, s)), ...n.holes]);
  const components = uniq([n.kind === 'signal' ? null : n.origin?.component, ...n.members.map((m) => m.component)].filter(Boolean));
  return { holes, jumpers: [...n.jumpers], wires: n.wire ? [n.wire] : [], pads: n.gpio != null ? [n.gpio] : [], components, passives: [...n.passives], cables: [...n.cables] };
}

// ------------------------------------------------------------------------------------------------------------------------------ workspace layout
/**
 * Where everything stands, in millimetres (x right, z towards the viewer). `sizes` is the drawn footprint { w, d } of each part by id (the controller at its drawn size).
 * The controller is in the middle on its own plate, the sensor breadboard(s) behind it, the peripheral breadboard(s) in front, with a jumper corridor between, and a
 * separate "Motor power" zone to the right holding the motor, the driver, the PSU and the anchored passives (never on a breadboard).
 * Returns { pos: {[id]: [x, z]}, boards: {[boardId]: {cx, cz, w, d, side}}, zones: [{key, label, cx, cz, w, d, ids}], corridor: {back, front}, anchors: {[passiveId]: [x, z]}, bounds }.
 * A breadboard module's pos is the centre of its header row (its body overhangs by placement.bodyDir).
 */
export function layoutWorkspace(model, sizes = {}) {
  const M = WORKSPACE;
  const sz = (id) => sizes[id] || { w: 24, d: 18 };
  const ctl = (model?.components || []).find(isCtl) || null;
  const esp = ctl ? sz(ctl.id) : { w: 70 * M.espScale, d: 28 * M.espScale };
  const pos = {}; const zones = []; const boards = {}; const anchors = {}; const corridor = {};
  if (ctl) pos[ctl.id] = [0, 0];
  zones.push({ key: 'controller', label: ctl?.short || 'Controller', cx: 0, cz: 0, w: esp.w + 2 * M.plateMargin, d: esp.d + 2 * M.plateMargin, ids: ctl ? [ctl.id] : [] });
  const allBoards = model?.boards || [];
  ['back', 'front'].forEach((side) => {
    const bs = allBoards.filter((b) => b.side === side);
    const ids = new Set(bs.map((b) => b.id));
    const tracks = (model?.jumpers || []).filter((j) => j.board && ids.has(j.board) && (j.from.gpio != null || j.from.component)).length;
    const sgn = side === 'back' ? -1 : 1;
    const width = Math.max(M.corridorMin, 10 + tracks * M.trackPitch);
    corridor[side] = { near: sgn * (esp.d / 2), far: sgn * (esp.d / 2 + width), tracks };
    let edge = esp.d / 2 + width;
    bs.forEach((b) => {
      const cz = sgn * (edge + b.d / 2);
      boards[b.id] = { cx: 0, cz, w: b.w, d: b.d, side };
      edge += b.d + M.boardGap;
      b.ids.forEach((id) => {
        const pl = model.placements?.[id];
        if (!pl) return;
        const z = ROW_Z[pl.row];
        const x = pl.pins.length ? (colX(b, pl.pins[0].col) + colX(b, pl.pins[pl.pins.length - 1].col)) / 2 : pl.slot.cx;
        pos[id] = [x, cz + z];
      });
    });
  });
  // the motor-power zone, along z from the back (away from the default camera) to the front: the parts with no firmware wire (the motor, the tallest),
  // then the supply, then the parts with firmware wires (the driver, the lowest), so nothing tall stands between the camera and the driver
  const maxHalf = Math.max(esp.w / 2 + M.plateMargin, ...allBoards.map((b) => b.w / 2));
  const rank = (c) => (c.kind === 'supply' ? 1 : c.wired ? 2 : 0);
  const items = [...(model?.components || []).filter((c) => !isCtl(c) && MOTOR_GROUPS.has(c.group)), ...(model?.documentedParts || [])]
    .map((c, i) => ({ c, i })).sort((a, b) => rank(a.c) - rank(b.c) || a.i - b.i).map((x) => x.c);
  const anchored = (model?.passives || []).filter((p) => p.anchor);
  if (items.length || anchored.length) {
    const innerW = items.length ? Math.max(...items.map((c) => sz(c.id).w)) : 0;
    const aw = anchored.length ? M.anchorW : 0;
    const dSum = items.reduce((a, c) => a + sz(c.id).d, 0) + Math.max(0, items.length - 1) * M.itemGap;
    const d = Math.max(dSum, anchored.length * M.anchorGap) + 2 * M.plateMargin;
    const w = innerW + aw + (items.length && aw ? M.itemGap / 2 : 0) + 2 * M.plateMargin;
    const x0 = maxHalf + M.zoneGap;
    const ix = x0 + M.plateMargin + innerW / 2;
    let z = -d / 2 + M.plateMargin;
    items.forEach((c) => { pos[c.id] = [ix, z + sz(c.id).d / 2]; z += sz(c.id).d + M.itemGap; });
    const ax = x0 + w - M.plateMargin - aw / 2;
    let next = -d / 2 + M.plateMargin + M.anchorGap / 2;
    anchored.forEach((p) => {
      const comp = (p.ends || []).map((e) => e?.component).find((id) => id && pos[id] && items.some((c) => c.id === id));
      const want = comp ? pos[comp][1] : next;
      const az = Math.max(want, next);
      anchors[p.id] = [ax, az]; next = az + M.anchorGap;
    });
    const top = -d / 2; const bottom = Math.max(d / 2, next - M.anchorGap / 2 + M.plateMargin);     // anchors aligned with their part may push the zone's far edge out
    zones.push({ key: 'motor_power', label: 'Motor power', cx: x0 + w / 2, cz: (top + bottom) / 2, w, d: bottom - top, ids: items.map((c) => c.id), anchors: anchored.map((p) => p.id) });
  }
  const rects = [...zones, ...Object.values(boards)];
  const xs = rects.flatMap((r) => [r.cx - r.w / 2, r.cx + r.w / 2]); const zs = rects.flatMap((r) => [r.cz - r.d / 2, r.cz + r.d / 2]);
  return { pos, boards, zones, corridor, anchors, bounds: { minX: Math.min(...xs), maxX: Math.max(...xs), minZ: Math.min(...zs), maxZ: Math.max(...zs) } };
}
