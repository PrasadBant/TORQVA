// Digital Twin workspace: the 3D rig model (or the 2D schematic), its markers, a Component Info panel and the key readings. Presentation only.
// It receives an already-mapped `model` (built by simulation/twin.jsx from the simulator API or by physical/twin.jsx from the device stream) and never
// fetches, computes a reading or sends a command. A reading it is not given is shown as unavailable, never as zero.
//
// model = {
//   source: 'SIMULATION' | 'PHYSICAL', loading,
//   sourceTag: 'SIMULATED' | 'PHYSICAL' | 'STALE' | 'UNKNOWN',   what the shown values are, in words (never inferred here)
//   state: { tone, label, detail },        operating state as reported (motor / simulation)
//   clock: { tone, label } | null,         simulation advancing or paused (simulation only)
//   connection: { tone, label },           backend / device connection
//   freshness: 'live' | 'stale' | 'none',  whether the shown values are current, last-received, or absent
//   updated: string,                       when the shown values were observed
//   motion: { spinning, rpm, note },       spinning only when the source reports a valid, current, non-zero speed
//   parts: [{ id, name, short, part, iface, tone?, readings: [Reading], notes: [string] }],
//   alerts: [{ part, tone, kind: 'observation' | 'trip' | 'truth', label, detail }]   evidence that names a component; never inferred here
//   hypotheses: [{ part, fault, p, label, where, incident }]  TORQVA's own C1 ranking, listed on the part where the simulator models that fault
//   links: { [partId]: [view, label] },    the page with the details of a component (a real route of the shell)
//   kpis: [[partId, readingKey]], findings: [{ tone, label, detail, go: [view, text] }], facts: [[label, value]],
// }
// Reading = { key, label, unit, digits, value: number | null, status: 'ok' | 'stale' | 'invalid' | 'unavailable', prov, note, observed, trend }
import React, { Suspense, lazy, useCallback, useEffect, useMemo, useState } from 'react';
import { Box, Compass, Crosshair, GraduationCap, ListOrdered, Maximize2, X, ChevronRight, Info, AlertTriangle, Brain, Cpu, Layers } from 'lucide-react';
import { AlertPanel, Card, Empty, Pill, ProvBadge, PageHead, SourceTag, LinkButton, Disclosure, fmt, title } from '../components/components.jsx';
import { MotorModel } from './twinModel.jsx';
import { COMPONENT, KIND_LABEL, STRUCTURE_IDS, SPIN_SCALE, PINS } from './twinParts.js';
import PartCard from './twin3d/PartCard.jsx';
import { ComponentSearch, ComponentTree, GuideCard } from './twinExplorer.jsx';
import { initialView, isWhole, leaveTour, reveal, stepOf, toStep, wholeModel } from './twinExplore.js';
import { readQuality } from './twin3d/presets.js';
import { AskCopilot } from './copilot/Copilot.jsx';
import { api } from './api.js';
import { webgl2Available } from './twin3d/support.js';
import { RpmAlarmBanner } from '../safety/alarmContext.jsx';
import ReplayBar, { useReplay } from './twinReplayBar.jsx';
import { replaySnap, replayModel } from './twinReplay.js';
import { useEvidence } from './twinEvidence.js';
import EdgeNeuralSection from './twinEdge.jsx';

const TwinViewport = lazy(() => import('./twin3d/viewport.jsx'));

const TONE = { ok: 'ok', stale: 'warn', invalid: 'crit', unavailable: 'off' };
const RANK = { ok: 0, unavailable: 1, stale: 2, invalid: 3 };
const STATUS_TEXT = { ok: null, stale: 'STALE', invalid: 'INVALID', unavailable: 'UNAVAILABLE' };
const ALERT_KIND = { observation: 'Observation', trip: 'Stop reported by the source', truth: 'Scenario ground truth (simulation)', measured: 'Measured abnormality (observed at this sensor)', predicted: 'Predicted risk (forecast, not a failure)',
  suspected: 'Suspected cause (hypothesis)', supported: 'Supported hypothesis (not confirmed)', confirmed: 'Confirmed finding (investigation record)', contradicted: 'Contradicted hypothesis' };
const ALERT_RANK = { info: 0, sim: 0, warn: 1, crit: 2, stop: 3 };

// Next to a shown number: VALID (simulator, whose SIM badge already gives the origin) or LIVE (device), or STALE. Missing values say so in place of the number.
export const statusText = (r, source) => (r.status === 'ok' ? (source === 'REPLAY' ? 'RECORDED' : source === 'SIMULATION' ? 'VALID' : 'LIVE') : STATUS_TEXT[r.status]);
const srcOf = (m) => (m.replay ? 'REPLAY' : m.source);
/** A reading is shown as a number only when it is present and finite; stale values stay visible but are marked stale. */
export const hasValue = (r) => !!r && (r.status === 'ok' || r.status === 'stale') && typeof r.value === 'number' && Number.isFinite(r.value);
export const shown = (r) => (hasValue(r) ? `${fmt(r.value, r.digits)}${r.unit ? ` ${r.unit}` : ''}` : (r ? STATUS_TEXT[r.status] || 'UNAVAILABLE' : 'UNAVAILABLE'));

/** A part's tone is its worst reading, unless the mapping gives one (e.g. the controller has a connection, not a reading). */
export function partTone(p) {
  if (p.tone) return p.tone;
  const rs = p.readings || [];
  if (!rs.length) return 'off';
  const effective = rs.filter((r) => !r.optional || r.status === 'ok');
  const target = effective.length ? effective : rs;
  const worst = target.reduce((a, r) => (RANK[r.status] > RANK[a.status] ? r : a), target[0]);
  return TONE[worst.status] || 'off';
}
const toneWord = (tone, source) => (tone === 'ok' ? (source === 'SIMULATION' ? 'simulated readings available' : source === 'REPLAY' ? 'recorded readings' : 'live readings') : tone === 'warn' ? 'readings stale' : tone === 'crit' ? 'invalid reading' : 'no current reading');

