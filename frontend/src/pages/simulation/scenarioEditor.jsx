// Scenario Studio editor (Simulation Engine V2): pick an engine and a template, edit initial conditions, the stage timeline, the fault list, the link and
// the seed, then save, duplicate, delete, import, export or load the scenario into the live run. This is the one way a run is started from the UI.
// Everything is simulation only: the routes are /simulation/scenarios*, nothing reaches /device/* or a serial port.
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Layers, Plus, Trash2, ArrowUp, ArrowDown, Upload, Download, Copy, Save, PlayCircle } from 'lucide-react';
import { Card, Empty, Pill, ProvBadge, ConfirmButton, canControl } from '../../components/components.jsx';
import { api } from '../../shared/api.js';
import { downloadJson, downloadText } from '../../shared/download.js';
import { canCall, SimError } from './simUi.jsx';
import { ENGINES, COMMANDS, MOUNTS, SENSOR_LABEL, blankScenario, normalizeScenario, normalizeEngine, splitScenarios, validateScenario, scenarioBody, isSensorFault, FIRMWARE_RAMP_PCT_PER_S } from './engineModel.js';

const setIn = (obj, path, value) => {
  const [k, ...rest] = path;
  if (Array.isArray(obj)) { const c = obj.slice(); c[k] = rest.length ? setIn(obj[k], rest, value) : value; return c; }
  return { ...obj, [k]: rest.length ? setIn(obj[k] ?? {}, rest, value) : value };
};
const numOrBlank = (v) => (v === '' ? '' : Number(v));
const val = (v) => (v === null || v === undefined ? '' : v);

/** Reads a picked file as text (FileReader: available wherever File is). */
const readFile = (file) => new Promise((resolve, reject) => {
  const r = new FileReader(); r.onload = () => resolve(String(r.result)); r.onerror = () => reject(new Error('The file could not be read.')); r.readAsText(file);
});

/** A labelled input bound to a path of the draft. A top-level component (not defined inside the editor) so typing never remounts the input. */
function Field({ fx, label, path, type = 'number', step = 'any', min, max, optional, children, hint }) {
  const { draft, errAt, upd, off } = fx;
  const v = path.reduce((o, k) => (o == null ? o : o[k]), draft);
  const e = errAt(path.join('.'));
  return (
    <label>{label}
      {children || <input type={type} step={step} min={min} max={max} value={val(v)} aria-invalid={e.length > 0} placeholder={optional ? 'none' : undefined}
        onChange={(ev) => upd(path, type === 'number' ? numOrBlank(ev.target.value) : ev.target.value)} disabled={off} />}
      {hint && <small className="tq-muted">{hint}</small>}
      {e.map((m) => <small key={m} className="tq-scn-err">{m}</small>)}
    </label>);
}

