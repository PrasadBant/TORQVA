// Page 5 — Diagnostic Investigation workspace: dynamic competing fault hypotheses,
// dependency-aware multisensor & temporal reasoning, signed evidence matrix, operator observations
// (confirm, exclude, note logging), investigation history, demoted fault knowledge graph & Bayesian
// methodology disclosures, and isolated simulation diagnostic experiments (zero physical hardware writes).
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import AcousticLevelsNote from '../../shared/AcousticLevelsNote.jsx';
import EdgeEvidence from '../../shared/EdgeEvidence.jsx';
import {
  Activity, AlertTriangle, ArrowRight, Ban, CheckCircle2, Compass, Download, Expand,
  FileSearch, FlaskConical, GitBranch, History, Layers, ListChecks,
  Loader2, LocateFixed, Microscope, Minus, Network, Plus, RefreshCw, Search,
  ShieldAlert, ShieldCheck, Table2, WifiOff,
} from 'lucide-react';
import { api } from '../../shared/api.js';
import { downloadText, downloadJson } from '../../shared/download.js';
import {
  AlertPanel, Card, Empty, ErrorBox, PageHead, Pill, ProvBadge,
  StatGrid, StatTile, Tabs, TabPanel, canControl, fmt,
} from '../../components/components.jsx';
import { AskCopilot, useCopilot } from '../../shared/copilot/Copilot.jsx';
import { DiagnosticTimeline, Heatmap } from '../../shared/viz/charts.jsx';
import { SCALES, colorAt } from '../../shared/viz/scale.js';
import { CAUSE_STATUS_KEY, MATRIX_LEGEND, causeStatus, cellState } from './causeStatus.js';
import {
  AdvancedDisclosure, AnalysisStatusBar, ChartGuide, ConclusionBanner, GuidedNextStep, RelatedPagesBar,
  TermHelp, WorkspaceSection, getAnalysisContext, useAnalysisContext, useGuidedAnalysis,
} from '../../shared/IntelligenceWorkspace.jsx';
import { Assessment, EngineeringSection, EvidenceSource, Expand as ExpandSection, Measure, MeasureGrid } from '../../shared/v2/blocks.jsx';

const MIN_GAP_MS = 2500;