/** Everything the viewport draws per component: sensor parts from the model, mechanical / power parts from the static metadata (no reading). */
export function twinItems(model) {
  const alerts = model.alerts || [];
  const worst = (id) => alerts.filter((a) => a.part === id).reduce((w, a) => (w && ALERT_RANK[w] >= ALERT_RANK[a.tone] ? w : a.tone), null);
  const sensors = model.parts.map((p) => {
    const rs = p.readings || [];
    const lead = rs.find((r) => hasValue(r)) || rs[0];
    const ok = hasValue(lead);
    // the 3D status layer and the callout tag follow the same rule as the part's tone (its worst non-optional reading), so the layer colour, dot and chip never disagree
    const eff = rs.filter((r) => !r.optional || r.status === 'ok');
    const worstR = (eff.length ? eff : rs).reduce((a, r) => (!a || RANK[r.status] > RANK[a.status] ? r : a), null);
    const status = worstR && (worstR.status === 'stale' || worstR.status === 'invalid') ? worstR.status : (lead?.status || 'ok');
    return { id: p.id, name: p.name, short: p.short, part: p.part, tone: partTone(p), value: lead ? shown(lead) : p.summary, summary: lead ? `${lead.label} ${shown(lead)}` : p.summary,
      sensor: true, hasReading: !!lead, prov: ok && !model.replay ? lead.prov : null, tag: ok ? statusText({ ...lead, status: status === 'ok' ? lead.status : status }, srcOf(model)) : null, status, alert: worst(p.id) };
  });
  const structure = STRUCTURE_IDS.filter((id) => !model.parts.some((p) => p.id === id)).map((id) => {
    const c = COMPONENT[id];
    return { id, name: c.name, short: c.name, part: c.part, tone: 'none', value: KIND_LABEL[c.kind], summary: `${c.part} (no sensor of its own)`, sensor: false, alert: worst(id) };
  });
  return [...sensors, ...structure];
}

/** Operating state, data source, connection, simulation clock and the time of the shown values, in one strip. */
function TwinStatusBar({ model }) {
  const { state, clock, connection, updated, source } = model;
  return (
    <div className="tq-tw-status" data-testid="twin-status">
      <div className="tq-tw-status-main">
        <span className={`tq-tw-state-dot tq-${state.tone}`} aria-hidden="true" />
        <div>
          <span className="tq-tw-eyebrow">Operating state</span>
          <strong className="tq-tw-state" data-testid="twin-state">{state.label}</strong>
          {state.detail && <span className="tq-tw-state-detail">{state.detail}</span>}
        </div>
      </div>
      <dl className="tq-tw-status-facts">
        <div><dt>Data</dt><dd><SourceTag kind={model.sourceTag || 'UNKNOWN'} /></dd></div>
        <div><dt>Source</dt><dd>{source === 'SIMULATION' ? 'Software simulator' : 'Physical device'}</dd></div>
        <div><dt>Connection</dt><dd><Pill tone={connection.tone}>{connection.label}</Pill></dd></div>
        {clock && <div><dt>Simulation</dt><dd><Pill tone={clock.tone}>{clock.label}</Pill></dd></div>}
        <div><dt>Last update</dt><dd className="tq-num" data-testid="twin-updated">{updated}</dd></div>
      </dl>
    </div>
  );
}

function Kpis({ model, onSelect, selected }) {
  const find = (pid, key) => (model.parts.find((p) => p.id === pid)?.readings || []).find((r) => r.key === key);
  return (
    <div className="tq-tw-kpis" data-testid="twin-kpis" role="group" aria-label="Key readings">
      {model.kpis.map(([pid, key]) => {
        const r = find(pid, key);
        if (!r) return null;
        const ok = hasValue(r);
        return (
          <button type="button" key={`${pid}-${key}`} className={`tq-tw-kpi${selected === pid ? ' is-sel' : ''}${ok ? '' : ' is-na'}`} onClick={() => onSelect(selected === pid ? null : pid)}
            data-testid={`twin-kpi-${key}`} aria-pressed={selected === pid}>
            <span className="tq-tw-kpi-label" title={r.label} style={{ whiteSpace: 'normal', overflow: 'visible', textOverflow: 'clip', overflowWrap: 'anywhere' }}>{r.label}</span>
            <span className="tq-tw-kpi-value tq-num">{ok ? fmt(r.value, r.digits) : STATUS_TEXT[r.status]}{ok && r.unit && <small>{r.unit}</small>}</span>
            <span className="tq-tw-kpi-meta">{ok ? <><ProvBadge kind={r.prov} /><span className={`tq-tw-tag tq-tw-tag-${r.status}`}>{statusText(r, srcOf(model))}</span></> : <span className="tq-tw-kpi-why">{r.status === 'invalid' ? 'sensor fault' : 'no reading'}</span>}</span>
          </button>
        );
      })}
    </div>
  );
}

function ReadingRow({ r, source }) {
  const ok = hasValue(r);
  return (
    <div className="tq-tw-reading" data-testid={`twin-reading-${r.key}`}>
      <div className="tq-tw-reading-head">
        <span>{r.label}</span>
        {ok && <span className="tq-tw-reading-tags"><ProvBadge kind={r.prov} /><span className={`tq-tw-tag tq-tw-tag-${r.status}`}>{statusText(r, source)}</span></span>}
      </div>
      <div className={`tq-tw-reading-value tq-num${ok ? '' : ' is-na'}`}>{ok ? fmt(r.value, r.digits) : STATUS_TEXT[r.status]}{ok && r.unit && <small>{r.unit}</small>}</div>
      <div className="tq-tw-reading-foot">
        <span>{r.observed}</span>
      </div>
      {r.note && <p className="tq-tw-note">{r.note}</p>}
    </div>
  );
}

function Evidence({ alerts }) {
  if (!alerts.length) return null;
  return (
    <ul className="tq-tw-evidence" data-testid="twin-evidence">
      {alerts.map((a) => (
        <li key={`${a.kind}-${a.label}`} className={`tq-tw-tone-${a.tone}`}>
          <AlertTriangle size={14} aria-hidden="true" />
          <div><span className="tq-tw-eyebrow">{ALERT_KIND[a.kind] || a.kind}</span><strong>{a.label}</strong><span className="tq-muted">{a.detail}</span></div>
        </li>
      ))}
    </ul>
  );
}

