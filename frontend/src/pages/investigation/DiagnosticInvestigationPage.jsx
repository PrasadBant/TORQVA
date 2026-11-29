// Page 5 — Diagnostic Investigation workspace: dynamic competing fault hypotheses,
// dependency-aware multisensor & temporal reasoning, interactive fault knowledge graph,
// signed evidence matrix, historical case similarity, revision history, operator observations,
// and isolated simulation diagnostic experiments (zero physical hardware writes).
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Activity, AlertTriangle, ArrowRight, CheckCircle2, Compass, Download, Expand,
  FileSearch, FlaskConical, GitBranch, History, Info, Layers, ListChecks,
  Loader2, LocateFixed, Microscope, Minus, Network, Plus, RefreshCw, Search,
  ShieldAlert, ShieldCheck, Sparkles, Table2, WifiOff,
} from 'lucide-react';
import { api } from '../../shared/api.js';
import {
  AlertPanel, Card, Disclosure, Empty, ErrorBox, PageHead, Pill, ProvBadge,
  StatGrid, StatTile, Tabs, TabPanel, canControl, fmt, title,
} from '../../components/components.jsx';
import { AskCopilot, useCopilot } from '../../shared/copilot/Copilot.jsx';
import { DiagnosticTimeline, Heatmap } from '../../shared/viz/charts.jsx';
import { SCALES } from '../../shared/viz/scale.js';

const MIN_GAP_MS = 2500;
const LEVELS = [['beginner', 'Beginner'], ['operator', 'Operator'], ['engineer', 'Engineer']];

const STATUS_TONE = {
  CONFIRMED: 'ok',
  STRONGLY_SUPPORTED: 'crit',
  SUPPORTED: 'warn',
  SUSPECTED: 'info',
  CONTRADICTED: 'off',
  INSUFFICIENT_EVIDENCE: 'wait',
  UNRESOLVED: 'wait',
  SUPERSEDED: 'off',
};

const OVERALL_TONE = {
  ROOT_CAUSE_CONFIRMED: 'ok',
  INVESTIGATION_ACTIVE: 'warn',
  AMBIGUOUS_COMPETING: 'info',
  LIMITED_BY_MISSING_SENSORS: 'warn',
  MONITORING_BASELINE: 'ok',
  WAITING_FOR_TELEMETRY: 'off',
};

const OBS_CATEGORIES = [
  ['visual_inspection', 'Visual inspection'],
  ['mechanical_check', 'Mechanical / coupling check'],
  ['sound_reported', 'Operator-reported sound (non-telemetry)'],
  ['sensor_mounting', 'Sensor / magnet mounting inspection'],
  ['electrical_connection', 'Electrical wiring / PSU terminal check'],
  ['cooling_check', 'Cooling / fan airflow inspection'],
  ['maintenance_note', 'Maintenance log note'],
  ['custom_note', 'Custom investigation observation'],
];

const GRAPH_FILTERS = [
  ['all', 'All nodes'],
  ['observed_anomaly', 'Anomalies'],
  ['sensor_measurement', 'Measurements'],
  ['evidence', 'Support / Contra'],
  ['missing_evidence', 'Missing'],
  ['candidate_hypothesis', 'Hypotheses'],
  ['methods', 'Methods / History'],
];