export function ScenarioEditor({ role, actions, stale, busy: appBusy, onLoaded }) {
  const ctl = canControl(role);
  const [list, setList] = useState({ templates: [], saved: [] });
  const [engine, setEngine] = useState(() => normalizeEngine(null));
  const [draft, setDraft] = useState(() => blankScenario());
  const [selId, setSelId] = useState('');
  const [dirty, setDirty] = useState(false);
  const [msg, setMsg] = useState(null);
  const [err, setErr] = useState(null);
  const [work, setWork] = useState(false);
  const fileRef = useRef(null);
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);   // StrictMode mounts twice: set it again on every mount

  const reload = useCallback(async () => {
    if (!canCall()) return;
    try { setList(splitScenarios(await api.simScenarios())); } catch (e) { if (alive.current) setErr(e); }
  }, []);
  useEffect(() => {
    reload();
    if (canCall()) api.simEngine().then((r) => { if (alive.current) setEngine(normalizeEngine(r)); }).catch(() => { /* the fallback catalogue stays */ });
  }, [reload]);

  const isTemplate = list.templates.some((t) => t.id === selId);
  const errors = useMemo(() => validateScenario(draft, { faultKinds: engine.faultKinds, sensors: engine.sensorIds }), [draft, engine]);
  const errAt = (path) => errors.filter((x) => x.path === path || x.path.startsWith(`${path}.`)).map((x) => x.msg);
  const upd = (path, value) => { setDraft((d) => setIn(d, path, value)); setDirty(true); setMsg(null); };
  const off = !ctl || work || appBusy || stale;

  const pick = (id) => {
    setErr(null); setMsg(null);
    if (!id) { setSelId(''); setDraft(blankScenario()); setDirty(false); return; }
    const found = [...list.templates, ...list.saved].find((x) => x.id === id);
    if (!found) return;
    setSelId(id); setDraft(normalizeScenario(found)); setDirty(false);
  };

  const guard = async (fn) => {
    setWork(true); setErr(null); setMsg(null);
    try { return await fn(); } catch (e) { setErr(e); return undefined; } finally { if (alive.current) setWork(false); }
  };
  const idOf = (res) => (res?.scenario?.id || res?.id || '');
  /** Saves the draft. A template is never overwritten: saving an edited template creates a saved scenario that remembers its template. */
  const save = () => guard(async () => {
    const body = scenarioBody(draft);
    if (isTemplate) { delete body.id; body.template = selId; }
    const res = await api.simScenarioSave(body);
    const sc = normalizeScenario(res?.scenario || res);
    const id = idOf(res) || sc.id;
    await reload();
    if (!alive.current) return id;
    setSelId(id); setDraft(id ? { ...sc, id } : { ...draft }); setDirty(false); setMsg(`Saved "${sc.name}".`);
    return id;
  });
  const duplicate = () => guard(async () => {
    const res = await api.simScenarioDuplicate(selId);
    await reload();
    const sc = normalizeScenario(res?.scenario || res);
    if (idOf(res)) { setSelId(idOf(res)); setDraft(sc); setDirty(false); }
    setMsg(`Copied to "${sc.name}".`);
  });
  const remove = () => guard(async () => { await api.simScenarioDelete(selId); await reload(); setSelId(''); setDraft(blankScenario()); setDirty(false); setMsg('Deleted.'); });
  const importFile = (file) => guard(async () => {
    let parsed;
    try { parsed = JSON.parse(await readFile(file)); } catch { throw new Error('That file is not valid JSON, so nothing was imported.'); }
    const res = await api.simScenarioImport(parsed);
    await reload();
    const sc = normalizeScenario(res?.scenario || res || parsed);
    setSelId(idOf(res)); setDraft(sc); setDirty(false); setMsg(`Imported "${sc.name}".`);
  });
  /** A saved, unchanged scenario is exported by the backend byte for byte; anything else is exported as it is in the editor. */
  const exportIt = () => guard(async () => {
    const fileName = `${(draft.id || draft.name || 'scenario').replace(/[^A-Za-z0-9_.-]+/g, '_')}.json`;
    if (selId && !dirty) downloadText(fileName, await api.simScenarioExport(selId), 'application/json');
    else downloadJson(fileName, scenarioBody(draft));
    setMsg(`Exported ${fileName}.`);
  });
  const loadRun = () => guard(async () => {
    let id = selId;
    if (!id || dirty) { id = await (async () => { const body = scenarioBody(draft); if (isTemplate) { delete body.id; body.template = selId; } const res = await api.simScenarioSave(body); await reload(); return idOf(res); })(); }
    if (!id) throw new Error('The backend did not return an id for the saved scenario.');
    const ok = await actions.loadScenario(id);
    if (ok) { setSelId(id); setDirty(false); setMsg('Loaded into the live run. The clock waits paused at t = 0 s: press Run.'); onLoaded?.(id); }
  });

  const fx = { draft, errAt, upd, off };

  const move = (k, dir) => { const a = draft.stages.slice(); const j = k + dir; if (j < 0 || j >= a.length) return; [a[k], a[j]] = [a[j], a[k]]; upd(['stages'], a); };
  const sortStages = () => upd(['stages'], draft.stages.slice().sort((a, b) => Number(a.at_s) - Number(b.at_s)));
  const setStage = (k, key, v) => {
    const st = { ...draft.stages[k] };
    if (v === '' || v === null) delete st[key]; else st[key] = v;
    upd(['stages', k], st);
  };
  const setCommand = (k, c) => {
    const st = { at_s: draft.stages[k].at_s };
    for (const e of ['load_torque_nm', 'ambient_c', 'supply_v', 'noise_scale']) if (draft.stages[k][e] !== undefined) st[e] = draft.stages[k][e];
    if (c) st.command = c;
    if (c === 'START' || c === 'SET_PWM') st.duty_pct = 20;
    if (c === 'SET_SPEED') st.rpm = 1500;
    if (c === 'SET_RAMP') { st.ramp_up = FIRMWARE_RAMP_PCT_PER_S; st.ramp_down = FIRMWARE_RAMP_PCT_PER_S; }
    upd(['stages', k], st);
  };
  const addStage = () => { const last = draft.stages.reduce((m, s) => Math.max(m, Number(s.at_s) || 0), 0); upd(['stages'], [...draft.stages, { at_s: Math.min(last + 30, Number(draft.duration_s) || last + 30), command: 'STOP' }]); };
  const addFault = () => upd(['faults'], [...draft.faults, { kind: engine.faultKinds[0], severity: 0.5, start_s: 60, ramp_s: 0 }]);
  const setFault = (k, key, v) => {
    const f = { ...draft.faults[k] };
    if (v === '' || v === null) delete f[key]; else f[key] = v;
    if (key === 'kind' && !isSensorFault(v)) delete f.sensor;
    upd(['faults', k], f);
  };

  const groups = [['Templates', list.templates], ['Saved scenarios', list.saved]];
  const loadLabel = !selId || dirty ? 'Save and load into live run' : 'Load into live run';

  return (
    <Card title="Scenario editor" id="scn-editor-h" icon={Layers} testid="scn-editor" right={<ProvBadge kind="SIMULATED" />}
      sub="Pick a template or start blank, edit it, then load it into the live run. Nothing starts until you press Run.">
      {!ctl && <p className="tq-callout info" role="note">Your role ({role}) can view and export scenarios, but not change them or start a run.</p>}
      <div className="tq-sx-grid is-head">
        <label>Template or saved scenario
          <select aria-label="Scenario template" value={selId} onChange={(e) => pick(e.target.value)} disabled={off} data-testid="scn-template">
            <option value="">New blank scenario</option>
            {groups.map(([g, items]) => items.length > 0 && (
              <optgroup key={g} label={`${g} (${items.length})`}>{items.map((x) => <option key={x.id} value={x.id}>{x.name || String(x.id).replace(/_/g, ' ')}</option>)}</optgroup>))}
          </select></label>
        <Field fx={fx} label="Scenario name" path={['name']} type="text" />
        <Field fx={fx} label="Physics engine" path={['engine']}>
          <select aria-label="Physics engine" value={draft.engine} onChange={(e) => upd(['engine'], e.target.value)} disabled={off} data-testid="scn-engine">
            {ENGINES.map(([k, name]) => <option key={k} value={k}>{name}</option>)}
          </select>
        </Field>
        <Field fx={fx} label="Seed" path={['seed']} step="1" min="0" hint="the same seed and scenario reproduce the same run" />
        <Field fx={fx} label="Duration (s)" path={['duration_s']} step="1" min="1" />
      </div>
      <p className="tq-small tq-muted">{(ENGINES.find((e) => e[0] === draft.engine) || [])[2]}{isTemplate ? ' This is a built-in template: saving your edits creates a copy; the template itself is never changed.' : ''}</p>
      <label className="tq-mt">Description<input type="text" aria-label="Scenario description" value={val(draft.description)} onChange={(e) => upd(['description'], e.target.value)} disabled={off} /></label>

      <fieldset className="tq-fieldset tq-mt"><legend>Initial conditions</legend>
        <div className="tq-sx-grid">
          <Field fx={fx} label="Supply voltage (V)" path={['initial', 'supply_v']} step="0.1" />
          <Field fx={fx} label="Ambient (°C)" path={['initial', 'ambient_c']} step="0.5" />
          <Field fx={fx} label="Load torque (N·m)" path={['initial', 'load_torque_nm']} step="0.01" min="0" />
          <Field fx={fx} label="Noise scale (×)" path={['initial', 'noise_scale']} step="0.1" min="0" />
          <Field fx={fx} label="Mounting" path={['initial', 'mount']}>
            <select aria-label="Accelerometer mounting" value={val(draft.initial.mount)} onChange={(e) => upd(['initial', 'mount'], e.target.value)} disabled={off}>
              {[...new Set([...MOUNTS, draft.initial.mount].filter(Boolean))].map((m) => <option key={m} value={m}>{m.replace('_', ' ')}</option>)}</select>
          </Field>
          <Field fx={fx} label="Ramp limit (%/s)" path={['initial', 'ramp_pct_per_s']} step="1" min="0.1" />
        </div>
      </fieldset>

      <fieldset className="tq-fieldset tq-mt" data-testid="scn-stages"><legend>Stage timeline</legend>
        {!draft.stages.length && <Empty>No stages: the motor stays off for the whole scenario. Add a stage to command it.</Empty>}
        {draft.stages.map((st, k) => (
          <div className="tq-sx-stage" key={k} data-testid={`stage-${k}`}>
            <header><strong>Stage {k + 1}</strong>
              <span className="tq-sx-actions">
                <button type="button" className="tq-btn tq-btn-sm" aria-label={`Move stage ${k + 1} up`} onClick={() => move(k, -1)} disabled={off || k === 0}><ArrowUp size={13} aria-hidden="true" /></button>
                <button type="button" className="tq-btn tq-btn-sm" aria-label={`Move stage ${k + 1} down`} onClick={() => move(k, 1)} disabled={off || k === draft.stages.length - 1}><ArrowDown size={13} aria-hidden="true" /></button>
                <button type="button" className="tq-btn tq-btn-sm tq-ghost" aria-label={`Remove stage ${k + 1}`} onClick={() => upd(['stages'], draft.stages.filter((_, j) => j !== k))} disabled={off}><Trash2 size={13} aria-hidden="true" /></button>
              </span></header>
            <div className="tq-sx-grid">
              <Field fx={fx} label="At (s)" path={['stages', k, 'at_s']} step="1" min="0" />
              <label>Command
                <select aria-label={`Stage ${k + 1} command`} value={st.command || ''} onChange={(e) => setCommand(k, e.target.value)} disabled={off}>
                  <option value="">no command (conditions only)</option>{COMMANDS.map((c) => <option key={c} value={c}>{c}</option>)}</select></label>
              {(st.command === 'START' || st.command === 'SET_PWM') && <Field fx={fx} label="Duty (%)" path={['stages', k, 'duty_pct']} step="1" min="0" />}
              {st.command === 'SET_SPEED' && <Field fx={fx} label="Speed (rpm)" path={['stages', k, 'rpm']} step="10" min="1" />}
              {st.command === 'SET_RAMP' && <><Field fx={fx} label="Ramp up (%/s)" path={['stages', k, 'ramp_up']} step="1" /><Field fx={fx} label="Ramp down (%/s)" path={['stages', k, 'ramp_down']} step="1" /></>}
              {[['load_torque_nm', 'Set load (N·m)'], ['ambient_c', 'Set ambient (°C)'], ['supply_v', 'Set supply (V)'], ['noise_scale', 'Set noise (×)']].map(([key, label]) => (
                <label key={key}>{label}<input type="number" step="any" placeholder="unchanged" aria-label={`Stage ${k + 1} ${label}`} value={val(st[key])}
                  onChange={(e) => setStage(k, key, e.target.value === '' ? '' : Number(e.target.value))} disabled={off} /></label>))}
            </div>
            {errAt(`stages.${k}`).map((m) => <small key={m} className="tq-scn-err">{m}</small>)}
          </div>))}
        <div className="tq-sx-actions">
          <button type="button" className="tq-btn tq-btn-sm" onClick={addStage} disabled={off}><Plus size={13} aria-hidden="true" /> Add stage</button>
          <button type="button" className="tq-btn tq-btn-sm" onClick={sortStages} disabled={off || draft.stages.length < 2}>Sort by time</button>
        </div>
      </fieldset>

      <fieldset className="tq-fieldset tq-mt" data-testid="scn-faults"><legend>Faults</legend>
        {!draft.faults.length && <p className="tq-small tq-muted">No faults: a healthy motor.</p>}
        {draft.faults.map((f, k) => (
          <div className="tq-sx-stage" key={k} data-testid={`fault-${k}`}>
            <header><strong>Fault {k + 1}</strong>
              <button type="button" className="tq-btn tq-btn-sm tq-ghost" aria-label={`Remove fault ${k + 1}`} onClick={() => upd(['faults'], draft.faults.filter((_, j) => j !== k))} disabled={off}><Trash2 size={13} aria-hidden="true" /></button></header>
            <div className="tq-sx-grid">
              <label>Kind
                <select aria-label={`Fault ${k + 1} kind`} value={f.kind || ''} onChange={(e) => setFault(k, 'kind', e.target.value)} disabled={off}>
                  {!engine.faultKinds.includes(f.kind) && <option value={f.kind || ''}>{f.kind || 'choose a kind'}</option>}
                  {engine.faultKinds.map((x) => <option key={x} value={x}>{x.replace(/_/g, ' ')}</option>)}</select></label>
              {isSensorFault(f.kind) && (
                <label>Sensor
                  <select aria-label={`Fault ${k + 1} sensor`} value={f.sensor || ''} onChange={(e) => setFault(k, 'sensor', e.target.value)} disabled={off}>
                    <option value="">choose a sensor</option>{engine.sensorIds.map((x) => <option key={x} value={x}>{SENSOR_LABEL[x] || x}</option>)}</select></label>)}
              <label>Severity (0 to 1)<input type="number" step="0.05" min="0" max="1" aria-label={`Fault ${k + 1} severity`} value={val(f.severity)} onChange={(e) => setFault(k, 'severity', e.target.value === '' ? '' : Number(e.target.value))} disabled={off} /></label>
              <label>Starts at (s)<input type="number" step="1" min="0" aria-label={`Fault ${k + 1} start`} value={val(f.start_s)} onChange={(e) => setFault(k, 'start_s', e.target.value === '' ? '' : Number(e.target.value))} disabled={off} /></label>
              <label>Lasts (s)<input type="number" step="1" min="0" placeholder="until removed" aria-label={`Fault ${k + 1} duration`} value={val(f.duration_s)} onChange={(e) => setFault(k, 'duration_s', e.target.value === '' ? '' : Number(e.target.value))} disabled={off} /></label>
              <label>Rises over (s)<input type="number" step="1" min="0" placeholder="at once" aria-label={`Fault ${k + 1} ramp`} value={val(f.ramp_s)} onChange={(e) => setFault(k, 'ramp_s', e.target.value === '' ? '' : Number(e.target.value))} disabled={off} /></label>
              <label>Intermittent period (s)<input type="number" step="1" min="0" placeholder="continuous" aria-label={`Fault ${k + 1} intermittent period`} value={val(f.intermittent_period_s)} onChange={(e) => setFault(k, 'intermittent_period_s', e.target.value === '' ? '' : Number(e.target.value))} disabled={off} /></label>
              {f.intermittent_period_s !== undefined && f.intermittent_period_s !== '' && (
                <label>Intermittent duty (0 to 1)<input type="number" step="0.05" min="0" max="1" aria-label={`Fault ${k + 1} intermittent duty`} value={val(f.intermittent_duty ?? 0.5)} onChange={(e) => setFault(k, 'intermittent_duty', e.target.value === '' ? '' : Number(e.target.value))} disabled={off} /></label>)}
            </div>
            {errAt(`faults.${k}`).map((m) => <small key={m} className="tq-scn-err">{m}</small>)}
          </div>))}
        <button type="button" className="tq-btn tq-btn-sm" onClick={addFault} disabled={off}><Plus size={13} aria-hidden="true" /> Add fault</button>
      </fieldset>

      <fieldset className="tq-fieldset tq-mt"><legend>Communication link</legend>
        <div className="tq-sx-grid">
          <Field fx={fx} label="Latency (s)" path={['comms', 'latency_s']} step="0.1" min="0" hint="telemetry delivered this late" />
          <Field fx={fx} label="Packet loss (0 to 1)" path={['comms', 'loss_rate']} step="0.05" min="0" max="1" hint="share of windows and acks lost" />
        </div>
      </fieldset>

      {errors.length > 0 && (
        <div className="tq-callout warn tq-mt" role="alert" data-testid="scn-validation">
          <strong>Fix before saving or loading:</strong>
          <ul>{errors.map((x) => <li key={`${x.path}-${x.msg}`}>{x.msg}</li>)}</ul>
        </div>)}

      <div className="tq-sx-actions tq-mt" role="group" aria-label="Scenario actions">
        <button type="button" className="tq-btn tq-primary" onClick={loadRun} disabled={off || errors.length > 0 || !actions?.loadScenario} data-testid="scn-load"><PlayCircle size={14} aria-hidden="true" /> {loadLabel}</button>
        <button type="button" className="tq-btn" onClick={save} disabled={off || errors.length > 0} data-testid="scn-save"><Save size={14} aria-hidden="true" /> {isTemplate ? 'Save as a copy' : 'Save'}</button>
        <button type="button" className="tq-btn" onClick={duplicate} disabled={off || !selId || dirty} title={!selId ? 'Save the scenario first' : dirty ? 'Save your edits first' : undefined}><Copy size={14} aria-hidden="true" /> Duplicate</button>
        <button type="button" className="tq-btn" onClick={exportIt} disabled={work || errors.length > 0} data-testid="scn-export"><Download size={14} aria-hidden="true" /> Export JSON</button>
        <button type="button" className="tq-btn" onClick={() => fileRef.current?.click()} disabled={off}><Upload size={14} aria-hidden="true" /> Import JSON</button>
        <input ref={fileRef} type="file" accept="application/json,.json" aria-label="Import scenario file" data-testid="scn-import" hidden onChange={(e) => { const f = e.target.files?.[0]; e.target.value = ''; if (f) importFile(f); }} />
        {selId && !isTemplate && ctl && <ConfirmButton onConfirm={remove} confirmLabel="Confirm delete" disabled={off} className="tq-btn tq-danger" icon={Trash2}>Delete</ConfirmButton>}
        {dirty && <Pill tone="wait">unsaved edits</Pill>}
      </div>
      {msg && <p className="tq-small tq-mt" role="status" data-testid="scn-msg">{msg}</p>}
      <SimError error={err} what="Changing scenarios" />
    </Card>
  );
}