/** TORQVA's own C1 hypotheses about faults the simulator models on this part. A ranking, never ground truth and never drawn on the model. */
function Hypotheses({ items, go }) {
  if (!items.length) return null;
  return (
    <ul className="tq-tw-evidence tq-tw-hyps" data-testid="twin-hypotheses">
      {items.map((h) => (
        <li key={h.fault} className="tq-tw-tone-info">
          <Brain size={14} aria-hidden="true" />
          <div>
            <span className="tq-tw-eyebrow">Fault hypothesis · TORQVA diagnosis</span>
            <strong>{title(h.fault)} <span className="tq-num">{fmt(h.p * 100, 0)}%</span> <span className="tq-muted">({h.label || 'unlabelled'})</span></strong>
            <span className="tq-muted">Incident {h.incident}. The simulator models {title(h.fault)} as {h.where}, on this part. This is the AI&apos;s ranking from simulated evidence, not the scenario ground truth.</span>
          </div>
        </li>
      ))}
      {go && <li className="tq-tw-hyps-link"><LinkButton onClick={() => go('diagnostics')}>Full ranking in Anomaly Detection</LinkButton></li>}
    </ul>
  );
}

/** Evidence the app links to this component (observations, trips, scenario ground truth, mapped C1 hypotheses), or a plain statement that there is none. */
function EvidenceSection({ id, model, go }) {
  const alerts = (model.alerts || []).filter((a) => a.part === id);
  const hyps = (model.hypotheses || []).filter((h) => h.part === id);
  return (
    <section className="tq-tw-sec" aria-labelledby={`tw-ev-${id}`}>
      <h4 id={`tw-ev-${id}`}>Diagnostic evidence</h4>
      {!alerts.length && !hyps.length
        ? <p className="tq-tw-hint tq-muted" data-testid="twin-no-evidence">No evidence names this component. That says nothing about its health: the twin only lists what the source attributes to a part.</p>
        : <><Evidence alerts={alerts} /><Hypotheses items={hyps} go={go} /></>}
    </section>
  );
}

/** GPIO assignments of this component from the firmware pin map (pinmap.h). The wiring of the real rig is not verified. */
function Pins({ id }) {
  const pins = id === 'controller' ? Object.values(PINS).flat() : (PINS[id] || []);
  if (!pins.length) return null;
  return (
    <section className="tq-tw-sec" aria-labelledby={`tw-pins-${id}`}>
      <h4 id={`tw-pins-${id}`}>Pin connections (ESP32-S3)</h4>
      <table className="tq-table tq-tw-pins" data-testid="twin-pins"><caption className="tq-sr">Pin connections</caption>
        <thead><tr><th scope="col">Signal</th><th scope="col">GPIO</th><th scope="col">Interface</th></tr></thead>
        <tbody>{pins.map(([n, g, t]) => <tr key={n}><td>{n}</td><td className="tq-num">{g}</td><td className="tq-muted">{t}</td></tr>)}</tbody>
      </table>
      <p className="tq-tw-hint tq-muted">From the firmware pin map. The cable routing drawn in the model is representative; the real wiring is not verified here.</p>
    </section>
  );
}

/** The device-computed vibration spectrum (RMS per frequency bin, mg) and the shaft-order amplitudes, exactly as reported. */
function VibrationExtras({ part }) {
  const sp = part.spectrum, od = part.orders;
  if (!sp && !od) return null;
  const bins = sp?.rms_mg || [];
  const peak = Math.max(1e-9, ...bins.filter(Number.isFinite));
  return (
    <section className="tq-tw-sec" aria-labelledby="tw-spec" data-testid="twin-spectrum">
      <h4 id="tw-spec">Vibration spectrum</h4>
      {bins.length > 0 && <>
        <svg viewBox={`0 0 ${bins.length * 4} 60`} className="tq-tw-spec" role="img" aria-label={`Vibration spectrum, ${bins.length} bins from ${sp.first_hz} Hz in steps of ${sp.step_hz} Hz, peak ${peak.toFixed(1)} mg`} preserveAspectRatio="none">
          {bins.map((v, i) => Number.isFinite(v) && <rect key={i} x={i * 4} y={60 - (v / peak) * 56} width="3" height={(v / peak) * 56} className="tq-tw-spec-bar" />)}
        </svg>
        <p className="tq-tw-hint tq-muted">{fmt(sp.first_hz, 0)}–{fmt(sp.first_hz + sp.step_hz * (bins.length - 1), 0)} Hz, device-computed. Peak bin {fmt(peak, 1)} mg RMS.</p></>}
      {od && <ul className="tq-tw-notes">{[['1×', od.o1], ['2×', od.o2], ['3×', od.o3]].map(([k, v]) => <li key={k}><Info size={13} aria-hidden="true" />Shaft order {k}: {Number.isFinite(v) ? `${fmt(v, 4)} g` : 'unavailable'}</li>)}</ul>}
    </section>
  );
}

/** Read-only questions to the existing Copilot about the selected component (no model request is made until the user asks). */
function CopilotAsk({ id, name, part, lines, role }) {
  const sel = { kind: 'twin_component', id, label: name, summary: lines.join('; ').slice(0, 480), detail: `${part}. ${role || ''}`.slice(0, 480), source: 'Digital Twin' };
  return (
    <div className="tq-tw-ask">
      <AskCopilot selection={sel} question={`Explain the ${name} shown in the Digital Twin`} label="Ask Copilot" testid="twin-ask" />
      <AskCopilot selection={sel} question={`Explain the ${name} for a judge`} label="Explain for a judge" testid="twin-ask-judge" />
    </div>
  );
}

// a backend sentence may carry a code such as REQUEST_MORE_DATA: it is read out in words, the full original stays in the title
const readable = (s) => String(s).replace(/\b[A-Z]{2,}(?:_[A-Z0-9]+)+\b/g, (m) => m.toLowerCase().replace(/_/g, ' '));
const FINDING_TONE = { ok: 'ok', warn: 'warn', crit: 'crit', info: 'info', off: 'off', stop: 'stop', wait: 'wait' };
/**
 * The eight intelligence pages' own read-only summary (GET /diagnostics/overview, polled slowly): the overall condition and one finding per page, each linking
 * to the page that owns it. The twin attributes none of them to a component: the engines name no component, so nothing is drawn on the model from them.
 */
