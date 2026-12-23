// @vitest-environment node
// Twin gap closure: evidence-to-component association (what it may and may not say), simulation honesty, and replay of a recording written by the REAL recorder
// (schema v2: acoustic, vibration, accelerometer columns and RFID events) next to an older v1 shape.
import { describe, expect, it } from 'vitest';
import fs from 'fs';
import path from 'path';
import { fileURLToPath } from 'url';

const dir = path.resolve(path.dirname(fileURLToPath(import.meta.url)));
const { evidenceAlerts, partOfSignal, SIGNAL_PART } = await import('../shared/twinEvidence.js');
const { replaySnap, replayModel } = await import('../shared/twinReplay.js');
const { physTwin } = await import('../shared/twinPhysMap.js');
const { simTwin } = await import('../pages/simulation/twin.jsx');
const { COMPONENT } = await import('../shared/twinParts.js');

describe('evidence to component association', () => {
  it('maps a signal only to the component whose sensor measures it, and every target is a real component', () => {
    expect(partOfSignal('vib_rms')).toBe('accel'); expect(partOfSignal('housing')).toBe('temp'); expect(partOfSignal('sound_dbfs')).toBe('mic'); expect(partOfSignal('current')).toBe('ina'); expect(partOfSignal('rpm')).toBe('hall');
    expect(partOfSignal('sim_posterior')).toBeNull(); expect(partOfSignal(undefined)).toBeNull(); expect(partOfSignal('nonsense')).toBeNull();
    for (const part of Object.values(SIGNAL_PART)) expect(COMPONENT[part], part).toBeTruthy();
  });

  it('keeps measured, predicted, suspected, supported, confirmed and contradicted apart, and never says the component is faulty', () => {
    const out = evidenceAlerts({
      anomaly: { anomalies: [{ title: 'Vibration above reference', severity: 'warn', affected_signals: ['vib_rms', 'housing'], summary: 'vib 3σ' }] },
      prediction: { warnings: [{ signal: 'housing', label: 'Housing temperature', state: 'active', summary: 'may cross in ~600 s' }, { signal: 'current', state: 'resolved' }] },
      investigation: { hypotheses: [
        { title: 'Imbalance', status: 'SUSPECTED', qualitative_support: 'weak', supporting_evidence: [{ signal: 'vib_o1' }], contradicting_evidence: [] },
        { title: 'Overload', status: 'CONFIRMED', supporting_evidence: [{ signal: 'current' }] },
        { title: 'Cooling', status: 'CONTRADICTED', contradicting_evidence: [{ signal: 'housing' }] },
        { title: 'Unknown', status: 'INSUFFICIENT_EVIDENCE', supporting_evidence: [{ signal: 'rpm' }] }] },
    });
    const kinds = out.map((a) => `${a.part}:${a.kind}`).sort();
    expect(kinds).toEqual(['accel:measured', 'accel:suspected', 'ina:confirmed', 'temp:contradicted', 'temp:measured', 'temp:predicted'].sort());
    expect(out.find((a) => a.kind === 'predicted').detail).toMatch(/not a confirmed failure/);
    for (const a of out) expect(a.detail, a.kind).toMatch(/does not mean the .* itself is faulty/);
    expect(out.some((a) => a.part === 'hall')).toBe(false);                                         // INSUFFICIENT_EVIDENCE shows nothing; a resolved warning shows nothing
    expect(out.find((a) => a.kind === 'suspected').detail).toMatch(/fault location is not established/);
    expect(['crit', 'stop']).not.toContain(out.find((a) => a.kind === 'measured').tone);            // an observation is never drawn as a sensor fault
  });

  it('leaves a finding that names no usable signal unattached (the general summary keeps it)', () => {
    expect(evidenceAlerts({ anomaly: { anomalies: [{ title: 'x', affected_signals: ['sim_posterior'] }, { title: 'y' }] }, prediction: { warnings: [{ signal: 'energy_unknown', state: 'active' }] }, investigation: { hypotheses: [{ status: 'SUPPORTED', supporting_evidence: [{ signal: 'sim_posterior' }] }] } })).toEqual([]);
    expect(evidenceAlerts()).toEqual([]); expect(evidenceAlerts({ anomaly: null, prediction: 5, investigation: { hypotheses: 'bad' } })).toEqual([]);
  });
});