const STATUS_TONE = {
  CONFIRMED: 'ok',
  STRONGLY_SUPPORTED: 'warn',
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

const toConclusionTone = (t) => (['ok', 'warn', 'crit', 'info'].includes(t) ? t : 'neutral');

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
    edges.forEach((e) => {
      if (s.has(e.target)) s.add(e.source);
    });
    return s;
  }, [focusSel, selNode, selEdge, selectedHypId, edges]);

  const nodeMap = useMemo(() => Object.fromEntries(nodes.map((n) => [n.id, n])), [nodes]);
  const baseW = graph?.width || 1120;
  const baseH = graph?.height || 400;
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
            <label className="tq-inline" style={{ display: 'inline-flex', flexDirection: 'row', alignItems: 'center', gap: 8, fontSize: 'var(--tq-fs-desc)' }}>
              <Search size={15} aria-hidden="true" />
              <input className="tq-input" style={{ minWidth: 180, width: 'auto', minHeight: 'var(--tq-ctrl-h-sm)', padding: '6px 12px' }} placeholder="Search nodes…" aria-label="Search graph nodes" value={search} onChange={(e) => setSearch(e.target.value)} data-testid="inv5-graph-search" />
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
              <text x="90" y="16" textAnchor="middle" className="tq-inv5-col-head">Anomalies / Checks</text>
              <text x="295" y="16" textAnchor="middle" className="tq-inv5-col-head">Signals &amp; Derived</text>
              <text x="520" y="16" textAnchor="middle" className="tq-inv5-col-head">Evidence &amp; Missing</text>
              <text x="745" y="16" textAnchor="middle" className="tq-inv5-col-head">Competing Causes</text>
              <text x="965" y="16" textAnchor="middle" className="tq-inv5-col-head">Next Check / History</text>

              {visibleEdges.map((e) => {
                const a = nodeMap[e.source];
                const b = nodeMap[e.target];
                if (!a || !b) return null;
                const x1 = a.x + 89;
                const y1 = a.y;
                const x2 = b.x - 89;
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
                      <text x={mx} y={(y1 + y2) / 2 - 5} textAnchor="middle" className="tq-inv5-edge-label">{e.label.slice(0, 18)}</text>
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
                    transform={`translate(${n.x - 89}, ${n.y - 24})`}
                    onClick={() => {
                      setSelNode(n);
                      setSelEdge(null);
                      if (n.type === 'candidate_hypothesis' && n.hypothesis_id) onSelectHyp?.(n.hypothesis_id);
                    }}
                    data-testid={`inv5-node-${n.id}`}
                  >
                    <rect width="178" height="48" rx="9" />
                    <text x="11" y="19" className="tq-inv5-node-title">{(n.label || '').slice(0, 22)}</text>
                    <text x="11" y="37" className="tq-inv5-node-sub">
                      {n.type === 'candidate_hypothesis'
                        ? `${n.qualitative_support || ''} (${numFmt(n.support_score, 2)})`.slice(0, 24)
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

        <ChartGuide
          title="How to read the fault knowledge graph"
          shows="Five columns linking observed anomalies, sensor signals & derived features, supporting/contradicting/missing evidence, competing causes, and next checks."
          howToRead="Read left to right. Green solid edges support a hypothesis, red dashed edges contradict it, amber dashed edges mark missing checks (neutral, never contradiction), and grey dotted edges mark derived non-independent features."
          reading={selectedHypId ? `Focused on hypothesis ${selectedHypId} and its connected evidence` : 'Select any node, edge, or hypothesis to isolate connected evidence'}
          limitations="Represents multi-sensor associations and evidence dependencies only—never unverified causal proof."
          onExplain={cp ? () => cp.ask(
            { selection: { kind: 'fault_knowledge_graph', page: 'tests', hypothesis_id: selectedHypId || undefined }, incident: incidentId || undefined },
            'Explain the fault knowledge graph node columns, edge colors, and why missing evidence is not treated as a contradiction.',
          ) : undefined}
        />

        {(selNode || selEdge) && (
          <div className="tq-inv5-inspect" data-testid="inv5-graph-selection">
            <div>
              {selNode ? (
                <>
                  <strong>{selNode.label}</strong> <Pill tone="info">{selNode.type.replaceAll('_', ' ')}</Pill>
                  {selNode.provenance && <> <EvidenceSource kind={selNode.provenance} /></>}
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

  const [state, setState] = useState(null);
  const [err, setErr] = useState(null);
  const [busy, setBusy] = useState(null);
  const [selHypId, setSelHypId] = useState(null);
  const [methodPick, setMethodPick] = useState('auto');
  const [tab, setTab] = useState('evidence');
  const [matCell, setMatCell] = useState(null);

  // Operator observation & quick confirmation/exclusion state
  const [obsCat, setObsCat] = useState('visual_inspection');
  const [obsText, setObsText] = useState('');
  const [obsBanner, setObsBanner] = useState(null);
  const [showConfirmForm, setShowConfirmForm] = useState(false);

  // Documented hypothesis confirmation form
  const [confSource, setConfSource] = useState('');
  const [confRef, setConfRef] = useState('');
  const [confNotes, setConfNotes] = useState('');
  const [confBanner, setConfBanner] = useState(null);

  // Simulation experiment state
  const [simPat, setSimPat] = useState('T1');
  const [expBanner, setExpBanner] = useState(null);

  const [analysisCtx, setAnalysisCtx] = useAnalysisContext(mode);
  const ctxIncidentRef = useRef(getAnalysisContext(mode)?.incidentId || '');
  ctxIncidentRef.current = analysisCtx?.incidentId || '';

  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => { alive.current = false; };
  }, []);

  // Ensure physical mode never remains on an omitted experiments tab
  useEffect(() => {
    if (physical && tab === 'experiments') setTab('evidence');
  }, [physical, tab]);

  const load = useCallback(async () => {
    try {
      const s = await api.invState(mode, ctxIncidentRef.current || '');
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

  // Sync mode-isolated incidentId, sessionId, and focusLabel cleanly without render loops
  useEffect(() => {
    if (!state) return;
    const patch = {};
    if (state.incident_id && analysisCtx?.incidentId !== state.incident_id) patch.incidentId = state.incident_id;
    if (state.session_id && analysisCtx?.sessionId !== state.session_id) patch.sessionId = state.session_id;
    if (selectedHyp?.title) {
      const focus = `Hypothesis: ${selectedHyp.title}`;
      if (analysisCtx?.focusLabel !== focus) patch.focusLabel = focus;
    }
    if (analysisCtx?.sourcePage !== 'tests') patch.sourcePage = 'tests';
    if (Object.keys(patch).length > 0) setAnalysisCtx(patch);
  }, [state, selectedHyp?.title, analysisCtx?.incidentId, analysisCtx?.sessionId, analysisCtx?.focusLabel, analysisCtx?.sourcePage, setAnalysisCtx]);

  const runInvestigateCb = useCallback(async ({ setPhase }) => {
    setPhase('collecting');
    const res = await api.invRun(mode, {
      method: methodPick === 'auto' ? null : methodPick,
      incident_id: ctxIncidentRef.current || state?.incident_id || undefined,
      objective: `Manual ${methodPick} investigation`,
    });
    if (!res || typeof res !== 'object' || !res.overall) {
      throw new Error('The backend returned an incomplete root-cause investigation.');
    }
    setPhase('analysing');
    if (alive.current) {
      setState(res);
      setErr(null);
      setSelHypId(res.selected_hypothesis_id);
    }
    const lead = (res.hypotheses || []).find((h) => h.hypothesis_id === res.selected_hypothesis_id) || (res.hypotheses || [])[0] || null;
    setAnalysisCtx({
      ...(res.incident_id ? { incidentId: res.incident_id } : {}),
      ...(res.session_id ? { sessionId: res.session_id } : {}),
      ...(lead ? { hypothesisId: lead.hypothesis_id, focusLabel: `Hypothesis: ${lead.title}` } : {}),
      sourcePage: 'tests',
    });
    const missCount = (res.sensor_quality?.missing_signals || []).length + (res.sensor_quality?.stale_signals || []).length;
    return {
      status: !res.online ? 'insufficient' : (missCount > 0 ? 'partial' : 'completed'),
      incidentId: res.incident_id || ctxIncidentRef.current || null,
      outcome: lead?.status || res.overall.state,
      summary: lead?.title || res.overall.label,
      source: physical ? 'DERIVED' : 'SIMULATED',
    };
  }, [mode, methodPick, state?.incident_id, physical, setAnalysisCtx]);

  const guided = useGuidedAnalysis({ mode, stageKey: 'rootCause', onRun: runInvestigateCb });

  const runInvestigateNow = async () => {
    if (busy === 'investigate' || guided.isRunning) return;
    setBusy('investigate');
    try {
      await guided.run();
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

  const recordObsPayload = async (category, observation, targetHypId) => {
    if (!ctl || observation.trim().length < 3) return;
    setBusy('observe');
    setObsBanner(null);
    try {
      const res = await api.invObserve(mode, {
        category,
        observation: observation.trim(),
        target_hypothesis_id: targetHypId || null,
        incident_id: state?.incident_id || ctxIncidentRef.current || null,
        idempotency_key: `${mode}-obs-${category}-${Math.floor(Date.now() / 3000)}`,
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

  const submitObservation = async (e) => {
    e.preventDefault();
    await recordObsPayload(obsCat, obsText, selectedHyp?.hypothesis_id);
  };

  const excludeSelectedHyp = async () => {
    if (!ctl || !selectedHyp) return;
    const reason = obsText.trim()
      ? `Operator excluded ${selectedHyp.title}: ${obsText.trim()}`
      : `Operator inspection excluded ${selectedHyp.title} (${selectedHyp.hypothesis_id})`;
    await recordObsPayload('maintenance_note', reason, selectedHyp.hypothesis_id);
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
        setShowConfirmForm(false);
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
  // The leading cause the headline names; the hypothesis the user has selected belongs to the selection panel.
  const leadHyp = hypotheses.find((h) => h.title && String(summary.leading || '').startsWith(h.title)) || null;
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

  const coexistingText = state?.concurrent_fault_analysis?.multi_label_applicable && state.concurrent_fault_analysis.coexisting_count >= 2
    ? ` · Coexisting domains: ${state.concurrent_fault_analysis.coexisting_causes.map((c) => c.title).join(' + ')}`
    : '';

  const conclusionReliability = physical
    ? (state?.calibration_readiness?.physical_probability_calibrated
      ? 'Physical priors calibrated across verified sessions.'
      : `Uncalibrated qualitative support (${bayes.reason || 'no physical Bayesian priors'}) — missing sensors stay neutral.`)
    : (bayes.available
      ? `Simulation Bayes posterior (${bayes.top || 'active'}: ${bayes.label || 'evaluated'}) — synthetic copy only.`
      : `Simulation qualitative support (${bayes.reason || 'uncalibrated'}).`);

  const topMargin = useMemo(() => {
    if (hypotheses.length < 2) return null;
    const s1 = hypotheses[0]?.support_score;
    const s2 = hypotheses[1]?.support_score;
    if (typeof s1 === 'number' && typeof s2 === 'number' && Number.isFinite(s1) && Number.isFinite(s2)) {
      return s1 - s2;
    }
    return null;
  }, [hypotheses]);

  const primaryCheck = nextPlan[0] || null;
  const embeddedSimWorkbench = useMemo(() => {
    if (!simWorkbenchNode) return null;
    return React.isValidElement(simWorkbenchNode)
      ? React.cloneElement(simWorkbenchNode, { embedded: true })
      : simWorkbenchNode;
  }, [simWorkbenchNode]);

  const viewTabs = useMemo(() => {
    const base = [
      { key: 'evidence', label: 'Cause Ranking & Evidence', count: hypotheses.length || undefined },
      { key: 'history', label: 'Investigation History', count: (revisions.length + (simCases.cases?.length || 0) + observations.length) || undefined },
    ];
    if (!physical) {
      base.push({ key: 'experiments', label: 'Simulation Experiments' });
    }
    return base;
  }, [physical, hypotheses.length, revisions.length, simCases.cases, observations.length]);

  const matrixCard = (
    <Card
      title="Evidence matrix"
      icon={Layers}
      sub={mat.scale_note || 'Comparing independent evidence channels across competing causes'}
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
          <ul className="dv2-key" data-testid="inv5-matrix-legend" aria-label="Evidence matrix colour key">
            {MATRIX_LEGEND.map((k) => (
              <li key={k.label} title={k.meaning}>
                <i className="dv2-key-swatch" style={k.u == null ? { background: 'transparent', border: '1px dashed var(--tq-muted)' } : { background: colorAt(SCALES.puor, k.u) }} aria-hidden="true" />
                <strong>{k.label}</strong> <span className="tq-muted">{k.meaning}</span>
              </li>
            ))}
          </ul>
          <ChartGuide
            title="How to read the evidence matrix"
            shows="Cross-tabulates each competing hypothesis (rows) against independent sensor and diagnostic evidence channels (columns)."
            howToRead="Positive scores (+1) support the cause, negative scores (−1) contradict it, 0 is neutral, and blank cells mark missing or unavailable measurements."
            reading={matCell ? `Selected: ${matCell.row} · ${matCell.column} (${cellState(matCell.cell_state).label})` : 'Click any cell to inspect its evidence note and focus the matching hypothesis'}
            limitations="Missing cells never reduce confidence into a contradiction; derived channels share dependency weights."
            onExplain={cp ? () => cp.ask(
              { selection: { kind: 'evidence_matrix', page: 'tests', hypothesis_id: selectedHyp?.hypothesis_id }, incident: state?.incident_id || undefined },
              'Explain how to interpret the hypothesis vs. evidence channel matrix and why blank cells differ from contradictions.',
            ) : undefined}
          />
          {matCell && (
            <div className="tq-inv5-inspect" style={{ marginTop: 10 }} data-testid="inv5-matrix-cell-detail">
              <span>
                <strong>{matCell.row}</strong> · {matCell.column} <Pill tone="info">{cellState(matCell.cell_state).label}</Pill>:{' '}
                {matCell.value != null ? numFmt(matCell.value, 2) : 'Unavailable / Missing (never treated as contradiction)'}
                {matCell.note ? ` — ${matCell.note}` : ''}
                <span className="tq-muted"> {cellState(matCell.cell_state).meaning}</span>
              </span>
            </div>
          )}
        </div>
      )}
    </Card>
  );

  // View solutions: carry the incident and the selected cause as identifiers; Action Recommendations re-reads its own records.
  const goSolutions = go ? () => {
    setAnalysisCtx({ incidentId: state?.incident_id || analysisCtx?.incidentId || null, hypothesisId: selectedHyp?.hypothesis_id || null, focusLabel: selectedHyp?.title || analysisCtx?.focusLabel || null, sourcePage: 'tests' });
    go('interventions');
  } : undefined;

  return (
    <>
      <PageHead
        title="Root Cause Analysis"
        sub="Identify the most likely reason and the evidence behind it."
        right={(
          <div className="tq-inv5-head-actions">
            <ProvBadge kind={physical ? 'MEASURED' : 'SIMULATED'} />
            <button type="button" className="tq-btn tq-primary" onClick={runInvestigateNow} disabled={busy === 'investigate' || guided.isRunning} data-testid="inv5-run-now">
              {busy === 'investigate' || guided.isRunning ? <Loader2 size={14} className="tq-spin" /> : <Microscope size={14} />}
              {busy === 'investigate' || guided.isRunning ? 'Finding root cause…' : 'Find Root Cause'}
            </button>
            <button type="button" className="tq-btn" onClick={exportReport} data-testid="inv5-export-report">
              <Download size={14} /> Report JSON
            </button>
            {cp && (
              <AskCopilot
                selection={{ kind: 'page', page: 'tests', label: 'Root Cause Analysis overview', summary: summary.what, detail: summary.leading }}
                incident={state?.incident_id || undefined}
                label="Ask Copilot"
                testid="inv5-ask-page"
              />
            )}
          </div>
        )}
      />

      <div className="tq-inv5 dv2" data-testid="investigation-page" data-mode={mode}>
        <AnalysisStatusBar
          status={guided.status}
          durationMs={guided.durationMs}
          completedAt={guided.completedAt}
          source={physical ? 'Multisensor & FFT/acoustic' : 'Simulation causal + Bayes'}
          dataQuality={state?.sensor_quality ? `${(state.sensor_quality.missing_signals || []).length} missing · ${(state.sensor_quality.stale_signals || []).length} stale` : null}
          contextLabel={state?.incident_id || analysisCtx?.incidentId ? `Incident ${state?.incident_id || analysisCtx.incidentId}` : null}
          error={guided.error}
          onCancel={guided.cancel}
          onAnalyzeAgain={runInvestigateNow}
        />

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

        <Assessment tone={toConclusionTone(OVERALL_TONE[overall.state] || overall.tone) === 'neutral' ? (overall.tone === 'off' ? 'off' : 'neutral') : toConclusionTone(OVERALL_TONE[overall.state] || overall.tone)}
          state={overall.state} testid="inv5-conclusion-banner" title={overall.label || 'Root cause analysis summary'}>
          {summary.what}{/[^.!?…\s]$/.test(String(summary.what || '')) ? '.' : ''}{' '}
          {summary.leading
            ? `Most likely: ${summary.leading}${summary.alternatives?.length ? `; also possible: ${summary.alternatives.join(', ')}` : ''}${coexistingText}. `
            : 'The sensor channels and competing explanations are being evaluated. '}
          {conclusionReliability}
        </Assessment>

        {physical && state?.sensor_quality?.audio_clipping && (
          <AlertPanel tone="warn" title="Acoustic channel clipping detected">
            INMP441 audio clipping detected — uncalibrated dBFS frames are treated as low-quality context only.
          </AlertPanel>
        )}

        <MeasureGrid cols={4} label="Root cause analysis summary">
          <Measure testid="inv5-tile-leading" label="Most likely cause" value={leadHyp?.title || (state ? (summary.leading && summary.leading !== '—' ? summary.leading : 'Not determined') : 'Evaluating')}
            tone={leadHyp && (STATUS_TONE[leadHyp.status] === 'warn' || STATUS_TONE[leadHyp.status] === 'crit') ? STATUS_TONE[leadHyp.status] : undefined}
            note={`${hypotheses.length} possible cause(s)${state?.investigation_id ? ` · ${state.investigation_id}` : ''}`} />
          <Measure testid="inv5-tile-confidence" label="How well it is supported" value={leadHyp ? String(leadHyp.qualitative_support || causeStatus(leadHyp.status).label) : 'Pending'}
            note={`${leadHyp ? `support score ${numFmt(leadHyp.support_score, 2)} (not a probability) · ` : ''}${topMargin !== null ? `margin ${numFmt(topMargin, 2)} over #2 · ` : ''}${leadHyp?.independent_evidence_groups?.length || 0} independent evidence group(s)${!physical && bayes.available ? ` · Sim Bayes: ${bayes.label}` : ''}`} />
          <Measure testid="inv5-tile-next" label="Next distinguishing check" value={primaryCheck?.action || summary.next || 'Continue monitoring'}
            tone={(state?.sensor_quality?.missing_signals?.length || state?.sensor_quality?.stale_signals?.length || state?.sensor_quality?.degraded?.length) ? 'warn' : undefined}
            note={`${state?.sensor_quality?.missing_signals?.length ? `${state.sensor_quality.missing_signals.length} missing sensor(s)` : state?.sensor_quality?.stale_signals?.length ? `${state.sensor_quality.stale_signals.length} stale channel(s)` : state?.sensor_quality?.degraded?.length ? `${state.sensor_quality.degraded.length} degraded channel(s)` : 'Primary channels active'}${primaryCheck?.separates?.length ? ` · separates ${primaryCheck.separates.join(' vs ')}` : ''}`} />
          <Measure testid="inv5-tile-incident" label="Problem under investigation" value={state?.incident_id || 'None open'} note={p4?.selected_recommendation_id ? `Action ref: ${p4.selected_recommendation_id}` : 'No corrective action linked yet'} />
        </MeasureGrid>

        <div className="tq-inv5-main" data-testid="inv5-upper">
                  <Card
                    title="Competing hypotheses"
                    icon={Microscope}
                    sub="Select a possible cause to inspect its evidence"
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
                                  <Pill tone={STATUS_TONE[h.status] || 'info'} title={causeStatus(h.status).meaning}>{causeStatus(h.status).label}</Pill>
                                </div>
                                <p className="tq-small tq-muted" style={{ margin: 0 }}>{h.explanation}</p>
                                <div className="tq-inv5-scorebar" aria-hidden="true">
                                  <div className="tq-inv5-scorefill" style={{ width: `${Math.round((h.support_score || 0) * 100)}%` }} />
                                </div>
                                <div className="tq-inv5-meta-row">
                                  <Pill tone={h.qualitative_support === 'Strong support' ? 'warn' : (h.qualitative_support === 'Contradicted' ? 'off' : 'info')}>
                                    {h.qualitative_support}
                                  </Pill>
                                  {online && <span className="tq-small tq-num">Support {numFmt(h.support_score, 2)}</span>}
                                  {!physical && h.probability_calibrated && typeof h.calibrated_probability === 'number' && online && (
                                    <Pill tone="sim">Sim Bayes p={numFmt(h.calibrated_probability, 2)}</Pill>
                                  )}
                                  {!physical && !h.probability_calibrated && typeof h.synthetic_posterior === 'number' && online && (
                                    <Pill tone="info">Simulation estimate {numFmt(h.synthetic_posterior, 2)} (not calibrated)</Pill>
                                  )}
                                  <span className="tq-small tq-muted">
                                    Evidence: {h.supporting_evidence?.length || 0} supporting · {h.contradicting_evidence?.length || 0} contradicting · {h.missing_evidence?.length || 0} missing
                                  </span>
                                </div>
                              </button>
                            </li>
                          );
                        })}
                      </ul>
                    )}
                    <ExpandSection title="What the status words mean" summary="Suspected, supported, confirmed, contradicted, insufficient evidence" testid="inv5-status-key">
                      <ul className="dv2-key is-stacked">
                        {CAUSE_STATUS_KEY.map((k) => (
                          <li key={k.label}><Pill tone={k.tone}>{k.label}</Pill> <span className="tq-muted">{k.meaning}</span></li>
                        ))}
                      </ul>
                    </ExpandSection>
                  </Card>

              <div className="dv2-col">
                <Card
                  title={selectedHyp ? `Selected hypothesis: ${selectedHyp.title}` : 'Selected hypothesis evidence'}
                  icon={ShieldAlert}
                  sub={selectedHyp ? `${selectedHyp.hypothesis_id} · ${selectedHyp.category}` : 'Select a hypothesis above'}
                  right={selectedHyp && (
                    <div className="tq-inv5-meta-row">
                      <Pill tone={STATUS_TONE[selectedHyp.status] || 'info'} title={causeStatus(selectedHyp.status).meaning}>{causeStatus(selectedHyp.status).label}</Pill>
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
                      {selectedHyp.engineering_rationale && (
                        <p className="tq-small tq-muted"><strong>Engineering rationale:</strong> {selectedHyp.engineering_rationale}</p>
                      )}

                      <div className="tq-inv5-ev-grid">
                        <div className="tq-inv5-ev-box">
                          <h4>Supporting evidence ({selectedHyp.supporting_evidence?.length || 0})</h4>
                          {selectedHyp.supporting_evidence?.length ? (
                            <ul>
                              {selectedHyp.supporting_evidence.map((e, i) => (
                                <li key={i}>
                                  {e.summary} <Pill tone="ok">{e.evidence_group.replaceAll('_', ' ')}</Pill> <EvidenceSource kind={e.provenance} />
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

                      <div style={{ marginTop: 12 }}>
                        <h4 className="tq-section-title">Next distinguishing checks</h4>
                        {nextPlan.length > 0 ? (
                          <ul className="tq-list" data-testid="inv5-next-plan">
                            {nextPlan.map((p, i) => (
                              <li key={i} className="tq-small" style={{ marginBottom: 6 }}>
                                <strong>{p.action}</strong>
                                {p.expected_info_gain_nats != null && <> <Pill tone="sim">EIG {numFmt(p.expected_info_gain_nats, 2)} nats</Pill></>}
                                <div className="tq-muted">Separates: {(p.separates || []).join(' vs ')} · {p.rationale}</div>
                              </li>
                            ))}
                          </ul>
                        ) : <p className="tq-small tq-muted">No competing hypotheses requiring separation right now.</p>}
                      </div>
                    </div>
                  )}
                </Card>

                {/* Directly accessible Operator Observations: Confirm, Exclude, Note submission */}
                <Card
                  title="Operator observations & verification"
                  icon={Microscope}
                  sub="Confirm, exclude, or log field inspection notes (OPERATOR_REPORTED provenance; never automatic motor actuation)"
                  right={selectedHyp && (
                    <div className="tq-inv5-meta-row">
                      {selectedHyp.status !== 'CONFIRMED' && (
                        <button
                          type="button"
                          className="tq-btn tq-btn-sm"
                          onClick={() => setShowConfirmForm((v) => !v)}
                          disabled={!ctl}
                          aria-expanded={showConfirmForm}
                          data-testid="inv5-btn-confirm"
                        >
                          <CheckCircle2 size={13} aria-hidden="true" /> Confirm
                        </button>
                      )}
                      <button
                        type="button"
                        className="tq-btn tq-btn-sm"
                        onClick={excludeSelectedHyp}
                        disabled={!ctl || !selectedHyp || busy === 'observe'}
                        data-testid="inv5-btn-exclude"
                      >
                        <Ban size={13} aria-hidden="true" /> Exclude
                      </button>
                    </div>
                  )}
                >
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

                  {selectedHyp && selectedHyp.status !== 'CONFIRMED' && showConfirmForm && (
                    <div className="tq-inv5-ev-box" style={{ marginTop: 12 }} data-testid="inv5-confirm-panel">
                      <h4>Document independent confirmation for {selectedHyp.hypothesis_id}</h4>
                      <form onSubmit={submitConfirm} className="tq-inv5-form-grid">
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
                    </div>
                  )}
                  {confBanner && <p className="tq-small" style={{ marginTop: 8, color: 'var(--tq-ok)' }}>Confirmed {confBanner.hypothesis_id} via documented reference.</p>}

                  {observations.length > 0 && (
                    <ul className="tq-list tq-small" style={{ marginTop: 12 }} data-testid="inv5-obs-list">
                      {observations.slice(0, 6).map((o) => (
                        <li key={o.observation_id}><strong>{o.observation_id}</strong> ({o.category.replaceAll('_', ' ')}, {clock(o.at)}): {o.observation}</li>
                      ))}
                    </ul>
                  )}
                </Card>
              </div>

        </div>

        {go && (
          <GuidedNextStep
            eyebrow={guided.status === 'completed' ? 'Analysis completed' : (selectedHyp ? 'Hypotheses ranked' : 'Next step')}
            tone={selectedHyp && STATUS_TONE[selectedHyp.status] === 'crit' ? 'crit' : (selectedHyp && STATUS_TONE[selectedHyp.status] === 'warn' ? 'warn' : 'info')}
            title="Continue to Action Recommendations"
            why={selectedHyp
              ? `Carry the ${selectedHyp.hypothesis_id === leadHyp?.hypothesis_id ? 'leading' : 'selected'} explanation "${selectedHyp.title}" (${causeStatus(selectedHyp.status).label}) and ${hypotheses.length} ranked cause(s) to evaluate safe corrective options.`
              : 'Open Action Recommendations to review inspection, maintenance, and operating options.'}
            continueLabel="Continue to Action Recommendations"
            continueTestId="inv5-solutions"
            onContinue={goSolutions}
            prevLabel="Failure Prediction"
            onPrev={() => go('predictions')}
            onAnalyzeAgain={runInvestigateNow}
            analyzeAgainDisabled={busy === 'investigate' || guided.isRunning}
          />
        )}

        <EngineeringSection sub="The evidence matrix, fault knowledge graph, timeline, similar incidents, observations and the reasoning behind the ranking.">
          {physical && <AcousticLevelsNote mode={mode} context="investigation" />}
          {matrixCard}
          <EdgeEvidence mode={mode} variant="panel" framing="investigation" />
        {/* Flat Single-Level Views */}
        <Tabs
          label="Investigation views"
          idBase="inv5-tabs"
          value={tab}
          onChange={setTab}
          tabs={viewTabs}
        />

        {tab === 'evidence' && (
          <TabPanel tab="evidence" idBase="inv5-tabs">
            <div className="tq-inv5">
              {/* Demoted Advanced Disclosures */}
              <AdvancedDisclosure
                title="Interactive fault knowledge graph"
                summary="Multi-sensor dependency network, node category filters & accessible relation table"
                testId="inv5-graph-disclosure"
              >
                <FaultKnowledgeGraph
                  graph={state?.knowledge_graph}
                  selectedHypId={selectedHyp?.hypothesis_id}
                  onSelectHyp={selectHyp}
                  cp={cp}
                  incidentId={state?.incident_id}
                  physical={physical}
                />
              </AdvancedDisclosure>

              <AdvancedDisclosure
                title="Methodology, Bayesian priors, analytical weighting & recovery handover"
                summary="Method selector, evidence dependencies, calibration readiness & Page 6 handover contract"
                testId="inv5-methodology-disclosure"
              >
                <div className="tq-inv5">
                  <div className="tq-inv5-meta-row">
                    <label className="tq-inline" style={{ fontSize: 'var(--tq-fs-desc)' }}>
                      <strong>Analytical weighting method:</strong>
                      <select id="inv5-method-sel" className="tq-input" value={methodPick} onChange={(e) => setMethodPick(e.target.value)} data-testid="inv5-method-select">
                        <option value="auto">Auto (hybrid layers)</option>
                        <option value="engineering_rules">Engineering rules</option>
                        <option value="multisensor_dependency">Multisensor dependency</option>
                        <option value="temporal_precedence">Temporal precedence</option>
                        <option value="historical_similarity">Historical similarity</option>
                      </select>
                    </label>
                    <button type="button" className="tq-btn tq-btn-sm" onClick={runInvestigateNow} disabled={busy === 'investigate'} data-testid="inv5-run-weighted">
                      Apply method &amp; re-evaluate
                    </button>
                    <TermHelp term="reference_calibration" label="Reference calibration" />
                  </div>

                  <AlertPanel
                    tone={physical ? 'info' : 'sim'}
                    icon={physical ? ShieldCheck : FlaskConical}
                    title={physical ? 'Passive Physical Root-Cause Reasoning — Zero Device Writes' : 'Simulation Investigation Mode — Never Physical Motor Proof'}
                  >
                    {physical
                      ? 'Hypotheses evaluate live physical channels (0–3000 RPM Hall speed, INA219 voltage/current, DS18B20 temperature, 400 Hz ADXL345 FIFO vibration RMS & 1x–3x orders when active or total accel std-dev fallback proxy, and contextual uncalibrated dBFS INMP441 audio) using dependency-aware rules. Physical Bayesian priors remain uncalibrated and are never fabricated.'
                      : 'Simulated fault posteriors (Gaussian/likelihood) and active diagnostic tests run solely against the software simulator copy. Never reinterpret simulator results as confirmed physical motor faults.'}
                  </AlertPanel>

                  {selectedHyp && (
                    <div className="tq-inv5-ev-box" data-testid="inv5-engineer-detail">
                      <h4>Verification details, dependencies &amp; Bayesian applicability ({selectedHyp.hypothesis_id})</h4>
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

                  <div className="tq-inv5-ev-box" data-testid="inv5-calibration-readiness">
                    <h4>Calibration &amp; Bayesian honesty</h4>
                    <p className="tq-small tq-muted" style={{ margin: '0 0 6px' }}>{bayes.available ? bayes.note : bayes.reason}</p>
                    {state?.calibration_readiness && (
                      <div className="tq-small tq-muted">
                        Physical probability calibrated: <strong>{String(Boolean(state.calibration_readiness.physical_probability_calibrated ?? false))}</strong>
                        {typeof state.calibration_readiness.verified_physical_sessions === 'number' && ` · Verified physical sessions: ${state.calibration_readiness.verified_physical_sessions}`}
                        {state.calibration_readiness.nominal_rpm_range && ` · Nominal envelope: ${state.calibration_readiness.nominal_rpm_range[0]}–${state.calibration_readiness.nominal_rpm_range[1]} RPM`}
                      </div>
                    )}
                    {physical && state?.sensor_quality?.motion_signal && (
                      <div className="tq-small tq-muted" style={{ marginTop: 4 }}>
                        Active motion channel: <strong>{state.sensor_quality.motion_signal}</strong>
                        {state.sensor_quality.motion_signal === 'vib_rms'
                          ? ' (400 Hz ADXL345 FIFO dynamic RMS / orders)'
                          : ' (coarse accel std-dev fallback proxy; not 400 Hz vibration RMS)'}
                      </div>
                    )}
                    {state?.calibration_readiness?.future_physical_learning_requirements?.length > 0 && (
                      <ul className="tq-list tq-small" style={{ marginTop: 6 }}>
                        {state.calibration_readiness.future_physical_learning_requirements.map((req, idx) => (
                          <li key={idx}>{req}</li>
                        ))}
                      </ul>
                    )}
                  </div>

                  <div>
                    <h4 className="tq-section-title">Available analytical methods ({methods.length})</h4>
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
                  </div>

                  <div className="tq-inv5-ev-box" data-testid="inv5-page6-handover">
                    <h4>Recovery Verification handover contract (page6-investigation-outcome-v1)</h4>
                    <div><strong>Investigation:</strong> {p6.investigation_id || '—'} · <strong>Hypothesis:</strong> {p6.hypothesis_id || '—'} ({p6.hypothesis_status}) · <strong>Verification required:</strong> {String(p6.verification_required)}</div>
                    <div className="tq-muted" style={{ marginTop: 4 }}>Remaining uncertainty: {(p6.remaining_uncertainty || []).join('; ') || '—'}</div>
                    {go && <button type="button" className="tq-btn tq-btn-sm" style={{ marginTop: 8 }} onClick={() => go('recovery')}>Open Recovery Verification <ArrowRight size={13} /></button>}
                  </div>
                </div>
              </AdvancedDisclosure>
            </div>
          </TabPanel>
        )}

        {tab === 'history' && (
          <TabPanel tab="history" idBase="inv5-tabs">
            <div className="tq-inv5">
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

              <div className="tq-inv5-grid2">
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
                              <td><EvidenceSource kind={c.verified_physical ? 'MEASURED' : (physical ? 'UNVERIFIED' : 'SIMULATED')} /> <span className="tq-muted">{c.provenance}</span></td>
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

                <DiagnosticTimeline
                  title="Investigation event timeline"
                  description="Chronological creation, hypothesis revisions, observations & experiments"
                  events={state?.timeline || []}
                  height={230}
                  filename="torqva-investigation-timeline"
                  askCopilot={cp ? (ev) => cp.ask({ selection: { kind: 'timeline_event', page: 'tests', ...ev } }, `Explain investigation event "${ev.label}".`) : undefined}
                />
              </div>
            </div>
          </TabPanel>
        )}

        {!physical && tab === 'experiments' && (
          <TabPanel tab="experiments" idBase="inv5-tabs">
            <div className="tq-stack">
              <Card
                title="Run single simulation diagnostic experiment (simulator copy)"
                icon={FlaskConical}
                sub="Updates investigation posterior, revisions, and timeline without mutating the active live simulation run"
                right={<ProvBadge kind="SIMULATED" />}
              >
                <div className="tq-inv5-meta-row">
                  <label className="tq-inline" style={{ fontSize: 'var(--tq-fs-desc)' }}>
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

              {embeddedSimWorkbench}
            </div>
          </TabPanel>
        )}

        </EngineeringSection>
      </div>
    </>
  );
}