function IntelligenceCard({ mode, go }) {
  const [ov, setOv] = useState(null);
  const [err, setErr] = useState(null);
  useEffect(() => {
    let dead = false, timer;
    const pull = () => {
      if (typeof document !== 'undefined' && document.hidden) { timer = setTimeout(pull, 20000); return; }
      api.dgOverview(mode).then((r) => { if (!dead) { setOv(r); setErr(null); } }).catch((e) => { if (!dead) setErr(e?.message || 'unavailable'); }).finally(() => { if (!dead) timer = setTimeout(pull, 20000); });
    };
    pull();
    return () => { dead = true; clearTimeout(timer); };
  }, [mode]);
  const cond = ov?.condition;
  return (
    <Card title="Diagnostic intelligence" id="tw-intel" sub="Read-only summary from the eight intelligence pages. Evidence and the full ranking stay on those pages." right={cond ? <Pill tone={FINDING_TONE[cond.tone] || 'info'}>{cond.label}</Pill> : null}>
      {err && !ov ? <Empty>Intelligence summary unavailable ({err}). The twin works without it.</Empty> : !ov ? <Empty loading>Loading the intelligence summary…</Empty> : (
        <ul className="tq-tw-findings" data-testid="twin-intel">
          {cond?.explanation && <li><span className="tq-muted">{cond.explanation}</span></li>}
          {(ov.findings || []).map((f) => (
            <li key={f.key}>
              <Pill tone={FINDING_TONE[f.tone] || 'info'}>{f.label}: {f.headline}</Pill>
              {f.source && <ProvBadge kind={f.source} />}
              {f.detail && <span className="tq-muted" title={f.detail}>{readable(f.detail)}</span>}
              {f.page && go && <button type="button" className="tq-linkbtn" onClick={() => go(f.page)}>Open page<ChevronRight size={13} aria-hidden="true" /></button>}
            </li>
          ))}
          {mode === 'PHYSICAL' && ov.findings?.some((f) => f.source === 'PREDICTED') && <li className="tq-muted">A prediction is a forecast with uncertainty, not a confirmed failure.</li>}
        </ul>
      )}
    </Card>
  );
}

function DetailHead({ eyebrow, name, sub, tone, model, onClose }) {
  return (
    <>
      <header className="tq-tw-detail-head">
        <div>
          <span className="tq-tw-eyebrow">{eyebrow}</span>
          <h3>{name}</h3>
          <span className="tq-tw-iface">{sub}</span>
        </div>
        <button type="button" className="tq-iconbtn" onClick={onClose} aria-label="Back to the full motor view" data-testid="twin-close"><X size={16} aria-hidden="true" /></button>
      </header>
      {tone && <Pill tone={tone}>{toneWord(tone, srcOf(model))}</Pill>}
    </>
  );
}

function DetailFoot({ id, model, go, onClose, trends = false }) {
  const link = model.links?.[id];
  return (
    <div className="tq-tw-detail-foot">
      {link && go && <LinkButton onClick={() => go(link[0])} testid="twin-view-details">View details in {link[1]}</LinkButton>}
      {trends && go && <LinkButton onClick={() => go('live')} testid="twin-to-live">Trends in Live Monitor</LinkButton>}
      <button type="button" className="tq-btn tq-btn-sm tq-tw-back" onClick={onClose}><Maximize2 size={14} aria-hidden="true" />Full motor view</button>
    </div>
  );
}

/** A sensor, the motor driver or the controller: what it is, its readings (value, unit, provenance, freshness, status), notes and linked
 *  evidence. Trends are not repeated here: Live Monitor is their one home. */
function SensorDetail({ part, model, onClose, onSelect, go }) {
  const c = COMPONENT[part.id];
  return (
    <div className="tq-tw-detail" data-testid="twin-detail" aria-live="polite">
      <DetailHead eyebrow={c ? KIND_LABEL[c.kind] : 'Component'} name={part.name} sub={`${part.part} · ${part.iface}`} tone={partTone(part)} model={model} onClose={onClose} />
      <GuideCard id={part.id} parts={model.parts} hasValue={hasValue} shown={shown} onSelect={onSelect} />
      <section className="tq-tw-sec" aria-labelledby={`tw-rd-${part.id}`}>
        <h4 id={`tw-rd-${part.id}`}>{part.readings.length ? 'Readings from this component' : 'Readings'}</h4>
        <div className="tq-tw-readings">
          {part.readings.length ? part.readings.map((r) => <ReadingRow key={r.key} r={r} source={srcOf(model)} />)
            : <Empty>This part reports no reading of its own.</Empty>}
        </div>
        {part.notes?.length > 0 && <ul className="tq-tw-notes">{part.notes.map((n) => <li key={n}><Info size={13} aria-hidden="true" />{n}</li>)}</ul>}
      </section>
      <VibrationExtras part={part} />
      <Pins id={part.id} />
      {part.id === 'mic' && !model.replay && <EdgeNeuralSection mode={model.source} />}
      <EvidenceSection id={part.id} model={model} go={go} />
      <CopilotAsk id={part.id} name={part.name} part={part.part} role={c?.role} lines={part.readings.map((r) => `${r.label} ${shown(r)}`)} />
      <DetailFoot id={part.id} model={model} go={go} onClose={onClose} trends={part.readings.some((r) => r.trend)} />
    </div>
  );
}

/** A mechanical, power or wiring component: identification, the sensors that observe it (with their values) and linked evidence. No reading of its own. */
function StructureDetail({ id, model, onClose, onSelect, go }) {
  const c = COMPONENT[id];
  const related = (c.related || []).map((r) => model.parts.find((p) => p.id === r)).filter(Boolean);
  return (
    <div className="tq-tw-detail" data-testid="twin-detail" aria-live="polite">
      <DetailHead eyebrow={KIND_LABEL[c.kind]} name={c.name} sub={`${c.part} · no sensor of its own`} model={model} onClose={onClose} />
      <GuideCard id={id} parts={model.parts} hasValue={hasValue} shown={shown} onSelect={onSelect} />
      <p className="tq-tw-hint tq-muted">The twin shows no reading for this part and makes no claim about its condition.</p>
      <section className="tq-tw-sec" aria-labelledby={`tw-obs-${id}`}>
        <h4 id={`tw-obs-${id}`}>Sensors observing this component</h4>
        {!related.length ? <p className="tq-tw-hint tq-muted">No sensor of the rig observes this part directly.</p> : (
          <ul className="tq-tw-partlist">
            {related.map((p) => {
              const lead = p.readings[0];
              const ok = hasValue(lead);
              return (
                <li key={p.id}><button type="button" onClick={() => onSelect(p.id)}>
                  <span className={`tq-tw-dot tq-${partTone(p)}`} aria-hidden="true" />
                  <span className="tq-tw-partlist-name"><strong>{p.name}</strong><small>{lead ? lead.label : p.part}</small></span>
                  <span className={`tq-tw-partlist-val tq-num${ok ? '' : ' is-na'}`}>{lead ? shown(lead) : p.summary}</span>
                  {ok && <ProvBadge kind={lead.prov} />}
                  <ChevronRight size={15} aria-hidden="true" />
                </button></li>
              );
            })}
          </ul>
        )}
      </section>
      <Pins id={id} />
      <EvidenceSection id={id} model={model} go={go} />
      <CopilotAsk id={id} name={c.name} part={c.part} role={c.role} lines={['no reading of its own']} />
      <DetailFoot id={id} model={model} go={go} onClose={onClose} />
    </div>
  );
}