describe('simulation mode', () => {
  const status = { t: 10, device: { setpoint_rpm: 1500 }, scenario: {}, last_window: { t: 10, rpm: 1500, duty: 40, voltage: 24, current: 1.2, housing: 30, vib_rms: 0.05, valid: true } };
  it('has no acoustic, RFID or LED input in the simulator, so those parts are unavailable and nothing is lit or invented', () => {
    const m = simTwin({ status, telemetry: { samples: [] }, log: [] }, { running: true });
    for (const id of ['rfid', 'mic', 'leds']) {
      const p = m.parts.find((x) => x.id === id);
      expect(p.summary).toBe('not simulated');
      expect(p.readings.every((r) => r.value === null && r.status === 'unavailable')).toBe(true);
    }
    expect(Object.values(m.indicators.leds)).toEqual(Array(5).fill('unknown')); expect(m.indicators.key).toBeNull();
    // the guard: the simulator's own window carries no such field. If it ever does, this fails and the twin must be wired to it (honestly) instead.
    expect(Object.keys(status.last_window).filter((k) => /sound|rfid|led|mic/i.test(k))).toEqual([]);
    expect(m.parts.find((x) => x.id === 'mic').readings[0].note).toMatch(/does not model/);
  });
});

describe('replay of a recording written by the real recorder (schema v2)', () => {
  const data = JSON.parse(fs.readFileSync(path.join(dir, 'fixtures', 'replay_v2.json'), 'utf8'));
  const at = (t) => { const s = replaySnap(data, t); return { s, m: replayModel(physTwin(s), data, s, 39) }; };
  const part = (m, id) => m.parts.find((p) => p.id === id);
  const reading = (m, id, key) => part(m, id).readings.find((r) => r.key === key);
  it('really is v2 with acoustic, vibration and accelerometer columns', () => {
    expect(data.schema).toBe('torqva-csv-v2'); expect(data.columns).toEqual(expect.arrayContaining(['sound_dbfs[dBFS]', 'vib_peak[g]', 'accel_z[g]', 'vib_o1[g]']));
  });
  it('every part follows the same replay time: speed, microphone, vibration and the key', () => {
    const early = at(2); expect(early.m.motion).toMatchObject({ known: true, state: 'stopped' });
    const run = at(10);
    expect(run.m.motion).toMatchObject({ spinning: true, known: true, rpm: 1500 });
    expect(reading(run.m, 'mic', 'sound_dbfs').value).toBeCloseTo(-42.1, 1);
    expect(reading(run.m, 'accel', 'vib_peak').value).toBeCloseTo(0.2, 3); expect(reading(run.m, 'accel', 'accel_z').value).toBeCloseTo(0.97, 2);
    expect(reading(run.m, 'hall', 'rpm').observed).toBe('recorded at t = 10.0 s');
    expect(reading(run.m, 'mic', 'sound_dbfs').observed).toBe('recorded at t = 10.0 s');            // one timestamp for all of them
    expect(at(5.5).m.indicators.key).toBe('ok'); expect(at(35.5).m.indicators.key).toBe('ok'); expect(at(20).m.indicators.key).toBeNull();
    expect(run.m.sourceTag).toBe('HISTORICAL'); expect(run.m.replay).toBe(true);
  });
  it('a recorded invalid microphone frame is shown invalid or unavailable, never as a number', () => {
    const bad = at(30).m; const r = reading(bad, 'mic', 'sound_dbfs');
    expect(r.value).toBeNull(); expect(['invalid', 'unavailable']).toContain(r.status);
  });
  it('recorded data never lights an LED (recordings hold no LED state) and the RFID reader health stays unknown', () => {
    const { m } = at(10);
    expect(Object.values(m.indicators.leds)).toEqual(Array(5).fill('unknown'));
    expect(part(m, 'rfid').tone).not.toBe('ok');
  });
  it('the replay modules cannot reach a command path', () => {
    for (const f of ['../shared/twinReplay.js', '../shared/twinReplayBar.jsx', '../shared/twinEvidence.js']) {
      const src = fs.readFileSync(path.join(dir, f), 'utf8');
      expect(src, f).not.toMatch(/api\.(deviceCommand|start|step|stop|approve|reject|resetEstop|deviceConnect|deviceDisconnect|commissioning\w*|rfid\w*|motor\w*|setpoint\w*|recordingStart|recordingStop)\b/);
      expect(src, f).not.toMatch(/method:\s*['"](POST|PUT|DELETE)/);
    }
    const ev = fs.readFileSync(path.join(dir, '../shared/twinEvidence.js'), 'utf8');
    expect([...ev.matchAll(/[^\w.]api\.(\w+)\(/g)].map((m) => m[1]).sort()).toEqual(['anomalyState', 'invState', 'predState']);
  });
});
