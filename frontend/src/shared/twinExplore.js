// Explore mode of the Digital Twin as pure functions over one "view" object: what is shown of the model and how. No DOM, no three.js, no data.
// Nothing here can reach the rig: a view only says which drawn parts are visible, opened, apart or in focus.
import { COMPONENT, COMPONENTS, MOTOR_PARTS, RIG_PARTS } from './twinParts.js';
import { GUIDE, HOW_STEPS, INSPECT_STEPS } from './twinGuide.js';

/** The component tree, in the order the numbers follow. The same number is used in the tree and on the model. */
const GROUPS = [
  ['Motor', ['motor']], ['Output and mounting', ['shaft', 'base']], ['Sensors', ['hall', 'temp', 'accel', 'ina', 'mic', 'rfid', 'rfidKey']],
  ['Control and power', ['controller', 'driver', 'psu', 'oled', 'leds', 'buzzer']], ['Wiring', ['harness']],
];
const INWARDS = INSPECT_STEPS.map((s) => s.id);
const childrenOf = (id) => (id === 'motor' ? [...MOTOR_PARTS].sort((a, b) => INWARDS.indexOf(a.id) - INWARDS.indexOf(b.id)) : RIG_PARTS.filter((p) => p.parent === id)).map((p) => p.id);
let n = 0;
export const TREE = GROUPS.map(([label, ids]) => ({ label, items: ids.map((id) => ({ id, no: ++n, children: childrenOf(id).map((c) => ({ id: c, no: ++n })) })) }));
/** Number of every component, shared by the tree, the labels on the model and the tours. */
export const NUMBER = Object.fromEntries(TREE.flatMap((g) => g.items).flatMap((i) => [i, ...i.children]).map((i) => [i.id, i.no]));
const PARENT = Object.fromEntries(Object.values(COMPONENT).map((c) => [c.id, c.parent || null]));
export const parentOf = (id) => PARENT[id] || null;
export const TOP_LEVEL = COMPONENTS.map((c) => c.id);

const words = (id) => { const c = COMPONENT[id], g = GUIDE[id]; return `${NUMBER[id]} ${c.name} ${c.part} ${id} ${g?.what || ''}`.toLowerCase(); };
/** Search the tree: every word of the query must occur in the number, name, type or purpose of a component. A match inside a part also shows its parent. */
export function searchTree(query) {
  const q = String(query || '').toLowerCase().split(/\s+/).filter(Boolean);
  if (!q.length) return TREE;
  const hit = (id) => { const w = words(id); return q.every((x) => w.includes(x)); };
  return TREE.map((g) => ({ ...g, items: g.items.map((i) => ({ ...i, hit: hit(i.id), children: i.children.filter((c) => hit(c.id)) })).filter((i) => i.hit || i.children.length) })).filter((g) => g.items.length);
}

/** A fresh view: the complete, assembled rig. `quality` is the remembered preset. */
export const initialView = (quality) => ({
  labels: false, markers: true, overlays: false, isolate: false, explode: false, explodeAmount: 1, cutaway: false, section: 'axis', sectionPos: null, sectionFlip: false, layer: false, edges: false, ortho: false,
  wiring: true, grid: false, xray: false, subject: 'rig', study: null, hidden: [], explore: false, tour: null, step: 0, home: 0, ...(quality ? { quality } : null),
});
const CLOSED = { isolate: false, explode: false, explodeAmount: 1, cutaway: false, xray: false, study: null, hidden: [], subject: 'rig', tour: null, step: 0 };
/** Everything back: the complete assembled model in its default view (`home` counts the requests; the viewport moves the camera). The display switches, the quality and explore mode itself stay as chosen. */
export const wholeModel = (v) => ({ ...v, ...CLOSED, home: v.home + 1 });
export const isWhole = (v) => v.subject === 'rig' && !v.isolate && !v.explode && !v.cutaway && !v.xray && !v.study && !v.tour && !v.hidden.length;
/** One of the four ways to look at the motor. */
export const MODES = ['assembled', 'xray', 'cutaway', 'explode'];
export const withMode = (v, mode) => ({ ...v, xray: mode === 'xray', cutaway: mode === 'cutaway', explode: mode === 'explode' });
export const isOpen = (v) => v.explode || v.cutaway || v.xray;

export const isHidden = (v, id) => v.hidden.includes(id) || (!!parentOf(id) && v.hidden.includes(parentOf(id)));
export const hide = (v, id) => (COMPONENT[id] && !v.hidden.includes(id) ? { ...v, hidden: [...v.hidden, id], isolate: false } : v);
/** Show a part again. If its whole component was hidden, the component comes back too. */
export const unhide = (v, id) => ({ ...v, hidden: v.hidden.filter((x) => x !== id && x !== parentOf(id)) });
export const showAll = (v) => ({ ...v, hidden: [], isolate: false });

/** The view in which a selected part can be seen: not hidden, with the rig round it when it is not on the motor, and with the casing open when it is inside. */
export function reveal(v, id) {
  const c = COMPONENT[id];
  if (!c) return v;
  let o = isHidden(v, id) ? unhide(v, id) : v;
  const onMotor = id === 'motor' || c.parent === 'motor';
  if (o.subject === 'motor' && ((!onMotor && id !== 'shaft') || id === 'm-screws')) o = { ...o, subject: 'rig' };
  if (c.inside && !isOpen(o)) o = { ...o, cutaway: true, section: 'axis', sectionPos: null, sectionFlip: false };
  if (c.inside && o.explore && !o.explode && !(o.cutaway && o.section !== 'axis')) o = { ...o, subject: 'motor' };       // looking inside: without the rig, whose cables would cross the view
  if (c.parent === 'harness' || id === 'harness') { if (o.explode) o = { ...o, explode: false }; if (!o.wiring) o = { ...o, wiring: true }; }
  return o;
}

export const TOURS = { inspect: { label: 'Guided inspection', steps: INSPECT_STEPS }, how: { label: 'How it works', steps: HOW_STEPS } };
export const stepOf = (v) => (v.tour ? TOURS[v.tour].steps[v.step] : null);
/** Go to a step of a tour (held inside it). Each step sets its own view, so steps can be visited in any order. */
export function toStep(v, tour, step) {
  const s = TOURS[tour].steps, at = Math.min(s.length - 1, Math.max(0, step));
  return { ...v, ...CLOSED, section: 'axis', sectionPos: null, sectionFlip: false, wiring: true, explore: true, tour, step: at, ...s[at].view };
}
export const leaveTour = (v) => (v.tour ? wholeModel(v) : v);

/** Components that get a numbered label: the top level, plus the pieces of the component that is being looked at. The motor's parts have their own name tags once it is open. */
export function numbered(v, selected) {
  if (!v.explore || v.tour === 'how') return [];
  if (v.subject === 'motor' || isOpen(v)) return [];
  const family = parentOf(selected) || selected;
  return [...TOP_LEVEL, ...RIG_PARTS.filter((p) => p.parent === family).map((p) => p.id)].filter((id) => !isHidden(v, id));
}