function Overview({ model, items, onSelect }) {
  const structure = items.filter((i) => !i.sensor);
  return (
    <div className="tq-tw-detail" data-testid="twin-overview">
      <p className="tq-muted tq-tw-hint">Select a part to see its readings and the evidence linked to it.</p>
      <span className="tq-tw-eyebrow">Sensors and electronics</span>
      <ul className="tq-tw-partlist" aria-label="Sensors and electronics">
        {model.parts.map((p) => {
          const lead = p.readings[0];
          const ok = hasValue(lead);
          return (
            <li key={p.id}>
              <button type="button" onClick={() => onSelect(p.id)} data-testid={`twin-part-${p.id}`}>
                <span className={`tq-tw-dot tq-${partTone(p)}`} aria-hidden="true" />
                <span className="tq-tw-partlist-name"><strong>{p.name}</strong><small>{p.part}</small></span>
                <span className={`tq-tw-partlist-val tq-num${!lead || ok ? '' : ' is-na'}`}>{lead ? shown(lead) : p.summary}</span>
                <ChevronRight size={15} aria-hidden="true" />
              </button>
            </li>
          );
        })}
      </ul>
      <span className="tq-tw-eyebrow tq-mt-xs">Mechanical, power and wiring (no sensor)</span>
      <ul className="tq-tw-partlist" aria-label="Mechanical, power and wiring parts">
        {structure.map((i) => (
          <li key={i.id}>
            <button type="button" onClick={() => onSelect(i.id)} data-testid={`twin-part-${i.id}`}>
              <span className="tq-tw-dot tq-none" aria-hidden="true" />
              <span className="tq-tw-partlist-name"><strong>{i.name}</strong><small>{i.part}</small></span>
              <span className="tq-tw-partlist-val">{i.value}</span>
              <ChevronRight size={15} aria-hidden="true" />
            </button>
          </li>
        ))}
      </ul>
    </div>
  );
}

/** Evidence is only ever attached to a whole component, never to a piece of it, and is labelled that way. */
function PieceDetail({ id, model, onSelect, go }) {
  const c = COMPONENT[id];
  const owners = (c.parent === 'motor' ? ['motor', 'shaft'] : [c.parent]).filter((o) => (model.alerts || []).some((a) => a.part === o) || (model.hypotheses || []).some((h) => h.part === o));
  const names = c.parent === 'motor' ? 'the motor or the shaft' : COMPONENT[c.parent].name.toLowerCase();
  return (
    <PartCard id={id} onSelect={onSelect}
      head={<DetailHead eyebrow={KIND_LABEL[c.kind]} name={c.name} sub={c.part} model={model} onClose={() => onSelect(null)} />}
      guide={<GuideCard id={id} parts={model.parts} hasValue={hasValue} shown={shown} onSelect={onSelect} />}
      evidence={(
        <section className="tq-tw-sec" data-testid="twin-part-evidence">
          <h4>Diagnostic evidence</h4>
          {!owners.length ? <p className="tq-tw-hint tq-muted">No evidence names {names}. That says nothing about the condition of this part.</p>
            : owners.map((o) => (
              <div key={o}>
                <p className="tq-tw-hint tq-muted">Attached to {COMPONENT[o].name.toLowerCase()} as a whole, not to this part.</p>
                <Evidence alerts={(model.alerts || []).filter((a) => a.part === o)} />
                <Hypotheses items={(model.hypotheses || []).filter((h) => h.part === o)} go={go} />
              </div>
            ))}
        </section>
      )} />
  );
}

/** The Component Info panel: search, the component tree (explore mode, or while searching), then the overview list or the details of the selected component. */
function ComponentInfo({ model, items, selected, setSelected, go, view, setView }) {
  const [query, setQuery] = useState('');
  const part = model.parts.find((p) => p.id === selected);
  const pick = (id) => { setSelected(id); if (!view.explore) setQuery(''); };
  const tree = view.explore || query.trim() !== '';
  return (
    <aside className="tq-tw-side" aria-label="Component information" data-testid="twin-info">
      <header className="tq-tw-side-head">
        <h3 id="tw-info-h"><Layers size={16} aria-hidden="true" />{view.explore ? 'Explore components' : 'Component Info'}</h3>
        <ComponentSearch query={query} setQuery={setQuery} />
      </header>
      {tree && <ComponentTree query={query} view={view} setView={setView} selected={selected} onSelect={pick} items={items} />}
      {part ? <SensorDetail part={part} model={model} onClose={() => setSelected(null)} onSelect={setSelected} go={go} />
        : COMPONENT[selected]?.parent ? <PieceDetail id={selected} model={model} onSelect={setSelected} go={go} />
        : selected && COMPONENT[selected] ? <StructureDetail id={selected} model={model} onClose={() => setSelected(null)} onSelect={setSelected} go={go} />
          : view.explore ? <p className="tq-tw-hint tq-muted" data-testid="twin-explore-hint">Click a part of the model, a number or a name in the list. The view moves to it, and what it does is explained here.</p>
            : <Overview model={model} items={items} onSelect={setSelected} />}
    </aside>
  );
}

const LEGEND = [['ok', 'Current reading'], ['warn', 'Stale'], ['crit', 'Invalid'], ['off', 'Unavailable']];