const numFmt = (v, d = 2) => (typeof v === 'number' && Number.isFinite(v) ? fmt(v, d) : '—');
const clock = (ts) => {
  if (typeof ts !== 'number' || !Number.isFinite(ts)) return '—';
  if (ts < 1e8) return `${Math.round(ts)} s`;
  return new Date(ts * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
};
const downloadJson = (name, obj) => {
  const url = URL.createObjectURL(new Blob([JSON.stringify(obj, null, 2)], { type: 'application/json' }));
  const a = document.createElement('a'); a.href = url; a.download = name; a.click(); URL.revokeObjectURL(url);
};
const downloadText = (name, body, mime = 'image/svg+xml') => {
  const url = URL.createObjectURL(new Blob([body], { type: mime }));
  const a = document.createElement('a'); a.href = url; a.download = name; a.click(); URL.revokeObjectURL(url);
};

function FaultKnowledgeGraph({ graph, selectedHypId, onSelectHyp, cp, incidentId, physical }) {
  const wrapRef = useRef(null);
  const svgRef = useRef(null);
  const [zoom, setZoom] = useState(1);
  const [pan, setPan] = useState({ x: 0, y: 0 });
  const [drag, setDrag] = useState(null);
  const [filter, setFilter] = useState('all');
  const [search, setSearch] = useState('');
  const [focusSel, setFocusSel] = useState(true);
  const [collapseMinor, setCollapseMinor] = useState(false);
  const [tableMode, setTableMode] = useState(false);
  const [selNode, setSelNode] = useState(null);
  const [selEdge, setSelEdge] = useState(null);

  // Sync external hypothesis / evidence-matrix selection cleanly onto the knowledge graph
  useEffect(() => {
    setSelEdge(null);
    setSelNode((prev) => (prev && prev.hypothesis_id && prev.hypothesis_id !== selectedHypId ? null : prev));
  }, [selectedHypId]);

  const nodes = useMemo(() => graph?.nodes || [], [graph]);
  const edges = useMemo(() => graph?.edges || [], [graph]);

  const visibleNodes = useMemo(() => {
    const q = search.trim().toLowerCase();
    return nodes.filter((n) => {
      if (filter !== 'all') {
        if (filter === 'evidence' && n.type !== 'supporting_evidence' && n.type !== 'contradicting_evidence') return false;
        if (filter === 'methods' && n.type !== 'suggested_method' && n.type !== 'historical_case') return false;
        if (filter === 'sensor_measurement' && n.type !== 'sensor_measurement' && n.type !== 'derived_feature') return false;
        if (!['evidence', 'methods', 'sensor_measurement'].includes(filter) && n.type !== filter) return false;
      }
      if (collapseMinor && n.type === 'candidate_hypothesis' && n.hypothesis_id !== selectedHypId && (n.support_score || 0) < 0.45) {
        return false;
      }
      if (q && !(`${n.label} ${n.detail} ${n.type}`.toLowerCase().includes(q))) {
        return false;
      }
      return true;
    });
  }, [nodes, filter, collapseMinor, selectedHypId, search]);

  const visIds = useMemo(() => new Set(visibleNodes.map((n) => n.id)), [visibleNodes]);
  const visibleEdges = useMemo(() => edges.filter((e) => visIds.has(e.source) && visIds.has(e.target)), [edges, visIds]);

  // Connected neighbor set for selected hypothesis / selected node / selected edge
  const focusSet = useMemo(() => {
    const anchor = selNode?.id || selectedHypId;
    if (!focusSel && !selNode && !selEdge) return null;
    if (selEdge) return new Set([selEdge.source, selEdge.target]);
    if (!anchor) return null;
    const s = new Set([anchor]);
    edges.forEach((e) => {
      if (e.source === anchor || e.target === anchor || e.hypothesis_id === anchor) {
        s.add(e.source);
        s.add(e.target);
      }
    });
    // One extra hop to measurements
    edges.forEach((e) => {
      if (s.has(e.target)) s.add(e.source);
    });
    return s;
  }, [focusSel, selNode, selEdge, selectedHypId, edges]);

  const nodeMap = useMemo(() => Object.fromEntries(nodes.map((n) => [n.id, n])), [nodes]);
  const baseW = graph?.width || 1120;
  const baseH = graph?.height || 380;
  const vbW = baseW / zoom;
  const vbH = baseH / zoom;
  const vbX = Math.max(-200, Math.min(baseW, pan.x));
  const vbY = Math.max(-120, Math.min(baseH, pan.y));

  const exportSvg = () => {
    if (!svgRef.current) return;
    downloadText('torqva-fault-knowledge-graph.svg', new XMLSerializer().serializeToString(svgRef.current), 'image/svg+xml');
  };

  return (
    <Card
      title="Interactive fault knowledge graph"
      icon={Network}
      sub="Stable deterministic relationship view (observations, derived features, independent groups, hypotheses & next checks — no unverified causal claims)"
      right={(
        <div className="tq-inv5-meta-row">
          <ProvBadge kind={physical ? 'DERIVED' : 'SIMULATED'} />
          <button type="button" className="tq-btn tq-btn-sm" onClick={() => setZoom((z) => Math.min(2.2, +(z * 1.2).toFixed(2)))} aria-label="Zoom in graph" data-testid="inv5-graph-zoom-in"><Plus size={13} /></button>
          <button type="button" className="tq-btn tq-btn-sm" onClick={() => setZoom((z) => Math.max(0.65, +(z / 1.2).toFixed(2)))} aria-label="Zoom out graph" data-testid="inv5-graph-zoom-out"><Minus size={13} /></button>
          <button type="button" className="tq-btn tq-btn-sm" onClick={() => { setZoom(1); setPan({ x: 0, y: 0 }); setSelNode(null); setSelEdge(null); }} aria-label="Reset graph view" data-testid="inv5-graph-reset"><LocateFixed size={13} /></button>
          <button type="button" className="tq-btn tq-btn-sm" onClick={() => setTableMode((t) => !t)} aria-pressed={tableMode} data-testid="inv5-graph-table-toggle"><Table2 size={13} /> {tableMode ? 'Graph view' : 'Accessible table'}</button>
          <button type="button" className="tq-btn tq-btn-sm" onClick={() => downloadJson('torqva-fault-graph.json', graph || {})} data-testid="inv5-graph-export-json"><Download size={13} /> JSON</button>
          <button type="button" className="tq-btn tq-btn-sm" onClick={exportSvg} disabled={tableMode} data-testid="inv5-graph-export-svg"><Download size={13} /> SVG</button>
          <button type="button" className="tq-btn tq-btn-sm" onClick={() => wrapRef.current?.requestFullscreen?.()} aria-label="Fullscreen graph"><Expand size={13} /></button>
        </div>
      )}
    >
      <div className="tq-inv5-graph-shell" ref={wrapRef} data-testid="inv5-graph">
        <div className="tq-inv5-graph-toolbar">
          <div className="tq-inv5-graph-filters" role="group" aria-label="Filter graph node categories">
            {GRAPH_FILTERS.map(([k, lbl]) => (
              <button key={k} type="button" className="tq-inv5-chip" aria-pressed={filter === k} onClick={() => setFilter(k)} data-testid={`inv5-gf-${k}`}>{lbl}</button>
            ))}
          </div>
          <div className="tq-inv5-graph-filters">
            <label className="tq-inline" style={{ fontSize: 12 }}>
              <Search size={13} aria-hidden="true" />
              <input className="tq-input" style={{ minWidth: 145, padding: '4px 8px' }} placeholder="Search nodes…" value={search} onChange={(e) => setSearch(e.target.value)} data-testid="inv5-graph-search" />
            </label>
            <button type="button" className="tq-inv5-chip" aria-pressed={focusSel} onClick={() => setFocusSel((f) => !f)} data-testid="inv5-graph-focus">Focus selected</button>
            <button type="button" className="tq-inv5-chip" aria-pressed={collapseMinor} onClick={() => setCollapseMinor((c) => !c)}>Hide low-support</button>
          </div>
        </div>

        {!nodes.length ? (
          <Empty>Waiting for telemetry or hypothesis evidence to construct the fault network.</Empty>
        ) : tableMode ? (
          <div className="tq-table-wrap" data-testid="inv5-graph-table">
            <table className="tq-table tq-small">
              <thead>
                <tr>
                  <th scope="col">Relation</th>
                  <th scope="col">Source node</th>
                  <th scope="col">Target node</th>
                  <th scope="col">Evidence note</th>
                </tr>
              </thead>
              <tbody>
                {visibleEdges.map((e) => (
                  <tr key={e.id}>
                    <td><Pill tone={e.type === 'contradicts' ? 'crit' : (e.type === 'supports' ? 'ok' : 'info')}>{e.type}</Pill></td>
                    <td>{nodeMap[e.source]?.label || e.source}</td>
                    <td>{nodeMap[e.target]?.label || e.target}</td>
                    <td>{e.label}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <div className="tq-inv5-graph-stage">
            <svg
              ref={svgRef}
              className="tq-inv5-graph-svg"
              viewBox={`${vbX} ${vbY} ${vbW} ${vbH}`}
              role="img"
              aria-label="Interactive fault knowledge graph. Use arrow keys to pan and plus or minus to zoom."
              tabIndex="0"
              onPointerDown={(e) => setDrag({ x: e.clientX, y: e.clientY, px: pan.x, py: pan.y })}
              onPointerMove={(e) => {
                if (!drag) return;
                const dx = (e.clientX - drag.x) * (vbW / 800);
                const dy = (e.clientY - drag.y) * (vbH / 400);
                setPan({ x: drag.px - dx, y: drag.py - dy });
              }}
              onPointerUp={() => setDrag(null)}
              onPointerLeave={() => setDrag(null)}
              onKeyDown={(e) => {
                if (e.key === '+' || e.key === '=') setZoom((z) => Math.min(2.2, +(z * 1.15).toFixed(2)));
                else if (e.key === '-') setZoom((z) => Math.max(0.65, +(z / 1.15).toFixed(2)));
                else if (e.key === 'ArrowLeft') setPan((p) => ({ ...p, x: p.x - 45 }));
                else if (e.key === 'ArrowRight') setPan((p) => ({ ...p, x: p.x + 45 }));
                else if (e.key === 'ArrowUp') setPan((p) => ({ ...p, y: p.y - 35 }));
                else if (e.key === 'ArrowDown') setPan((p) => ({ ...p, y: p.y + 35 }));
                else return;
                e.preventDefault();
              }}
            >
              <defs>
                <marker id="tq-inv5-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
                  <path d="M 0 1 L 10 5 L 0 9 z" fill="currentColor" opacity="0.65" />
                </marker>
              </defs>
              <text x="90" y="22" textAnchor="middle" className="tq-inv5-col-head">Anomalies / Checks</text>
              <text x="295" y="22" textAnchor="middle" className="tq-inv5-col-head">Signals &amp; Derived</text>
              <text x="520" y="22" textAnchor="middle" className="tq-inv5-col-head">Evidence &amp; Missing</text>
              <text x="745" y="22" textAnchor="middle" className="tq-inv5-col-head">Competing Causes</text>
              <text x="965" y="22" textAnchor="middle" className="tq-inv5-col-head">Next Check / History</text>

              {visibleEdges.map((e) => {
                const a = nodeMap[e.source];
                const b = nodeMap[e.target];
                if (!a || !b) return null;
                const x1 = a.x + 82;
                const y1 = a.y;
                const x2 = b.x - 82;
                const y2 = b.y;
                const mx = (x1 + x2) / 2;
                const dimmed = focusSet && !(focusSet.has(e.source) && focusSet.has(e.target));
                const isSel = selEdge?.id === e.id;
                return (
                  <g key={e.id} onClick={() => { setSelEdge(e); setSelNode(null); }} data-testid={`inv5-edge-${e.id}`}>
                    <path
                      d={`M ${x1} ${y1} C ${mx} ${y1}, ${mx} ${y2}, ${x2} ${y2}`}
                      className={`tq-inv5-edge tq-inv5-edge-${e.type} ${dimmed ? 'is-dimmed' : ''} ${isSel ? 'is-selected' : ''}`}
                      markerEnd="url(#tq-inv5-arrow)"
                    >
                      <title>{`${a.label} —[${e.label}]→ ${b.label}`}</title>
                    </path>
                    {(!dimmed || isSel) && (
                      <text x={mx} y={(y1 + y2) / 2 - 4} textAnchor="middle" className="tq-inv5-edge-label">{e.label.slice(0, 18)}</text>
                    )}
                  </g>
                );
              })}

              {visibleNodes.map((n) => {
                const dimmed = focusSet && !focusSet.has(n.id);
                const isSel = selNode?.id === n.id || (n.type === 'candidate_hypothesis' && n.hypothesis_id === selectedHypId && !selNode);
                return (
                  <g
                    key={n.id}
                    className={`tq-inv5-node type-${n.type} ${dimmed ? 'is-dimmed' : ''} ${isSel ? 'is-selected' : ''}`}
                    transform={`translate(${n.x - 82}, ${n.y - 22})`}
                    onClick={() => {
                      setSelNode(n);
                      setSelEdge(null);
                      if (n.type === 'candidate_hypothesis' && n.hypothesis_id) onSelectHyp?.(n.hypothesis_id);
                    }}
                    data-testid={`inv5-node-${n.id}`}
                  >
                    <rect width="164" height="44" rx="9" />
                    <text x="10" y="18" className="tq-inv5-node-title">{(n.label || '').slice(0, 22)}</text>
                    <text x="10" y="34" className="tq-inv5-node-sub">
                      {n.type === 'candidate_hypothesis'
                        ? `${n.qualitative_support || ''} (${numFmt(n.support_score, 2)})`
                        : (n.provenance || n.type.replace('_', ' ')).slice(0, 24)}
                    </text>
                    <title>{`${n.label}\n${n.detail}`}</title>
                  </g>
                );
              })}
            </svg>
          </div>
        )}

        <div className="tq-inv5-legend">
          <span><i className="tq-inv5-legend-dot" style={{ background: 'var(--tq-ok)' }} />Supports</span>
          <span><i className="tq-inv5-legend-dot" style={{ background: 'var(--tq-crit)' }} />Contradicts</span>
          <span><i className="tq-inv5-legend-dot" style={{ background: 'var(--tq-warn)' }} />Missing evidence / Anomaly</span>
          <span><i className="tq-inv5-legend-dot" style={{ background: 'var(--tq-accent)' }} />Hypothesis / Precedence</span>
          <span><i className="tq-inv5-legend-dot" style={{ background: 'var(--tq-faint)' }} />Derived (non-independent)</span>
        </div>

        {(selNode || selEdge) && (
          <div className="tq-inv5-inspect" data-testid="inv5-graph-selection">
            <div>
              {selNode ? (
                <>
                  <strong>{selNode.label}</strong> <Pill tone="info">{selNode.type.replaceAll('_', ' ')}</Pill>
                  {selNode.provenance && <> <ProvBadge kind={selNode.provenance} /></>}
                  <div className="tq-muted tq-small">{selNode.detail || 'Selected network element'}</div>
                </>
              ) : (
                <>
                  <strong>{nodeMap[selEdge.source]?.label || selEdge.source}</strong> → <strong>{nodeMap[selEdge.target]?.label || selEdge.target}</strong>{' '}
                  <Pill tone={selEdge.type === 'contradicts' ? 'crit' : 'info'}>{selEdge.label}</Pill>
                  <div className="tq-muted tq-small">Relationship semantics: {selEdge.type.replaceAll('_', ' ')} (association/support only — never unestablished causation).</div>
                </>
              )}
            </div>
            {cp && (
              <AskCopilot
                selection={selNode ? {
                  kind: 'graph_node', page: 'tests', id: selNode.id, label: selNode.label, type: selNode.type, detail: selNode.detail, hypothesis_id: selNode.hypothesis_id,
                } : {
                  kind: 'graph_edge', page: 'tests', id: selEdge.id, source: selEdge.source, target: selEdge.target, relation: selEdge.type, label: selEdge.label,
                }}
                incident={incidentId || undefined}
                label="Ask Copilot about selection"
                testid="inv5-ask-graph"
              />
            )}
          </div>
        )}
      </div>
    </Card>
  );
}

export function DiagnosticInvestigationPage({
  mode = 'PHYSICAL',
  stream,
  d,
  role = 'viewer',
  go,
  stale = false,
  banner = null,
  simWorkbenchNode = null,
}) {
  const physical = mode === 'PHYSICAL';
  const ctl = canControl(role);
  const cp = useCopilot();

  const [level, setLevel] = useState(() => localStorage.getItem('torqva.inv5.level') || 'operator');
  const [state, setState] = useState(null);
  const [err, setErr] = useState(null);
  const [busy, setBusy] = useState(null);
  const [selHypId, setSelHypId] = useState(null);
  const [methodPick, setMethodPick] = useState('auto');
  const [tab, setTab] = useState('revisions');
  const [matCell, setMatCell] = useState(null);

  // Operator observation form
  const [obsCat, setObsCat] = useState('visual_inspection');
  const [obsText, setObsText] = useState('');
  const [obsBanner, setObsBanner] = useState(null);

  // Documented hypothesis confirmation form (Engineer/Operator deliberate confirmation)
  const [confSource, setConfSource] = useState('');
  const [confRef, setConfRef] = useState('');
  const [confNotes, setConfNotes] = useState('');
  const [confBanner, setConfBanner] = useState(null);

  // Simulation experiment state
  const [simPat, setSimPat] = useState('T1');
  const [expBanner, setExpBanner] = useState(null);

  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => { alive.current = false; };
  }, []);

  const changeLevel = (lvl) => {
    setLevel(lvl);
    try { localStorage.setItem('torqva.inv5.level', lvl); } catch { /* ignore */ }
  };

  const load = useCallback(async () => {
    try {
      const s = await api.invState(mode);
      if (alive.current) {
        setState(s);
        setErr(null);
        setSelHypId((old) => (old && s.hypotheses?.some((h) => h.hypothesis_id === old) ? old : s.selected_hypothesis_id));
      }
    } catch (e) {
      if (alive.current) setErr(e);
    }
  }, [mode]);

  useEffect(() => { load(); }, [load]);

  const tickKey = physical ? stream?.snap?.last_rx_unix : d?.status?.t;
  const lastRefresh = useRef(0);
  useEffect(() => {
    if (tickKey === undefined) return undefined;
    const wait = Math.max(0, MIN_GAP_MS - (Date.now() - lastRefresh.current));
    const id = setTimeout(() => { lastRefresh.current = Date.now(); load(); }, wait);
    return () => clearTimeout(id);
  }, [tickKey, load]);

  const snapOnline = physical
    ? !!(stream?.snap?.handshake && stream?.snap?.origin === 'physical_device' && stream?.snap?.telemetry_fresh)
    : (d?.status?.t != null);
  const online = state ? !!state.online : snapOnline;

  const hypotheses = useMemo(() => state?.hypotheses || [], [state]);
  const selectedHyp = useMemo(
    () => hypotheses.find((h) => h.hypothesis_id === selHypId) || state?.selected_hypothesis || hypotheses[0] || null,
    [hypotheses, selHypId, state],
  );

  const runInvestigateNow = async () => {
    setBusy('investigate');
    try {
      const res = await api.invRun(mode, { method: methodPick === 'auto' ? null : methodPick, objective: `Manual ${methodPick} investigation` });
      if (alive.current) {
        setState(res);
        setErr(null);
        setSelHypId(res.selected_hypothesis_id);
      }
    } catch (e) {
      if (alive.current) setErr(e);
    } finally {
      if (alive.current) setBusy(null);
    }
  };

  const selectHyp = async (hid) => {
    setSelHypId(hid);
    setMatCell(null);
    try {
      await api.invSelectHypothesis(mode, hid);
    } catch { /* optimistic UI */ }
  };

  const submitObservation = async (e) => {
    e.preventDefault();
    if (!ctl || obsText.trim().length < 3) return;
    setBusy('observe');
    setObsBanner(null);
    try {
      const res = await api.invObserve(mode, {
        category: obsCat,
        observation: obsText.trim(),
        target_hypothesis_id: selectedHyp?.hypothesis_id || null,
        incident_id: state?.incident_id || null,
        idempotency_key: `${mode}-obs-${obsCat}-${Math.floor(Date.now() / 3000)}`,
      });
      if (alive.current) {
        setObsBanner(res.observation);
        setObsText('');
        if (res.investigation) setState(res.investigation);
      }
    } catch (e2) {
      if (alive.current) setErr(e2);
    } finally {
      if (alive.current) setBusy(null);
    }
  };

  const submitConfirm = async (e) => {
    e.preventDefault();
    if (!ctl || !selectedHyp || confSource.trim().length < 3 || confRef.trim().length < 3) return;
    setBusy('confirm');
    setConfBanner(null);
    try {
      const res = await api.invConfirmHypothesis(mode, selectedHyp.hypothesis_id, {
        verification_source: confSource.trim(),
        evidence_ref: confRef.trim(),
        notes: confNotes.trim(),
      });
      if (alive.current) {
        setConfBanner(res.hypothesis);
        setConfSource('');
        setConfRef('');
        setConfNotes('');
        if (res.state) setState(res.state);
      }
    } catch (e2) {
      if (alive.current) setErr(e2);
    } finally {
      if (alive.current) setBusy(null);
    }
  };

  const runSimExperiment = async () => {
    if (physical || !ctl) return;
    setBusy('experiment');
    setExpBanner(null);
    try {
      const res = await api.invExperiment(mode, { pattern: simPat, budget: 2, stop_when_confident: true });
      if (alive.current) {
        setExpBanner(res.experiment);
        if (res.investigation) setState(res.investigation);
      }
    } catch (e) {
      if (alive.current) setErr(e);
    } finally {
      if (alive.current) setBusy(null);
    }
  };

  const exportReport = async () => {
    try {
      const rep = await api.invReport(mode);
      downloadJson(`torqva-investigation-${mode.toLowerCase()}-${rep.investigation_id || 'report'}.json`, rep);
    } catch (e) {
      if (alive.current) setErr(e);
    }
  };

  const overall = state?.overall || { state: online ? 'INVESTIGATION_ACTIVE' : 'WAITING_FOR_TELEMETRY', label: online ? 'Evaluating competing hypotheses' : 'Waiting for telemetry', tone: online ? 'info' : 'off' };
  const summary = state?.summary || { what: 'Inspecting investigation evidence', leading: '—', alternatives: [], contradicting: [], missing: [], next: 'Review evidence' };
  const mat = state?.evidence_matrix || { rows: [], row_ids: [], columns: [], values: [], cell_notes: [], cell_states: [] };
  const bayes = state?.bayesian_inference || {};
  const simCases = state?.similar_cases || { cases: [], note: '' };
  const temporal = state?.temporal_analysis || { cues: [], onsets: [] };
  const revisions = state?.revisions || [];
  const observations = state?.observations || [];
  const methods = state?.methods || [];
  const nextPlan = state?.next_evidence_plan || [];
  const p4 = state?.page4_handover || {};
  const p6 = state?.page6_handover || {};
  const initVsCur = state?.initial_vs_current;

  return (
    <>
      <PageHead
        title="Diagnostic Investigation"
        sub="Explainable competing fault hypotheses, multi-sensor evidence reasoning, fault graph & investigation history"
        right={(
          <div className="tq-inv5-head-actions">
            <ProvBadge kind={physical ? 'MEASURED' : 'SIMULATED'} />
            <div className="tq-inv5-seg" role="group" aria-label="Explanation detail level">
              {LEVELS.map(([k, lbl]) => (
                <button key={k} type="button" aria-pressed={level === k} onClick={() => changeLevel(k)} data-testid={`inv5-level-${k}`}>{lbl}</button>
              ))}
            </div>
            <label className="tq-sr" htmlFor="inv5-method-sel">Analytical method</label>
            <select id="inv5-method-sel" className="tq-input" value={methodPick} onChange={(e) => setMethodPick(e.target.value)} data-testid="inv5-method-select">
              <option value="auto">Auto (hybrid layers)</option>
              <option value="engineering_rules">Engineering rules</option>
              <option value="multisensor_dependency">Multisensor dependency</option>
              <option value="temporal_precedence">Temporal precedence</option>
              <option value="historical_similarity">Historical similarity</option>
            </select>
            <button type="button" className="tq-btn tq-primary" onClick={runInvestigateNow} disabled={busy === 'investigate'} data-testid="inv5-run-now">
              {busy === 'investigate' ? <Loader2 size={14} className="tq-spin" /> : <RefreshCw size={14} />}
              Investigate Now
            </button>
            <button type="button" className="tq-btn" onClick={exportReport} data-testid="inv5-export-report">
              <Download size={14} /> Report JSON
            </button>
            {cp && (
              <AskCopilot
                selection={{ kind: 'page', page: 'tests', label: 'Diagnostic Investigation overview', summary: summary.what, detail: summary.leading }}
                incident={state?.incident_id || undefined}
                label="Ask Copilot"
                testid="inv5-ask-page"
              />
            )}
          </div>
        )}
      />

      <div className="tq-inv5" data-testid="investigation-page" data-mode={mode}>
        {physical && !online && (
          <AlertPanel
            tone="off"
            icon={WifiOff}
            title="WAITING FOR VALID PHYSICAL TELEMETRY"
            testid="layer-C4"
            action={go ? <button type="button" className="tq-btn" onClick={() => go('device')}>Open Hardware Manager</button> : null}
          >
            Physical Diagnostic Investigation stays passive when disconnected or stale. No simulated fault probabilities or active hardware tests run from here.
          </AlertPanel>
        )}

        {banner}
        {err && !state && <ErrorBox title="Diagnostic Investigation backend error" error={err} />}
        {stale && <AlertPanel tone="warn" title="Backend telemetry stalled">Displaying latest captured investigation state.</AlertPanel>}

        <AlertPanel
          tone={physical ? 'info' : 'sim'}
          icon={physical ? ShieldCheck : FlaskConical}
          title={physical ? 'Passive Physical Root-Cause Reasoning — Zero Device Writes' : 'Simulation Investigation Mode — Never Physical Motor Proof'}
        >
          {physical
            ? 'Hypotheses evaluate live physical channels (Hall RPM, INA219 voltage/current, DS18B20 temperature, ADXL345 total motion std-dev) using dependency-aware rules. Physical Bayesian priors and FFT harmonics are absent and never fabricated.'
            : 'Simulated fault posteriors (Gaussian/likelihood) and active diagnostic tests run solely against the software simulator copy. Never reinterpret simulator results as confirmed physical motor faults.'}
        </AlertPanel>

        {/* Section B: Investigation Overview Strip */}
        <StatGrid label="Diagnostic investigation overview">
          <StatTile
            icon={Compass}
            tone={OVERALL_TONE[overall.state] || 'info'}
            label="Investigation case"
            value={state?.investigation_id || 'Pending'}
            sub={overall.label}
            testid="inv5-tile-case"
          />
          <StatTile
            icon={Layers}
            tone={selectedHyp ? (STATUS_TONE[selectedHyp.status] || 'info') : 'off'}
            label="Competing hypotheses"
            value={String(hypotheses.length)}
            sub={selectedHyp ? `Leading: ${selectedHyp.title}` : 'No active hypotheses'}
            testid="inv5-tile-hyps"
          />
          <StatTile
            icon={ListChecks}
            tone={selectedHyp?.independent_evidence_groups?.length >= 2 ? 'ok' : 'info'}
            label="Independent groups"
            value={selectedHyp ? String(selectedHyp.independent_evidence_groups?.length || 0) : '0'}
            sub={physical ? 'Qualitative support (not fault probability)' : (bayes.available ? `Sim Bayes: ${bayes.top} (${bayes.label})` : 'Qualitative evidence')}
            testid="inv5-tile-groups"
          />
          <StatTile
            icon={AlertTriangle}
            tone={state?.sensor_quality?.missing_signals?.length ? 'warn' : 'ok'}
            label="Missing critical checks"
            value={String(state?.sensor_quality?.missing_signals?.length ?? 0)}
            sub={summary.next}
            testid="inv5-tile-missing"
          />
        </StatGrid>

        {/* Section C: Plain-language investigation summary + Cross-page Page 4/2/3/6 links */}
        <Card
          title="Why might this be happening?"
          icon={FileSearch}
          sub="Plain-language root-cause synthesis separating supporting evidence, contradictions & missing data"
          right={<Pill tone={OVERALL_TONE[overall.state] || 'info'}>{overall.state}</Pill>}
        >
          <div className="tq-inv5-summary">
            <div>
              <p className="tq-inv5-what" data-testid="inv5-summary-what">{summary.what}</p>
              <p className="tq-small"><strong>Leading explanation:</strong> {summary.leading}</p>
              {summary.alternatives?.length > 0 && (
                <p className="tq-small tq-muted"><strong>Alternative explanations:</strong> {summary.alternatives.join(' · ')}</p>
              )}
              {state?.concurrent_fault_analysis?.multi_label_applicable && state.concurrent_fault_analysis.coexisting_count >= 2 && (
                <p className="tq-small" style={{ color: 'var(--tq-accent)' }}>
                  <strong>Coexisting domains (multi-label):</strong>{' '}
                  {state.concurrent_fault_analysis.coexisting_causes.map((c) => c.title).join(' + ')}
                </p>
              )}
              {summary.contradicting?.length > 0 && (
                <p className="tq-small" style={{ color: 'var(--tq-crit)' }}><strong>Contradicting evidence:</strong> {summary.contradicting[0]}</p>
              )}
              {summary.missing?.length > 0 && (
                <p className="tq-small" style={{ color: 'var(--tq-warn)' }}><strong>Missing evidence (not contradiction):</strong> {summary.missing.join(' · ')}</p>
              )}
              <div className="tq-inv5-meta-row" style={{ marginTop: 10 }}>
                {state?.incident_id && <Pill tone="warn">Incident {state.incident_id}</Pill>}
                {p4?.selected_recommendation_id && <Pill tone="info">Page 4 handover: {p4.selected_recommendation_id} (suspected only)</Pill>}
                {go && (
                  <>
                    <button type="button" className="tq-btn tq-btn-sm" onClick={() => go('diagnostics')}>View anomaly detection</button>
                    <button type="button" className="tq-btn tq-btn-sm" onClick={() => go('predictions')}>View failure prediction</button>
                    <button type="button" className="tq-btn tq-btn-sm" onClick={() => go('interventions')}>View action recommendations</button>
                    <button type="button" className="tq-btn tq-btn-sm" onClick={() => go('recovery')}>View recovery verification <ArrowRight size={13} /></button>
                  </>
                )}
              </div>
            </div>
            <div className="tq-inv5-side">
              <strong style={{ fontSize: 12 }}>What to check next</strong>
              <p className="tq-small" style={{ margin: 0 }}>{summary.next}</p>
              <div className="tq-small tq-muted">
                <strong>Calibration &amp; Bayesian honesty:</strong> {bayes.available ? bayes.note : bayes.reason}
              </div>
            </div>
          </div>
        </Card>

        {/* Section D & E: Competing Hypotheses (Master) + Interactive Fault Knowledge Graph */}
        <div className="tq-inv5-main">
          <Card
            title="Competing hypotheses"
            icon={Microscope}
            sub="Select any explanation to focus the fault graph, evidence matrix & next checks"
            right={<Pill tone="info">{hypotheses.length} active</Pill>}
          >
            {!hypotheses.length ? (
              <Empty>No competing hypotheses active.</Empty>
            ) : (
              <ul className="tq-inv5-hlist" data-testid="inv5-hypothesis-list">
                {hypotheses.map((h) => {
                  const sel = selectedHyp?.hypothesis_id === h.hypothesis_id;
                  return (
                    <li key={h.hypothesis_id}>
                      <button
                        type="button"
                        className={`tq-inv5-hitem ${sel ? 'is-selected' : ''}`}
                        onClick={() => selectHyp(h.hypothesis_id)}
                        data-testid={`inv5-hyp-${h.category}`}
                        aria-pressed={sel}
                      >
                        <div className="tq-inv5-hitem-top">
                          <span className="tq-inv5-hitem-rank">
                            <span className="tq-inv5-badge">#{h.rank}</span>
                            {h.title}
                          </span>
                          <Pill tone={STATUS_TONE[h.status] || 'info'}>{h.status}</Pill>
                        </div>
                        <p className="tq-small tq-muted" style={{ margin: 0 }}>{h.explanation}</p>
                        <div className="tq-inv5-scorebar" aria-hidden="true">
                          <div className="tq-inv5-scorefill" style={{ width: `${Math.round((h.support_score || 0) * 100)}%` }} />
                        </div>
                        <div className="tq-inv5-meta-row">
                          <Pill tone={h.qualitative_support === 'Strong support' ? 'warn' : (h.qualitative_support === 'Contradicted' ? 'off' : 'info')}>
                            {h.qualitative_support}
                          </Pill>
                          {online && (
                            <span className="tq-small tq-num">Support {numFmt(h.support_score, 2)}</span>
                          )}
                          {!physical && h.probability_calibrated && typeof h.calibrated_probability === 'number' && online && (
                            <Pill tone="sim">Sim Bayes p={numFmt(h.calibrated_probability, 2)}</Pill>
                          )}
                          {!physical && !h.probability_calibrated && typeof h.synthetic_posterior === 'number' && online && (
                            <Pill tone="info">Sim est {numFmt(h.synthetic_posterior, 2)} (uncalib)</Pill>
                          )}
                          <span className="tq-small tq-muted">
                            +{h.supporting_evidence?.length || 0} sup · −{h.contradicting_evidence?.length || 0} con · ?{h.missing_evidence?.length || 0} miss
                          </span>
                        </div>
                      </button>
                    </li>
                  );
                })}
              </ul>
            )}
          </Card>

          <FaultKnowledgeGraph
            graph={state?.knowledge_graph}
            selectedHypId={selectedHyp?.hypothesis_id}
            onSelectHyp={selectHyp}
            cp={cp}
            incidentId={state?.incident_id}
            physical={physical}
          />
        </div>

        {/* Section F: Interactive Diagnostic Evidence Matrix (shared Heatmap) */}
        <Card
          title="Interactive diagnostic evidence matrix"
          icon={Layers}
          sub={mat.scale_note || 'Comparing independent evidence groups across competing hypotheses'}
        >
          {!mat.rows?.length ? (
            <Empty>No hypotheses to compare yet.</Empty>
          ) : (
            <div data-testid="inv5-evidence-matrix">
              <Heatmap
                title="Hypothesis vs. evidence channel matrix"
                description={mat.scale_note}
                rows={mat.rows || []}
                columns={mat.columns || []}
                values={mat.values || []}
                unit=""
                domain={[-1, 1]}
                center={0}
                scale={SCALES.puor}
                provenance={physical ? 'DERIVED' : 'SIMULATED'}
                filename="torqva-evidence-matrix"
                onSelect={(cell) => {
                  const rIdx = (mat.rows || []).indexOf(cell.row);
                  const cIdx = (mat.columns || []).indexOf(cell.column);
                  const note = rIdx >= 0 && cIdx >= 0 ? mat.cell_notes?.[rIdx]?.[cIdx] : '';
                  const stCell = rIdx >= 0 && cIdx >= 0 ? mat.cell_states?.[rIdx]?.[cIdx] : '';
                  const hid = rIdx >= 0 ? mat.row_ids?.[rIdx] : null;
                  if (hid) setSelHypId(hid);
                  setMatCell({ ...cell, note, cell_state: stCell, hypothesis_id: hid });
                }}
                askCopilot={(cell) => cp?.ask(
                  { selection: { kind: 'evidence_matrix_cell', page: 'tests', ...cell }, incident: state?.incident_id || undefined },
                  `Explain diagnostic evidence cell "${cell.row} / ${cell.column}" (score ${cell.value ?? 'unavailable'}).`,
                )}
              />
              {matCell && (
                <div className="tq-inv5-inspect" style={{ marginTop: 10 }} data-testid="inv5-matrix-cell-detail">
                  <span>
                    <strong>{matCell.row}</strong> · {matCell.column} <Pill tone="info">{matCell.cell_state || 'CELL'}</Pill>:{' '}
                    {matCell.value != null ? numFmt(matCell.value, 2) : 'Unavailable / Missing (never treated as contradiction)'}
                    {matCell.note ? ` — ${matCell.note}` : ''}
                  </span>
                </div>
              )}
            </div>
          )}
        </Card>

        {/* Section G & H: Selected Hypothesis Deep Dive + Next Evidence & Method Library */}
        <div className="tq-inv5-grid2">
          <Card
            title={selectedHyp ? `Selected hypothesis: ${selectedHyp.title}` : 'Selected hypothesis evidence'}
            icon={ShieldAlert}
            sub={selectedHyp ? `${selectedHyp.hypothesis_id} · ${selectedHyp.category}` : 'Select a hypothesis above'}
            right={selectedHyp && (
              <div className="tq-inv5-meta-row">
                <Pill tone={STATUS_TONE[selectedHyp.status] || 'info'}>{selectedHyp.status}</Pill>
                {cp && (
                  <AskCopilot
                    selection={{
                      kind: 'hypothesis', page: 'tests', hypothesis_id: selectedHyp.hypothesis_id, label: selectedHyp.title,
                      qualitative_support: selectedHyp.qualitative_support, support_score: selectedHyp.support_score,
                    }}
                    incident={state?.incident_id || undefined}
                    label="Explain hypothesis"
                    testid="inv5-ask-hyp"
                  />
                )}
              </div>
            )}
          >
            {!selectedHyp ? (
              <Empty>Select a hypothesis from the list to inspect detailed supporting and contradicting evidence.</Empty>
            ) : (
              <div>
                <p className="tq-small">{selectedHyp.explanation}</p>
                {level !== 'beginner' && (
                  <p className="tq-small tq-muted"><strong>Engineering rationale:</strong> {selectedHyp.engineering_rationale}</p>
                )}

                <div className="tq-inv5-ev-grid">
                  <div className="tq-inv5-ev-box">
                    <h4>Supporting evidence ({selectedHyp.supporting_evidence?.length || 0})</h4>
                    {selectedHyp.supporting_evidence?.length ? (
                      <ul>
                        {selectedHyp.supporting_evidence.map((e, i) => (
                          <li key={i}>
                            {e.summary} <Pill tone="ok">{e.evidence_group.replaceAll('_', ' ')}</Pill> <ProvBadge kind={e.provenance} />
                          </li>
                        ))}
                      </ul>
                    ) : <span className="tq-muted">No active supporting observations.</span>}
                  </div>
                  <div className="tq-inv5-ev-box">
                    <h4>Contradicting &amp; missing ({selectedHyp.contradicting_evidence?.length || 0} / {selectedHyp.missing_evidence?.length || 0})</h4>
                    <ul>
                      {(selectedHyp.contradicting_evidence || []).map((e, i) => (
                        <li key={`c-${i}`} style={{ color: 'var(--tq-crit)' }}><strong>Contradicts:</strong> {e.summary}</li>
                      ))}
                      {(selectedHyp.missing_evidence || []).map((m, i) => (
                        <li key={`m-${i}`} style={{ color: 'var(--tq-warn)' }}><strong>Missing (neutral):</strong> {m}</li>
                      ))}
                      {!(selectedHyp.contradicting_evidence?.length) && !(selectedHyp.missing_evidence?.length) && (
                        <li className="tq-muted">No contradictions or missing items recorded.</li>
                      )}
                    </ul>
                  </div>
                </div>

                {level === 'engineer' && (
                  <div className="tq-inv5-ev-box" style={{ marginTop: 10 }} data-testid="inv5-engineer-detail">
                    <h4>Engineer verification details, dependencies &amp; Bayesian applicability</h4>
                    <ul>
                      <li><strong>Independent groups:</strong> {(selectedHyp.independent_evidence_groups || []).join(', ') || 'None'}</li>
                      <li><strong>Method &amp; priors:</strong> {selectedHyp.method_used} — {selectedHyp.prior_assumptions}</li>
                      {(selectedHyp.evidence_dependencies || []).map((dNote, i) => <li key={i}>{dNote}</li>)}
                      {(selectedHyp.limitations || []).map((lim, i) => <li key={`l-${i}`}><strong>Limitation:</strong> {lim}</li>)}
                      {selectedHyp.bayesian_detail && (
                        <li>
                          <strong>Simulation Bayes ({selectedHyp.bayesian_detail.model_version}):</strong> p={numFmt(selectedHyp.bayesian_detail.posterior_p, 3)}, status={selectedHyp.bayesian_detail.label}
                          {selectedHyp.bayesian_detail.ood ? ' · OUT-OF-DISTRIBUTION' : ''}
                          {selectedHyp.bayesian_detail.conflict ? ' · EVIDENCE CONFLICT' : ''}
                        </li>
                      )}
                    </ul>
                  </div>
                )}

                {selectedHyp.status !== 'CONFIRMED' && (
                  <Disclosure summary="Record independent verification confirmation (never automatic)" meta="Requires documented inspection or experimental ground truth">
                    <form onSubmit={submitConfirm} className="tq-inv5-form-grid" style={{ marginTop: 8 }}>
                      <label className="tq-inv5-field">
                        <strong>Verification source</strong>
                        <input className="tq-input" value={confSource} onChange={(e) => setConfSource(e.target.value)} placeholder="e.g. Bench coupling disassembly" disabled={!ctl || busy === 'confirm'} data-testid="inv5-conf-source" />
                      </label>
                      <label className="tq-inv5-field">
                        <strong>Evidence / Log reference</strong>
                        <input className="tq-input" value={confRef} onChange={(e) => setConfRef(e.target.value)} placeholder="e.g. Inspection log #24 / Sim truth" disabled={!ctl || busy === 'confirm'} data-testid="inv5-conf-ref" />
                      </label>
                      <label className="tq-inv5-field">
                        <strong>Notes</strong>
                        <input className="tq-input" value={confNotes} onChange={(e) => setConfNotes(e.target.value)} placeholder="Optional details" disabled={!ctl || busy === 'confirm'} />
                      </label>
                      <div style={{ display: 'flex', alignItems: 'end' }}>
                        <button type="submit" className="tq-btn tq-primary" disabled={!ctl || busy === 'confirm' || confSource.trim().length < 3 || confRef.trim().length < 3} data-testid="inv5-conf-submit">
                          <CheckCircle2 size={14} /> Document confirmation
                        </button>
                      </div>
                    </form>
                    {confBanner && <p className="tq-small" style={{ marginTop: 6, color: 'var(--tq-ok)' }}>Confirmed {confBanner.hypothesis_id} via documented reference.</p>}
                  </Disclosure>
                )}
              </div>
            )}
          </Card>

          <Card
            title="Next discriminating evidence &amp; methods"
            icon={GitBranch}
            sub="Checks that separate the top competing causes without operating the physical motor"
          >
            {nextPlan.length > 0 ? (
              <ul className="tq-list" style={{ marginBottom: 12 }} data-testid="inv5-next-plan">
                {nextPlan.map((p, i) => (
                  <li key={i} className="tq-small" style={{ marginBottom: 8 }}>
                    <strong>{p.action}</strong>
                    {p.expected_info_gain_nats != null && <> <Pill tone="sim">EIG {numFmt(p.expected_info_gain_nats, 2)} nats</Pill></>}
                    <div className="tq-muted">Separates: {(p.separates || []).join(' vs ')} · {p.rationale}</div>
                  </li>
                ))}
              </ul>
            ) : <Empty>No competing hypotheses requiring separation right now.</Empty>}

            <h4 className="tq-section-title" style={{ marginTop: 10 }}>Available analytical methods</h4>
            <ul className="tq-inv5-method-list tq-small" data-testid="inv5-methods-table">
              {methods.map((m) => (
                <li key={m.method_id} className="tq-inv5-method-item">
                  <div className="tq-inv5-method-head">
                    <strong>{m.name}</strong>
                    <Pill tone={m.applicable ? 'ok' : 'off'}>{m.status}</Pill>
                  </div>
                  <div className="tq-muted">{m.purpose}</div>
                  <div className="tq-small tq-muted">{m.limitations} <span className="tq-faint">({m.cost})</span></div>
                </li>
              ))}
            </ul>
          </Card>
        </div>

        {/* Bottom Interactive Sub-Workspace Tabs */}
        <Tabs
          label="Investigation deep workspaces"
          idBase="inv5-tabs"
          value={tab}
          onChange={setTab}
          tabs={[
            { key: 'revisions', label: 'Revision History & Temporal Sequence', count: revisions.length || undefined },
            { key: 'history', label: 'Similar Historical Cases', count: simCases.cases?.length || undefined },
            { key: 'observations', label: 'Operator Observations & Timeline', count: observations.length || undefined },
            { key: 'experiments', label: physical ? 'Diagnostic Experiments (Disabled Physically)' : 'Simulation Diagnostic Experiments' },
          ]}
        />

        {tab === 'revisions' && (
          <TabPanel tab="revisions" idBase="inv5-tabs">
            <div className="tq-inv5-grid2">
              <Card title="Initial vs. current hypothesis revision comparison" icon={History}>
                {initVsCur && (
                  <div className="tq-inv5-ev-box" style={{ marginBottom: 10 }} data-testid="inv5-init-vs-cur">
                    <strong>Initial leading:</strong> {initVsCur.initial_leading || '—'} ({initVsCur.initial_status || '—'}) <ArrowRight size={12} style={{ display: 'inline' }} />{' '}
                    <strong>Current leading:</strong> {initVsCur.current_leading || '—'} ({initVsCur.current_status || '—'}) · {initVsCur.revision_count} revision(s)
                  </div>
                )}
                {!revisions.length ? (
                  <Empty>Revisions record automatically whenever anomaly evidence, sensor availability, experiments, or operator observations materially alter hypotheses.</Empty>
                ) : (
                  <ul className="tq-list tq-small" data-testid="inv5-revisions-list">
                    {revisions.slice(0, 8).map((r) => (
                      <li key={r.revision_id} style={{ marginBottom: 6 }}>
                        <strong>{r.revision_id}</strong> ({clock(r.at)}, {r.trigger}): {(r.changes || []).join('; ')}
                      </li>
                    ))}
                  </ul>
                )}
              </Card>

              <Card title="Temporal onset &amp; precedence cues" icon={Activity} sub="Precedence suggests order of appearance; it never independently proves causation">
                {temporal.cues?.length ? (
                  <ul className="tq-list tq-small">
                    {temporal.cues.map((c, i) => <li key={i}>{c}</li>)}
                  </ul>
                ) : <Empty>{temporal.note || 'Collecting history to assess temporal ordering.'}</Empty>}
                {temporal.onsets?.length > 0 && (
                  <div className="tq-table-wrap" style={{ marginTop: 8 }}>
                    <table className="tq-table tq-small">
                      <thead><tr><th scope="col">Time</th><th scope="col">Shift</th><th scope="col">Observation</th></tr></thead>
                      <tbody>
                        {temporal.onsets.map((o, i) => (
                          <tr key={i}><td className="tq-num">{clock(o.t)}</td><td>{o.event}</td><td>{o.detail}</td></tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </Card>
            </div>
          </TabPanel>
        )}

        {tab === 'history' && (
          <TabPanel tab="history" idBase="inv5-tabs">
            <Card title="Similar historical sessions &amp; incidents" icon={FileSearch} sub={simCases.note}>
              {!simCases.cases?.length ? (
                <Empty>{simCases.note || 'No compatible historical sessions with >= 3 overlapping normalized channels.'}</Empty>
              ) : (
                <div className="tq-table-wrap" data-testid="inv5-similar-table">
                  <table className="tq-table tq-small">
                    <thead>
                      <tr>
                        <th scope="col">Case</th>
                        <th scope="col">Provenance</th>
                        <th scope="col">Similarity</th>
                        <th scope="col">Matching vs Different</th>
                        <th scope="col">Prior Conclusion &amp; Verified Outcome</th>
                        <th scope="col">Copilot</th>
                      </tr>
                    </thead>
                    <tbody>
                      {simCases.cases.map((c) => (
                        <tr key={c.case_id}>
                          <th scope="row">{c.case_id}</th>
                          <td><ProvBadge kind={c.verified_physical ? 'MEASURED' : (physical ? 'UNVERIFIED' : 'SIMULATED')} /> <span className="tq-muted">{c.provenance}</span></td>
                          <td className="tq-num">{numFmt(c.similarity_score, 3)} ({c.qualitative_match})</td>
                          <td>Match: {(c.matching_features || []).join(', ') || '—'} · Diff: {(c.different_features || []).join(', ') || '—'}</td>
                          <td>{c.previous_conclusion} <Pill tone={c.verified_outcome === 'RECOVERED' ? 'ok' : 'off'}>{c.verified_outcome}</Pill></td>
                          <td>
                            {cp && (
                              <AskCopilot
                                selection={{ kind: 'historical_case', page: 'tests', case_id: c.case_id, similarity_score: c.similarity_score, label: c.previous_conclusion }}
                                label="Ask"
                              />
                            )}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </Card>
          </TabPanel>
        )}

        {tab === 'observations' && (
          <TabPanel tab="observations" idBase="inv5-tabs">
            <div className="tq-inv5-grid2">
              <Card title="Record operator investigation observation" icon={Microscope} sub="Logged with OPERATOR_REPORTED provenance; never treated as measured telemetry or automatic proof">
                <form onSubmit={submitObservation} className="tq-inv5-form-grid">
                  <label className="tq-inv5-field">
                    <strong>Category</strong>
                    <select className="tq-input" value={obsCat} onChange={(e) => setObsCat(e.target.value)} data-testid="inv5-obs-cat">
                      {OBS_CATEGORIES.map(([k, lbl]) => <option key={k} value={k}>{lbl}</option>)}
                    </select>
                  </label>
                  <label className="tq-inv5-field">
                    <strong>Inspection observation</strong>
                    <input className="tq-input" value={obsText} onChange={(e) => setObsText(e.target.value)} placeholder="Describe coupling drag, rattle, wiring, fan airflow…" data-testid="inv5-obs-input" />
                  </label>
                  <div style={{ display: 'flex', alignItems: 'end' }}>
                    <button type="submit" className="tq-btn tq-primary" disabled={!ctl || busy === 'observe' || obsText.trim().length < 3} data-testid="inv5-obs-submit">
                      Record observation
                    </button>
                  </div>
                </form>
                {obsBanner && <p className="tq-small" style={{ marginTop: 8, color: 'var(--tq-ok)' }}>Saved {obsBanner.observation_id} ({obsBanner.provenance}) and re-evaluated hypotheses.</p>}
                {observations.length > 0 && (
                  <ul className="tq-list tq-small" style={{ marginTop: 10 }} data-testid="inv5-obs-list">
                    {observations.slice(0, 6).map((o) => (
                      <li key={o.observation_id}><strong>{o.observation_id}</strong> ({o.category.replaceAll('_', ' ')}, {clock(o.at)}): {o.observation}</li>
                    ))}
                  </ul>
                )}
              </Card>

              <DiagnosticTimeline
                title="Investigation event timeline"
                description="Chronological creation, hypothesis revisions, observations & experiments"
                events={state?.timeline || []}
                height={230}
                filename="torqva-investigation-timeline"
                askCopilot={cp ? (ev) => cp.ask({ selection: { kind: 'timeline_event', page: 'tests', ...ev } }, `Explain investigation event "${ev.label}".`) : undefined}
              />
            </div>
          </TabPanel>
        )}

        {tab === 'experiments' && (
          <TabPanel tab="experiments" idBase="inv5-tabs">
            {physical ? (
              <AlertPanel tone="info" icon={ShieldCheck} title="Active Physical Diagnostic Tests Disabled" testid="inv5-phys-exp-disabled">
                Controlled speed-step, thermal-hold, coast-down, and frequency sweep test commands are disabled in Physical Mode during this stage. Switch to Simulation Mode to exercise simulated active diagnostic experiments on a copied simulator.
              </AlertPanel>
            ) : (
              <div className="tq-stack">
                <Card
                  title="Run single simulation diagnostic experiment (simulator copy)"
                  icon={FlaskConical}
                  sub="Updates Page 5 posterior, revisions, and timeline without mutating the active live simulation run"
                  right={<ProvBadge kind="SIMULATED" />}
                >
                  <div className="tq-inv5-meta-row">
                    <label className="tq-inline" style={{ fontSize: 12.5 }}>
                      Experiment pattern:
                      <select className="tq-input" value={simPat} onChange={(e) => setSimPat(e.target.value)} data-testid="inv5-exp-pattern">
                        <option value="T1">T1 — Speed-step response (down to 70%)</option>
                        <option value="T3">T3 — Thermal-hold response (300 s sim)</option>
                        <option value="T4">T4 — Coast-down decay (40 s sim)</option>
                        <option value="ADAPTIVE">ADAPTIVE — Most informative sequence</option>
                      </select>
                    </label>
                    <button type="button" className="tq-btn tq-primary" onClick={runSimExperiment} disabled={!ctl || !online || busy === 'experiment'} data-testid="inv5-exp-run">
                      {busy === 'experiment' ? <Loader2 size={14} className="tq-spin" /> : <FlaskConical size={14} />}
                      Run on simulator copy
                    </button>
                  </div>
                  {expBanner && (
                    <div className="tq-inv5-ev-box" style={{ marginTop: 10 }} data-testid="inv5-exp-result">
                      <strong>{expBanner.experiment_id} ({expBanner.pattern})</strong> <Pill tone={expBanner.status === 'COMPLETED' ? 'ok' : 'warn'}>{expBanner.status}</Pill>: {expBanner.reason}
                    </div>
                  )}
                </Card>

                {simWorkbenchNode && (
                  <Disclosure summary="Full Simulation Workbench Sequence & Adaptive Planner" meta="Custom multi-step speed profiles & adaptive planner on simulator copy" testid="inv5-sim-workbench-disclosure">
                    {simWorkbenchNode}
                  </Disclosure>
                )}
              </div>
            )}
          </TabPanel>
        )}

        <Disclosure summary="Page 6 Recovery Verification Handover Preview (page6-investigation-outcome-v1)" meta={p6.hypothesis_id ? `Hypothesis ${p6.hypothesis_id} (${p6.hypothesis_status})` : 'No active hypothesis'}>
          <div className="tq-inv5-ev-box" data-testid="inv5-page6-handover">
            <div><strong>Investigation:</strong> {p6.investigation_id || '—'} · <strong>Hypothesis:</strong> {p6.hypothesis_id || '—'} ({p6.hypothesis_status}) · <strong>Verification required:</strong> {String(p6.verification_required)}</div>
            <div className="tq-muted" style={{ marginTop: 4 }}>Remaining uncertainty: {(p6.remaining_uncertainty || []).join('; ')}</div>
            {go && <button type="button" className="tq-btn tq-btn-sm" style={{ marginTop: 8 }} onClick={() => go('recovery')}>Open Recovery Verification <ArrowRight size={13} /></button>}
          </div>
        </Disclosure>
      </div>
    </>
  );
}
