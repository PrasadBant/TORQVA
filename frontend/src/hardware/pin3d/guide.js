// Guided wiring assistant. PURE: it turns the scene model's connection list into an ordered, plain-language checklist. Every wire step comes from a connection record
// (firmware signal or documented intent); what the docs say is NOT documented becomes a "not documented" note and never an instruction. The checklist is USER-REPORTED
// completion only: it never gates the motor, a deployment or anything else.
import { SIGNAL_CATEGORY } from '../pinStyle.js';
import { isController, partById } from './scene.js';

export const GUIDE_STORAGE_KEY = 'torqva.pin3d.guide.v1';

const MOTOR_SIDE = new Set(['Motor and drive', 'Motor power']);
const KIND_RANK = { power: 0, ground: 0, motor_power: 0, signal: 1, passive: 2 };

export const VERIFICATION_TEXT = {
  physically_verified: 'Physically verified on the rig',
  verification_required: 'Configured in firmware, verification required',
  documented_not_verified: 'Documented intent, not verified on the rig',
  not_documented: 'Not documented / not verified',
};

const SAFETY_STEPS = [
  'Disconnect the USB cable and switch off and unplug the 24 V supply before you touch any wire.',
  'Keep the 24 V motor circuit apart from the 3.3 V logic wiring. Do not let a motor-supply wire touch a logic pin.',
  'Join grounds only where a connection below says so.',
  'Before you power anything, check every connection twice against this list and against the part itself.',
];

const requirementsOf = (r) => {
  const bits = [];
  if (r.voltage) bits.push(`${r.voltage} (documented)`);
  if (r.electrical) bits.push(r.electrical);
  return bits.length ? bits.join(' ') : null;
};

function cautionOf(r) {
  const bits = [];
  if (r.kind === 'motor_power' || /24\s?V/i.test(r.voltage || '')) bits.push('This is part of the 24 V motor circuit. Keep it apart from the 3.3 V logic and wire it with the supply off.');
  if (r.strapping) bits.push(`GPIO ${r.gpio} is a boot-strapping pin of the controller. Read the part's electrical note before connecting it.`);
  return bits.length ? bits.join(' ') : null;
}

function connectionStep(r, model) {
  const comp = partById(model, r.component);
  const cat = SIGNAL_CATEGORY[r.category];
  const title = r.kind === 'passive' ? `Fit ${r.signal}` : `Connect ${r.from.label} to ${r.to.label}`;
  return {
    id: `conn:${r.id}`, kind: 'connection', component: r.component, title, purpose: r.purpose,
    why: `${comp?.beginner || ''}${cat ? ` Wire type: ${cat.tag}.` : ''}`.trim(),
    connectionId: r.id, from: r.from, to: r.to, gpio: r.gpio, requirements: requirementsOf(r), caution: cautionOf(r),
    verification: VERIFICATION_TEXT[r.verification] || VERIFICATION_TEXT.verification_required, source: r.source, category: r.category, sel: r.sel,
  };
}

/** Build the guide. `steps` is the ordered list; `components` lists each guided component with the ids of its steps. */
export function buildGuide(model) {
  const steps = [{
    id: 'safety', kind: 'safety', component: null, title: 'Before you start: power off', purpose: SAFETY_STEPS[0],
    why: SAFETY_STEPS.slice(1).join(' '), connectionId: null, from: null, to: null, gpio: null, requirements: null, caution: null,
    verification: 'General wiring practice, not a measurement of this rig', sel: null, items: SAFETY_STEPS,
  }];
  const components = [];
  if (!model) return { steps, components };
  const registry = model.components.filter((c) => !isController(model, c.id));
  const targets = [...registry.filter((c) => !MOTOR_SIDE.has(c.group)), ...registry.filter((c) => MOTOR_SIDE.has(c.group)), ...(model.documentedParts || [])];
  const conns = model.connections || [];
  const notes = model.undocumented || [];
  const seen = new Set(targets.map((c) => c.id));
  const orphanNotes = notes.filter((u) => !u.component || !seen.has(u.component));
  const section = (c, id) => {
    const own = conns.filter((r) => r.component === id).sort((a, b) => KIND_RANK[a.kind] - KIND_RANK[b.kind]);
    const ownNotes = notes.filter((u) => u.component === id);
    const mine = [{
      id: `intro:${id}`, kind: 'intro', component: id, title: c ? c.name : 'Rig', purpose: c ? c.beginner : 'Items the documentation does not cover.', why: c?.electrical ? `Electrical note from the registry: ${c.electrical}` : 'No electrical note is recorded for this part.',
      connectionId: null, from: null, to: null, gpio: null, requirements: c?.electrical || null, caution: null, verification: VERIFICATION_TEXT[c?.verification] || VERIFICATION_TEXT.verification_required, sel: c ? { component: id } : null,
    }];
    own.forEach((r) => mine.push(connectionStep(r, model)));
    ownNotes.forEach((u) => mine.push({
      id: `note:${u.id}`, kind: 'note', component: id, title: `${c ? c.short : 'Rig'}${u.terminal ? ` ${u.terminal}` : ''}: not documented`, purpose: u.text,
      why: 'The documentation does not give this connection, so this guide gives no instruction for it. Check the part’s own datasheet or ask the owner.', connectionId: null, from: null, to: null, gpio: null,
      requirements: null, caution: null, verification: VERIFICATION_TEXT.not_documented, sel: c ? { component: id } : null, source: u.source || null,
    }));
    return mine;
  };
  targets.forEach((c) => {
    const mine = section(c, c.id);
    steps.push(...mine);
    components.push({ id: c.id, name: c.name, short: c.short, beginner: c.beginner, stepIds: mine.map((s) => s.id) });
  });
  if (orphanNotes.length) {
    const mine = orphanNotes.map((u) => ({
      id: `note:${u.id}`, kind: 'note', component: u.component || null, title: `${u.component || 'Rig'}${u.terminal ? ` ${u.terminal}` : ''}: not documented`, purpose: u.text,
      why: 'The documentation does not give this connection, so this guide gives no instruction for it.', connectionId: null, from: null, to: null, gpio: null, requirements: null, caution: null,
      verification: VERIFICATION_TEXT.not_documented, sel: null, source: u.source || null,
    }));
    steps.push(...mine);
    components.push({ id: 'rig', name: 'Other items', short: 'Other', beginner: '', stepIds: mine.map((s) => s.id) });
  }
  return { steps, components };
}

/** Checklist persistence (storage is injected; missing or corrupt data gives an empty set). */
export function loadChecklist(storage) {
  try {
    const raw = storage?.getItem?.(GUIDE_STORAGE_KEY);
    const v = raw ? JSON.parse(raw) : null;
    return new Set(Array.isArray(v) ? v.filter((x) => typeof x === 'string') : []);
  } catch { return new Set(); }
}
export function saveChecklist(storage, set) {
  try { storage?.setItem?.(GUIDE_STORAGE_KEY, JSON.stringify([...(set || [])])); return true; } catch { return false; }
}

/** Progress over connection steps only (notes and intros are not checkable). */
export function progress(steps, done) {
  const conn = (steps || []).filter((s) => s.kind === 'connection');
  return { done: conn.filter((s) => done?.has?.(s.id)).length, total: conn.length };
}