/** Static description of the rig: parts, what they measure and the INTENDED interface (pinmap.h; wiring unverified). */
export const INVENTORY = [
  ['hall', 'A3144 Hall-effect sensor', 'Shaft speed (rpm) from pulse timing', 'Digital interrupt, GPIO 9'],
  ['temp', 'DS18B20 (one-wire)', 'Motor housing temperature (°C)', '1-Wire, GPIO 6'],
  ['ina', 'INA219 current / voltage monitor', 'DC bus voltage (V) and current (A); the firmware computes power (W) from them', 'I²C bus 1 (SDA 7, SCL 8), 0x40'],
  ['accel', 'ADXL345 accelerometer', 'Raw 3-axis acceleration (g, gravity included) and a device-computed vibration RMS, peak, crest factor, spectrum and shaft orders', 'I²C bus 0 (SDA 16, SCL 17), 0x53'],
  ['mic', 'INMP441 I²S microphone', 'Relative sound level (uncalibrated dBFS, not dB SPL), RMS, peak, crest factor, dominant frequency, band energies', 'I²S (BCLK 47, WS 48, SD 46)'],
  ['rfid', 'RC522 RFID reader', 'Registered-key events (start at 1500 RPM / stop) and reader health; keys shown as pseudonymous hashes', 'SPI (SS 1, SCK 2, MOSI 3, MISO 40, RST 41)'],
  ['leds', 'Five sensor-health LEDs', 'Firmware-reported health of Hall, DS18B20, ADXL345, INA219 and INMP441', 'GPIO 10, 11, 12, 13, 42'],
  ['driver', 'BTS7960 / IBT-2 motor driver', 'No sensor: drives the motor from the PWM duty the firmware commands', 'RPWM 38, LPWM 39, R_EN 18, L_EN 21'],
  ['controller', 'ESP32-S3 N16R8', 'Runs the TORQVA firmware: reads the sensors and drives the motor on operator commands', 'USB serial or the Wi-Fi link to the backend'],
  ['oled', 'SH1106 128×64 OLED', 'Local annunciation only; its contents are not transmitted, the twin shows a reconstruction', 'Software I²C (SDA 4, SCL 5)'],
  ['buzzer', 'Sensor-fault buzzer', 'Sounds for two seconds on a sensor fault; its state is not reported and the twin never plays sound', 'GPIO 14'],
];

const reducedMotion = () => { try { return !!window.matchMedia?.('(prefers-reduced-motion: reduce)').matches; } catch { return false; } };

/** Catches a failure inside the 3D viewport so the page falls back to the 2D schematic instead of breaking. */
class ViewBoundary extends React.Component {
  constructor(props) { super(props); this.state = { failed: false }; }
  static getDerivedStateFromError() { return { failed: true }; }
  componentDidCatch(error) { this.props.onError(`The 3D view failed (${error?.message || 'rendering error'}).`); }
  render() { return this.state.failed ? null : this.props.children; }
}

/** The model area: the 3D viewport when WebGL 2 works, otherwise (or by choice) the 2D schematic. Both get the same parts and selection. */
function Stage({ model, items, selected, setSelected, replayBar, view: opts, setView: setOpts, startTour, setExplore }) {
  const [gl] = useState(webgl2Available);
  const [view, setView] = useState(gl ? '3d' : '2d');
  const [notice, setNotice] = useState(gl ? null : 'This browser has no WebGL 2, so the 2D schematic is shown.');
  const [zoom, setZoom] = useState(true);
  const show2d = () => { setView('2d'); if (opts.explore) setExplore(false); else setOpts((o) => (isWhole(o) ? o : wholeModel(o))); };       // exploring belongs to the 3D model
  const fallback = (why) => { setNotice(`${why} Showing the 2D schematic.`); show2d(); };
  const sensors = items.filter((i) => i.sensor);
  const reading = (pid, ...keys) => { const rs = model.parts.find((p) => p.id === pid)?.readings || []; return keys.map((k) => rs.find((r) => r.key === k)).find(Boolean); };
  return (
    <section className="tq-tw-stage" aria-labelledby="tw-stage-h">
      <header className="tq-tw-stage-head">
        <div className="tq-tw-stage-title">
          <h3 id="tw-stage-h" className="tq-sr">Motor rig model</h3>
          <div className="tq-t3-seg tq-tw-viewswitch" role="group" aria-label="Model view">
            <button type="button" className={`tq-t3-seg-btn${view === '3d' ? ' is-on' : ''}`} aria-pressed={view === '3d'} disabled={!gl} title={gl ? undefined : 'WebGL 2 is not available in this browser'}
              onClick={() => { setNotice(null); setView('3d'); }} data-testid="twin-view-3d"><Box size={14} aria-hidden="true" /><span className="tq-tw-long">3D Model</span><span className="tq-tw-short">3D</span></button>
            <button type="button" className={`tq-t3-seg-btn${view === '2d' ? ' is-on' : ''}`} aria-pressed={view === '2d'} onClick={show2d} data-testid="twin-view-2d"><Cpu size={14} aria-hidden="true" /><span className="tq-tw-long">2D Schematic</span><span className="tq-tw-short">2D</span></button>
          </div>
        </div>
        {view === '3d' && (
          <div className="tq-tw-explore" role="group" aria-label="Explore and learn">
            <button type="button" className="tq-btn tq-btn-sm tq-primary" aria-pressed={opts.explore} onClick={() => setExplore(!opts.explore)} data-testid="twin-explore"><Compass size={14} aria-hidden="true" />{opts.explore ? 'Close explore' : 'Explore components'}</button>
            <button type="button" className={`tq-btn tq-btn-sm${opts.tour === 'inspect' ? ' is-on' : ''}`} aria-pressed={opts.tour === 'inspect'} onClick={() => startTour('inspect')} title="One component at a time, from the outside of the motor to its core" aria-label="Guided inspection" data-testid="twin-tour-inspect"><ListOrdered size={14} aria-hidden="true" /><span className="tq-tw-long">Guided inspection</span><span className="tq-tw-short">Inspection</span></button>
            <button type="button" className={`tq-btn tq-btn-sm${opts.tour === 'how' ? ' is-on' : ''}`} aria-pressed={opts.tour === 'how'} onClick={() => startTour('how')} title="From electricity to rotation in eight short steps, for anyone" data-testid="twin-tour-how"><GraduationCap size={14} aria-hidden="true" />How it works</button>
          </div>
        )}
        {replayBar}
        {view === '2d' && <button type="button" className={`tq-btn tq-btn-sm${zoom ? ' is-on' : ''}`} aria-pressed={zoom} onClick={() => setZoom((z) => !z)}><Crosshair size={14} aria-hidden="true" />Zoom to selection</button>}
      </header>
      {notice && <p className="tq-tw-notice" role="status" data-testid="twin-notice">{notice}</p>}
      {view === '3d' ? (
        <ViewBoundary onError={fallback}>
          <Suspense fallback={<div className="tq-t3-loading"><Empty loading>Loading the 3D model…</Empty></div>}>
            <TwinViewport opts={opts} setOpts={setOpts} items={items} selected={selected} onSelect={setSelected} motion={model.motion} freshness={model.freshness || 'none'} source={model.source}
              alerts={model.alerts || []} onFallback={fallback} indicators={model.indicators} replay={!!model.replay}
                housing={reading('temp', 'housing')} vib={reading('accel', 'vib_rms', 'vibration')} current={reading('ina', 'current')} />
          </Suspense>
        </ViewBoundary>
      ) : (
        <div className="tq-tw-canvas">
          <MotorModel parts={sensors} selected={COMPONENT[selected] && sensors.some((s) => s.id === selected) ? selected : null} onSelect={setSelected} spinning={model.motion.spinning} rpm={model.motion.rpm} zoom={zoom} leds={model.indicators?.leds} />
        </div>
      )}
      <div className="tq-tw-chips" role="group" aria-label="Parts">
        {items.map((p) => (
          <button key={p.id} type="button" className={`tq-tw-chip${selected === p.id ? ' is-sel' : ''}${p.sensor ? '' : ' is-struct'}`} aria-pressed={selected === p.id} onClick={() => setSelected(selected === p.id ? null : p.id)}>
            <span className={`tq-tw-dot tq-${p.tone}`} aria-hidden="true" />{p.short}
          </button>
        ))}
      </div>
      <ul className="tq-tw-legend" aria-label="Legend">{LEGEND.map(([t, l]) => <li key={t}><span className={`tq-tw-dot tq-${t}`} aria-hidden="true" />{l}</li>)}</ul>
      <p className="tq-tw-caption" data-testid="twin-motion-note">
        <strong>Illustrative model, not CAD-accurate.</strong> {view === '3d' ? 'Outer motor sizes follow a 775 data sheet; internals, positions and wiring are typical, not measured on this rig.' : 'Proportions, positions and wiring are drawn for readability, not verified.'} {model.motion.note}
        {model.motion.spinning && (view === '3d' && reducedMotion() ? ' The shaft animation is off because your system asks for reduced motion.' : ` The shaft animation turns at 1/${SPIN_SCALE} of the reported speed so it stays readable; it is presentation only.`)}
      </p>
    </section>
  );
}

/** Shown instead of the endless "Loading" when the status request itself failed. Says the state is unavailable; it never implies a device or run state. */
export function TwinUnavailable({ error, onRetry }) {
  return (
    <>
      <PageHead title="Digital Twin" sub="Where each sensor sits and what it reports now." />
      <AlertPanel tone="warn" title="STATE UNAVAILABLE" testid="twin-unavailable"
        action={onRetry ? <button type="button" className="tq-btn tq-primary" onClick={onRetry} data-testid="twin-retry">Retry</button> : null}>
        <p>The current state could not be read ({error?.message || 'request failed'}). Nothing is known about the connection or the readings until the request succeeds.</p>
      </AlertPanel>
    </>
  );
}

export function DigitalTwin({ model: liveModel, go, aside, replay }) {
  const [selected, setChosen] = useState(null);
  const [view, setView] = useState(() => initialView(readQuality()));                                  // what the model shows and how (twinExplore.js); changes nothing but the drawing
  // selecting a part also makes it visible: shown again if it was hidden, the casing opened if it is inside. Choosing something else ends a running tour.
  const setSelected = useCallback((next) => {
    setChosen(next);
    if (next) setView((v) => reveal(v.tour && stepOf(v).focus !== next ? { ...v, tour: null, step: 0 } : v, next));
  }, []);
  const startTour = (tour) => { if (view.tour === tour) { setView(leaveTour); setChosen(null); return; } const v = toStep(view, tour, 0); setView(v); setChosen(stepOf(v).focus); };
  const setExplore = (on) => { setView((v) => (on ? { ...v, explore: true } : { ...wholeModel(v), explore: false })); if (!on) setChosen(null); };
  const [rp, setRp] = useReplay();
  const evidence = useEvidence(liveModel.source, !rp && !liveModel.loading);
  const base = useMemo(() => {
    if (!rp || !replay || liveModel.loading) return liveModel;
    const snap = replaySnap(rp.data, rp.t);
    return snap ? replayModel(replay.map(snap), rp.data, snap, rp.duration) : liveModel;
  }, [rp, replay, liveModel]);
  // evidence from the intelligence engines is attached only to live data of the same mode; a replay shows the recording's own observations only
  const model = useMemo(() => (base.replay || !evidence.length ? base : { ...base, alerts: [...(base.alerts || []), ...evidence] }), [base, evidence]);
  useEffect(() => {
    if (!selected && !view.tour) return undefined;
    // Escape steps back one level: a running tour first, then a piece to its component, then the component to the whole rig
    const onKey = (e) => {
      if (e.key !== 'Escape') return;
      if (view.tour) { setView(leaveTour); setChosen(null); } else setSelected(COMPONENT[selected]?.parent || null);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [selected, view.tour, setSelected]);
  const head = <PageHead title="Digital Twin" sub="Where each sensor sits and what it reports now."
    right={<Pill tone="info">{model.source === 'SIMULATION' ? 'SIMULATION MODE' : 'PHYSICAL MODE'}</Pill>} />;
  if (model.loading) return <>{head}<Empty loading>Loading the current state…</Empty></>;
  const items = twinItems(model);
  return (
    <div className="tq-tw" data-testid="twin-page" data-source={model.source} data-replay={model.replay ? 'yes' : 'no'}>
      {head}
      {!model.replay && <RpmAlarmBanner rpm={model.motion?.rpm} />}
      <TwinStatusBar model={model} />
      <div className={`tq-tw-work${view.explore ? ' is-explore' : ''}`}>
        {/* Two independent columns: the model stage with the findings under it, and the component panel with the data-source card under it
            (the side panel is the taller of the two, so the cards used to start below a blank band). */}
        <div className="tq-tw-main">
        <Stage model={model} items={items} selected={selected} setSelected={setSelected} view={view} setView={setView} startTour={startTour} setExplore={setExplore}
          replayBar={replay ? <ReplayBar pageMode={liveModel.source} state={rp} setState={setRp} /> : null} />
        {!model.replay && <IntelligenceCard mode={model.source} go={go} />}
        <Card title="Findings" id="tw-findings" sub="Evidence linked to the rig, with the page that has the details.">
          {!model.findings.length ? <Empty>No findings to report.</Empty> : (
            <ul className="tq-tw-findings" data-testid="twin-findings">
              {model.findings.map((f) => (
                <li key={f.label}>
                  <Pill tone={f.tone}>{f.label}</Pill>
                  {f.detail && <span className="tq-muted">{f.detail}</span>}
                  {f.go && go && <button type="button" className="tq-linkbtn" onClick={() => go(f.go[0])}>{f.go[1]}<ChevronRight size={13} aria-hidden="true" /></button>}
                </li>
              ))}
            </ul>
          )}
        </Card>
        </div>
        <div className="tq-tw-main">
        <ComponentInfo model={model} items={items} selected={selected} setSelected={setSelected} go={go} view={view} setView={setView} />
        <Card title="Data source" id="tw-source" right={<SourceTag kind={model.sourceTag || 'UNKNOWN'} />}>
          <dl className="tq-tw-facts">{model.facts.map(([k, v]) => <div key={k}><dt>{k}</dt><dd>{v}</dd></div>)}</dl>
          {aside}
        </Card>
        </div>
      </div>
      {/* below the model: the panel beside it lists the same readings, and the model belongs on the first screen */}
      <Kpis model={model} onSelect={setSelected} selected={selected} />
      <div className="tq-tw-more">
        <Disclosure summary="Sensor inventory" meta="parts, what they measure, intended interface">
          <table className="tq-table"><caption className="tq-sr">Sensor inventory</caption>
            <thead><tr><th scope="col">Part</th><th scope="col">Measures</th><th scope="col">Intended interface (unverified)</th><th scope="col">Status</th></tr></thead>
            <tbody>{INVENTORY.map(([id, name, what, iface]) => {
              const p = model.parts.find((x) => x.id === id);
              const tone = p ? partTone(p) : 'off';
              return <tr key={id}><td>{name}</td><td className="tq-muted">{what}</td><td className="tq-muted">{iface}</td><td><Pill tone={tone}>{tone === 'ok' ? 'reading' : tone === 'warn' ? 'stale' : tone === 'crit' ? 'invalid' : 'unavailable'}</Pill></td></tr>;
            })}</tbody>
          </table>
        </Disclosure>
        <Disclosure summary="Model assumptions and limitations" meta="what the twin does and does not claim">
          <ul className="tq-tw-limits">
            <li>The 3D model is illustrative. The outer motor dimensions follow the data sheet of a commercial 775-size motor; the rest uses typical breakout-board sizes and the rig build notes, not a CAD model or measurements of this rig. Sensor positions, the disc size and the wiring are not verified.</li>
            <li>The motor internals shown in the transparent, cutaway and exploded views (magnets, slot count, windings, commutator, brush gear) are representative of a brushed permanent-magnet motor of this type, not this unit. No sensor measures any of them.</li>
            <li>Exploring, hiding parts, the tours and the overlays change only the drawing. The movement and the arrows in How it works are an illustration at a made-up speed; the directions hold together by the laws of physics but the real motor may be wired the other way round.</li>
            <li>The electrical-flow overlay follows the supply current the INA219 reports, in the supply wiring only. The current in the motor leads and in the coils is not measured.</li>
            <li>The thermal and vibration overlays restate one reading each. Thermal colours the casing with the single housing temperature; vibration shakes the model by an exaggerated amount that follows the RMS value. Neither is a simulation of the motor or a measured field or displacement.</li>
            <li>The twin only displays values supplied by the backend. It does not run its own physics, fill gaps, interpolate or estimate readings.</li>
            <li>Power is always derived, never measured directly: the firmware computes it from the INA219 voltage and current (physical), or the browser multiplies the voltage and current of the same simulated window (simulation). Both are labelled DERIVED.</li>
            <li>The ADXL345 reports raw acceleration including gravity, and the firmware computes a windowed vibration RMS, peak, crest factor, spectrum and shaft orders from its FIFO samples; these are shown as the device reported them. No displacement is derived from acceleration. The simulator&apos;s vibration value is a simulated quantity, not that measurement.</li>
            <li>The shaft animation is presentation only. It runs only while the source reports a valid, current, non-zero speed, at a reduced rate and in one direction (the real direction depends on unverified motor polarity), and it never feeds any model or safety decision.</li>
            <li>A part is highlighted as an alert only when the source names it: a reading the device marked invalid, a stop the simulator attributes to that sensor&apos;s reading, or (simulation only) the fault the scenario injected. The absence of an alert says nothing about a part&apos;s health.</li>
            <li>Fault hypotheses are listed in a part&apos;s panel only in simulation, and only for faults the simulator models on that part (for example imbalance on the shaft and disc). They are TORQVA&apos;s ranking, are never drawn on the model and are not ground truth.</li>
            <li>A status LED is drawn lit only while the firmware reports it healthy; with no report, stale telemetry or in simulation it is drawn unlit and called unknown, never "off". LED colours are representative. The OLED screen is dark because its contents are not transmitted (its panel shows a reconstruction); the buzzer has no reported state and the twin never plays sound.</li>
            <li>The RC522, the RFID key and the INMP441 are drawn at representative positions on an extended base plate: their real mounting, cable routes and colours are not documented. The key moves to the reader only to show a reported RFID event (or a recorded one in replay); where the real key is is not known. The microphone level is uncalibrated dBFS, not sound pressure level.</li>
            <li>The shaft is drawn frozen, not stopped, whenever its motion is unknown (stale or lost telemetry, invalid or missing measured speed). The requested speed never turns the shaft; the drawn speed eases towards the measured speed (at 1/40 of its rate) so a step in telemetry is not a jump. This page sends no commands; motor control stays on its existing, supervised pages.</li>
          </ul>
        </Disclosure>
      </div>
    </div>
  );
}
