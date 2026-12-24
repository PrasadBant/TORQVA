import React, { useEffect, useState, useCallback, useRef, useMemo } from 'react';
import { createPortal } from 'react-dom';
import {
  Download,
  FileText,
  Copy,
  Check,
  X,
  RefreshCw,
  Play,
  Square,
  AlertCircle,
  Search,
  Upload,
  Wrench,
  GitCompare,
  Tag,
  Activity,
  ChevronLeft,
  ChevronRight,
  ShieldCheck,
  ShieldAlert,
} from 'lucide-react';
import { api } from './api.js';
import { recordingApi } from './recordingApi.js';
import { getToken } from '../access/token.js';
import './recording.css';

const PAGE_SIZE = 25;

const FALLBACK_TEMPLATES = [
  { id: 'healthy_baseline', name: 'Healthy Baseline', default_tags: ['baseline', 'healthy'], fields: [] },
  { id: 'speed_sweep', name: 'Speed Sweep', default_tags: ['speed-sweep'], fields: [] },
  { id: 'load_step', name: 'Load Step', default_tags: ['load-step'], fields: [] },
  { id: 'thermal_soak', name: 'Thermal Soak', default_tags: ['thermal-soak'], fields: [] },
  { id: 'fault_injection', name: 'Fault Injection', default_tags: ['fault-injection'], fields: [] },
  { id: 'rfid_control_verification', name: 'RFID Control Verification', default_tags: ['rfid', 'safety'], fields: [] },
];

export function formatDuration(sec) {
  if (sec === null || sec === undefined || isNaN(sec)) return '00:00';
  if (sec > 31536000) return 'invalid';      // a span of more than a year comes from mixed clocks in the file, not from a recording
  const total = Math.max(0, Math.floor(sec));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  const mm = m.toString().padStart(2, '0');
  const ss = s.toString().padStart(2, '0');
  return h > 0 ? `${h}:${mm}:${ss}` : `${mm}:${ss}`;
}

export function formatSummaryText(summary, mode = 'PHYSICAL') {
  if (!summary) return 'TORQVA SESSION SUMMARY\nNo session data available.';
  const dur = summary.duration_s != null ? `${Number(summary.duration_s).toFixed(1)} s` : '—';
  const rpm = summary.peak_rpm != null ? `${Math.round(summary.peak_rpm)} rpm` : '—';
  const cur = summary.peak_current_a != null ? `${Number(summary.peak_current_a).toFixed(2)} A` : '—';
  const tmp = summary.max_temp_c != null ? `${Number(summary.max_temp_c).toFixed(1)} °C` : '—';
  const qual = summary.data_quality_pct != null ? `${Number(summary.data_quality_pct).toFixed(1)}%` : '—';
  const inv = summary.invalid_readings_count || 0;

  return [
    'TORQVA SESSION SUMMARY',
    `Mode: ${summary.mode || mode}`,
    `Duration: ${dur}`,
    `Peak Speed: ${rpm}`,
    `Peak Current: ${cur}`,
    `Max Temp: ${tmp}`,
    `Data Quality: ${qual} valid (${inv} invalid/missing)`,
  ].join('\n');
}

export async function copyToClipboard(text) {
  try {
    if (navigator?.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch (_) {
    // fallback
  }
  try {
    const el = document.createElement('textarea');
    el.value = text;
    el.setAttribute('readonly', '');
    el.style.position = 'absolute';
    el.style.left = '-9999px';
    document.body.appendChild(el);
    el.select();
    const ok = document.execCommand('copy');
    document.body.removeChild(el);
    return ok;
  } catch (_) {
    return false;
  }
}

// The recording's class in plain words. The code stays in the tooltip; a class the backend excludes from use says "Excluded" in words, not by colour alone.
export function classificationLabel(cls, imported, reason = '') {
  const mixed = /mixed|appended|another source/i.test(reason || '');
  if (cls === 'TEST_GENERATED_PHYSICAL') return { label: mixed ? 'Excluded: mixed sources' : 'Excluded: test data, not physical', tone: 'crit' };
  if (cls === 'UNKNOWN' || !cls) return { label: mixed ? 'Excluded: mixed sources' : 'Excluded: origin unknown', tone: 'crit' };
  if (cls === 'DEVELOPMENT_RUN') return { label: 'Development run', tone: 'off' };
  if (imported) return { label: 'Imported, unverified', tone: 'warn' };
  if (cls === 'VERIFIED_PHYSICAL') return { label: 'Verified physical', tone: 'ok' };
  if (cls === 'PHYSICAL_UNVERIFIED') return { label: 'Physical, unverified', tone: 'warn' };
  if (cls === 'SIMULATION') return { label: 'Simulation', tone: 'sim' };
  return { label: cls, tone: 'off' };
}

function Badge({ children, tone, title }) {
  return <span title={title} className={`tq-recws-badge${tone ? ` is-${tone}` : ''}`}>{children}</span>;
}

/** Compact deterministic multi-trace SVG chart (no ResizeObserver flakiness in tests). */
function CompactTraceSvg({ points, seriesDefs, xKey = 't_s', height = 150, emptyText = 'No telemetry points' }) {
  const validPts = useMemo(() => (Array.isArray(points) ? points : []), [points]);
  if (!validPts.length) {
    return <div className="tq-recws-trace-empty" style={{ height }}>{emptyText}</div>;
  }

  const W = 540;
  const H = height;
  const padL = 8;
  const padR = 8;
  const padT = 10;
  const padB = 18;
  const xs = validPts.map((p, i) => (typeof p[xKey] === 'number' && Number.isFinite(p[xKey]) ? p[xKey] : i));
  const xMin = Math.min(...xs);
  const xMax = Math.max(...xs);
  const xSpan = xMax > xMin ? xMax - xMin : 1;

  const mapX = (x) => padL + ((x - xMin) / xSpan) * (W - padL - padR);

  return (
    <div>
      <svg viewBox={`0 0 ${W} ${H}`} className="tq-recws-trace" style={{ height }} role="img" aria-label={`Recorded traces over time: ${seriesDefs.map((sd) => sd.label).join(', ')}`}>
        <line x1={padL} y1={H - padB} x2={W - padR} y2={H - padB} className="tq-recws-trace-axis" />
        <text x={padL} y={H - 4}>{xMin.toFixed(1)}s</text>
        <text x={W - padR} y={H - 4} textAnchor="end">{xMax.toFixed(1)}s</text>
        {seriesDefs.map((sd) => {
          const vals = validPts.map((p) => p[sd.key]).filter((v) => typeof v === 'number' && Number.isFinite(v));
          if (!vals.length) return null;
          const vMin = Math.min(...vals);
          const vMax = Math.max(...vals);
          const vSpan = vMax > vMin ? vMax - vMin : 1;
          const segments = [];
          let cur = [];
          validPts.forEach((p, idx) => {
            const v = p[sd.key];
            if (typeof v === 'number' && Number.isFinite(v)) {
              const px = mapX(xs[idx]);
              const py = padT + (1 - (v - vMin) / vSpan) * (H - padT - padB);
              cur.push(`${px.toFixed(1)},${py.toFixed(1)}`);
            } else if (cur.length) {
              segments.push(cur.join(' '));
              cur = [];
            }
          });
          if (cur.length) segments.push(cur.join(' '));
          return segments.map((ptsStr, si) => (
            <polyline
              key={`${sd.key}-${si}`}
              fill="none"
              style={{ stroke: sd.color }}
              strokeWidth="1.7"
              strokeLinejoin="round"
              points={ptsStr}
            />
          ));
        })}
      </svg>
      <div className="tq-recws-legend">
        {seriesDefs.map((sd) => {
          const vals = validPts.map((p) => p[sd.key]).filter((v) => typeof v === 'number' && Number.isFinite(v));
          const latest = vals.length ? vals[vals.length - 1] : null;
          const maxV = vals.length ? Math.max(...vals) : null;
          return (
            <span key={sd.key}>
              <i style={{ background: sd.color }} aria-hidden="true" />
              <span>{sd.label}:</span>
              <strong>{vals.length ? `${Number(latest).toFixed(sd.digits ?? 1)} (max ${Number(maxV).toFixed(sd.digits ?? 1)})` : '—'}</strong>
            </span>
          );
        })}
      </div>
      <p className="tq-recws-hint">Each trace is scaled to its own minimum and maximum, so the lines show shape; read values from the legend.</p>
    </div>
  );
}

/** Standalone Copy Summary Button for Live Monitor / Session Inspector */
export function CopySummaryButton({ mode = 'PHYSICAL', customSummary = null, className = 'tq-btn', testid = 'copy-summary-btn' }) {
  const [copied, setCopied] = useState(false);
  const timerRef = useRef(null);

  const handleCopy = async () => {
    let summary = customSummary;
    if (!summary) {
      try {
        summary = await api.recordingSummary();
      } catch (_) {
        summary = null;
      }
    }
    const text = formatSummaryText(summary, mode);
    const ok = await copyToClipboard(text);
    if (ok) {
      setCopied(true);
      if (timerRef.current) clearTimeout(timerRef.current);
      timerRef.current = setTimeout(() => setCopied(false), 2000);
    }
  };

  useEffect(() => {
    return () => {
      if (timerRef.current) clearTimeout(timerRef.current);
    };
  }, []);

  return (
    <button
      type="button"
      className={className}
      onClick={handleCopy}
      data-testid={testid}
      title="Copy telemetry session metrics to clipboard"
    >
      {copied ? <Check size={14} aria-hidden="true" /> : <Copy size={14} aria-hidden="true" />}
      <span>{copied ? 'Copied!' : 'Copy Summary'}</span>
    </button>
  );
}

/** Reusable side-by-side run comparison table (supports 2–4 sessions + backend compare stats) */
export function RunComparisonTable({ compareIds, sessions, notes, comparisonData = null }) {
  if (!compareIds || compareIds.length < 2) return null;
  const compRuns = comparisonData?.sessions || [];
  const fmtStat = (v, digits = 1, suffix = '') => (v === null || v === undefined ? '—' : `${Number(v).toFixed(digits)}${suffix}`);
  const fmtDelta = (d, digits = 1, suffix = '') => {
    if (d === null || d === undefined) return '';
    const sign = d > 0 ? '+' : '';
    return ` (${sign}${Number(d).toFixed(digits)}${suffix})`;
  };

  const statRows = compRuns.length >= 2
    ? [
        { label: 'Duration', key: 'duration_s', render: (s, idx) => `${formatDuration(s.stats.duration_s)}${idx > 0 ? fmtDelta(s.deltas_vs_baseline?.duration_s, 1, 's') : ''}` },
        { label: 'Samples', key: 'sample_count', render: (s, idx) => `${s.stats.sample_count}${idx > 0 ? fmtDelta(s.deltas_vs_baseline?.sample_count, 0) : ''}` },
        { label: 'RPM Avg / Max', key: 'rpm', render: (s, idx) => `${fmtStat(s.stats.rpm_avg, 0)} / ${fmtStat(s.stats.rpm_max, 0)} rpm${idx > 0 ? fmtDelta(s.deltas_vs_baseline?.rpm_avg, 0) : ''}` },
        { label: 'Current Avg / Max', key: 'current', render: (s, idx) => `${fmtStat(s.stats.current_avg, 2)} / ${fmtStat(s.stats.current_max, 2)} A${idx > 0 ? fmtDelta(s.deltas_vs_baseline?.current_avg, 2) : ''}` },
        { label: 'Max Temp', key: 'temp_max', render: (s, idx) => `${fmtStat(s.stats.temp_max, 1, ' °C')}${idx > 0 ? fmtDelta(s.deltas_vs_baseline?.temp_max, 1, '°C') : ''}` },
        { label: 'Vib RMS / Peak', key: 'vib', render: (s) => `${fmtStat(s.stats.vib_rms_avg, 3)} / ${fmtStat(s.stats.vib_peak, 3)} g` },
        { label: 'Sound dBFS', key: 'sound', render: (s) => fmtStat(s.stats.sound_dbfs_avg, 1, ' dBFS') },
        { label: 'Events / Quality', key: 'qual', render: (s) => `${s.stats.event_count} ev · ${fmtStat(s.stats.quality_score, 1, '%')}` },
      ]
    : null;

  return (
    <div
      className="tq-recws-panel tq-recws-compare"
      data-testid="run-comparison-view"
    >
      <h4>Side-by-Side Run Comparison</h4>
      <table className="tq-table">
        <thead>
          <tr>
            <th>Metric</th>
            {compareIds.map((cid, idx) => {
              const s = compRuns.find((r) => r.session_id === cid) || sessions.find((x) => x.session_id === cid);
              return (
                <th key={cid}>
                  <code title={cid}>{cid.length > 28 ? `…${cid.slice(-26)}` : cid}</code> ({s?.mode || '—'}){idx === 0 ? ' [Base]' : ''}
                </th>
              );
            })}
          </tr>
        </thead>
        <tbody>
          {statRows ? (
            statRows.map((row) => (
              <tr key={row.key}>
                <td className="tq-recws-metric">{row.label}</td>
                {compareIds.map((cid, idx) => {
                  const run = compRuns.find((r) => r.session_id === cid);
                  return (
                    <td key={cid}>
                      {run ? row.render(run, idx) : '—'}
                    </td>
                  );
                })}
              </tr>
            ))
          ) : (
            <>
              <tr>
                <td className="tq-recws-metric">Duration</td>
                {compareIds.map((cid) => (
                  <td key={cid}>
                    {formatDuration(sessions.find((s) => s.session_id === cid)?.duration_s)}
                  </td>
                ))}
              </tr>
              <tr>
                <td className="tq-recws-metric">Points Recorded</td>
                {compareIds.map((cid) => (
                  <td key={cid}>
                    {sessions.find((s) => s.session_id === cid)?.readings_count || 0}
                  </td>
                ))}
              </tr>
              <tr>
                <td className="tq-recws-metric">Notes</td>
                {compareIds.map((cid) => (
                  <td key={cid}>
                    {notes?.[cid] || sessions.find((s) => s.session_id === cid)?.annotations?.notes || <span className="tq-muted">No notes</span>}
                  </td>
                ))}
              </tr>
            </>
          )}
        </tbody>
      </table>
    </div>
  );
}

/** Reusable quick note editor */
export function SessionNoteEditor({ sessionId, initialText = '', onSave, onCancel }) {
  const [text, setText] = useState(initialText);
  return (
    <div className="tq-recws-noteedit">
      <input
        type="text"
        value={text}
        onChange={(e) => setText(e.target.value)}
        placeholder="Add note…"
        aria-label={`Note for session ${sessionId}`}
      />
      <button
        type="button"
        className="tq-btn tq-primary"
        onClick={() => onSave(sessionId, text)}
      >
        Save
      </button>
      {onCancel && (
        <button
          type="button"
          className="tq-btn tq-ghost"
          onClick={onCancel}
        >
          Cancel
        </button>
      )}
    </div>
  );
}

/** Dataset & Recording Workspace Modal */
export function RecordingModal({
  open,
  onClose,
  status,
  physicalMode = false,
  role = 'operator',
  onStatusRefresh,
}) {
  const isOperator = role === 'operator' || role === 'admin';

  const [sessions, setSessions] = useState([]);
  const [facets, setFacets] = useState(null);
  const [total, setTotal] = useState(0);
  const [totalPages, setTotalPages] = useState(1);
  const [page, setPage] = useState(1);
  const [loadingSessions, setLoadingSessions] = useState(false);
  const [selectedSummary, setSelectedSummary] = useState(null);
  const [actionError, setActionError] = useState(null);
  const [actionMessage, setActionMessage] = useState(null);

  // Filters & sorting
  const [q, setQ] = useState('');
  const [modeFilter, setModeFilter] = useState('');
  const [classFilter, setClassFilter] = useState('');
  const [completeFilter, setCompleteFilter] = useState(''); // '' | 'complete' | 'incomplete'
  const [hasVib, setHasVib] = useState(false);
  const [hasAudio, setHasAudio] = useState(false);
  const [hasRfid, setHasRfid] = useState(false);
  const [sortBy, setSortBy] = useState('started_at_unix');
  const [sortDir, setSortDir] = useState('desc');

  // Templates & start metadata
  const [templates, setTemplates] = useState(FALLBACK_TEMPLATES);
  const [startTemplate, setStartTemplate] = useState('');
  const [startTags, setStartTags] = useState('');

  // Quick inline notes (fallback + synchronized with server annotations)
  const [notes, setNotes] = useState(() => {
    try { return JSON.parse(window.localStorage.getItem('torqva.session_notes') || '{}'); } catch { return {}; }
  });
  const [editingNoteId, setEditingNoteId] = useState(null);
  const [noteText, setNoteText] = useState('');

  // Details pane & tabs
  const [selectedSid, setSelectedSid] = useState(null);
  const [activeTab, setActiveTab] = useState('preview'); // preview | annotate | compare | import
  const [previewRows, setPreviewRows] = useState(null);
  const [previewQuality, setPreviewQuality] = useState(null);
  const [loadingDetail, setLoadingDetail] = useState(false);
  const [recoveringSid, setRecoveringSid] = useState(null);

  // Annotation form state
  const [annForm, setAnnForm] = useState({
    notes: '',
    tags: '',
    experiment_template: '',
    fault_label: '',
    severity_label: '',
    suitability_notes: '',
    experiment_params: {},
  });
  const [savingAnn, setSavingAnn] = useState(false);

  // Compare (2-4 runs)
  const [compareIds, setCompareIds] = useState([]);
  const [showCompare, setShowCompare] = useState(false);
  const [compareData, setCompareData] = useState(null);
  const [compareChannel, setCompareChannel] = useState('rpm');
  const [loadingCompare, setLoadingCompare] = useState(false);

  // Import state
  const [importFileObj, setImportFileObj] = useState(null);
  const [importName, setImportName] = useState('');
  const [importMode, setImportMode] = useState('PHYSICAL');
  const [importTemplate, setImportTemplate] = useState('');
  const [importTags, setImportTags] = useState('');
  const [importNotes, setImportNotes] = useState('');
  const [importing, setImporting] = useState(false);
  const [importProgress, setImportProgress] = useState(null);

  const loadSeq = useRef(0);
  const loadWorkspace = useCallback(async (targetPage = page) => {
    // Only the newest request may update the list: a slow earlier response must not overwrite a newer filter result.
    const seq = ++loadSeq.current;
    const stale = () => seq !== loadSeq.current;
    setLoadingSessions(true);
    setActionError(null);
    const params = {
      q: q.trim() || undefined,
      mode: modeFilter || undefined,
      classification: classFilter || undefined,
      incomplete: completeFilter === 'incomplete' ? true : completeFilter === 'complete' ? false : undefined,
      has_vib: hasVib ? true : undefined,
      has_audio: hasAudio ? true : undefined,
      has_rfid: hasRfid ? true : undefined,
      sort_by: sortBy,
      sort_dir: sortDir,
      page: targetPage,
      page_size: PAGE_SIZE,
    };
    try {
      const ws = await recordingApi.workspace(params);
      if (stale()) return;
      const list = Array.isArray(ws?.sessions) ? ws.sessions : [];
      setSessions(list);
      setFacets(ws?.facets || null);
      setTotal(ws?.total ?? list.length);
      setTotalPages(ws?.total_pages ?? 1);
      setPage(ws?.page ?? targetPage);
      if (!selectedSid && list.length > 0) {
        setSelectedSid(list[0].session_id);
      }
    } catch (_) {
      // Fallback to legacy /recording/sessions (e.g. unit test mocks or older backend)
      try {
        const list = await api.recordingSessions();
        if (stale()) return;
        const all = Array.isArray(list) ? list : [];
        const qL = q.trim().toLowerCase();
        const filtered = all.filter((s) => {
          if (modeFilter && String(s.mode || '').toUpperCase() !== modeFilter) return false;
          if (classFilter && String(s.classification || '').toUpperCase() !== classFilter) return false;
          if (completeFilter === 'incomplete' && !s.incomplete) return false;
          if (completeFilter === 'complete' && s.incomplete) return false;
          if (hasVib && !s.has_vib) return false;
          if (hasAudio && !s.has_audio) return false;
          if (hasRfid && !s.has_rfid) return false;
          if (qL && !String(s.session_id || '').toLowerCase().includes(qL) && !String(s.mode || '').toLowerCase().includes(qL)) return false;
          return true;
        });
        const tp = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE));
        const pSafe = Math.max(1, Math.min(targetPage, tp));
        const slice = filtered.slice((pSafe - 1) * PAGE_SIZE, pSafe * PAGE_SIZE);
        setSessions(slice);
        setTotal(filtered.length);
        setTotalPages(tp);
        setPage(pSafe);
        setFacets(null);
      } catch (e2) {
        if (!stale()) setActionError('Failed to load past sessions');
      }
    } finally {
      if (!stale()) setLoadingSessions(false);
    }
  }, [page, q, modeFilter, classFilter, completeFilter, hasVib, hasAudio, hasRfid, sortBy, sortDir, selectedSid]);

  useEffect(() => {
    if (!open) return;
    loadWorkspace(1);
    api.recordingSummary().then(setSelectedSummary).catch(() => {});
    recordingApi.templates().then((r) => {
      if (Array.isArray(r?.templates) && r.templates.length) setTemplates(r.templates);
    }).catch(() => {});
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const t = setTimeout(() => {
      loadWorkspace(1);
    }, 120);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [q, modeFilter, classFilter, completeFilter, hasVib, hasAudio, hasRfid, sortBy, sortDir]);

  // Load details when selectedSid changes
  useEffect(() => {
    if (!open || !selectedSid) return;
    const sess = sessions.find((s) => s.session_id === selectedSid);
    if (sess) {
      const ann = sess.annotations || {};
      setAnnForm({
        notes: sess.annotations ? (ann.notes || '') : (notes[selectedSid] || ''),
        tags: (ann.tags || []).join(', '),
        experiment_template: ann.experiment_template || '',
        fault_label: ann.fault_label || '',
        severity_label: ann.severity_label || '',
        suitability_notes: ann.suitability_notes || '',
        experiment_params: ann.experiment_params || {},
      });
    }
    let cancelled = false;
    setLoadingDetail(true);
    Promise.all([
      recordingApi.rows(selectedSid, 240).catch(() => null),
      recordingApi.quality(selectedSid).catch(() => null),
    ]).then(([rData, qData]) => {
      if (cancelled) return;
      setPreviewRows(rData);
      setPreviewQuality(qData);
      setLoadingDetail(false);
    });
    return () => { cancelled = true; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, selectedSid]);

  // Fetch /recording/compare when compareIds >= 2 and comparison panel or compare tab is active
  const runCompareFetch = useCallback(async (ids) => {
    if (!ids || ids.length < 2) {
      setCompareData(null);
      return;
    }
    setLoadingCompare(true);
    try {
      const data = await recordingApi.compare(ids, 180);
      setCompareData(data);
    } catch (_) {
      setCompareData(null);
    } finally {
      setLoadingCompare(false);
    }
  }, []);

  useEffect(() => {
    if ((showCompare || activeTab === 'compare') && compareIds.length >= 2) {
      runCompareFetch(compareIds);
    }
  }, [showCompare, activeTab, compareIds, runCompareFetch]);

  const saveNote = async (sessionId, text) => {
    const updated = { ...notes, [sessionId]: text };
    setNotes(updated);
    try { window.localStorage.setItem('torqva.session_notes', JSON.stringify(updated)); } catch {}
    setEditingNoteId(null);
    setActionError(null);
    try {
      await recordingApi.annotate(sessionId, { notes: text });
      loadWorkspace(page);
    } catch (e) {
      setActionError(`Note for ${sessionId} was kept in this browser only: ${e.message || 'the server did not accept it'}`);
    }
  };

  const toggleCompare = (id) => {
    if (compareIds.includes(id)) {
      setCompareIds(compareIds.filter((x) => x !== id));
    } else if (compareIds.length < 4) {
      setCompareIds([...compareIds, id]);
    } else {
      setCompareIds([...compareIds.slice(1), id]);
    }
  };

  const handleStart = async () => {
    setActionError(null);
    setActionMessage(null);
    try {
      const tagList = startTags.split(',').map((t) => t.trim()).filter(Boolean);
      const tplObj = templates.find((t) => t.id === startTemplate);
      const mergedTags = Array.from(new Set([...(tplObj?.default_tags || []), ...tagList]));
      await recordingApi.startWithMetadata(
        physicalMode ? 'PHYSICAL' : 'SIMULATION',
        (startTemplate || mergedTags.length) ? { experiment_template: startTemplate || null, tags: mergedTags } : null,
      );
      if (onStatusRefresh) await onStatusRefresh();
      loadWorkspace(1);
    } catch (e) {
      setActionError(e.message || 'Failed to start recording');
    }
  };

  const handleStop = async () => {
    setActionError(null);
    setActionMessage(null);
    try {
      await recordingApi.stop();
      if (onStatusRefresh) await onStatusRefresh();
      loadWorkspace(1);
      const s = await api.recordingSummary();
      setSelectedSummary(s);
    } catch (e) {
      setActionError(e.message || 'Failed to stop recording');
    }
  };

  const handleRecover = async (sid) => {
    setActionError(null);
    setActionMessage(null);
    setRecoveringSid(sid);
    try {
      const res = await recordingApi.recover(sid);
      setActionMessage(`Recovered ${sid}: ${res?.recovery?.recovered_sample_count ?? 0} samples indexed non-destructively.`);
      await loadWorkspace(page);
      if (selectedSid === sid && res?.quality) {
        setPreviewQuality(res.quality);
      }
    } catch (e) {
      setActionError(e.message || `Failed to recover ${sid}`);
    } finally {
      setRecoveringSid(null);
    }
  };

  const handleSaveAnnotations = async (e) => {
    e.preventDefault();
    if (!selectedSid) return;
    setSavingAnn(true);
    setActionError(null);
    setActionMessage(null);
    try {
      const tagsArr = annForm.tags.split(',').map((t) => t.trim()).filter(Boolean);
      await recordingApi.annotate(selectedSid, {
        notes: annForm.notes,
        tags: tagsArr,
        experiment_template: annForm.experiment_template || null,
        experiment_params: annForm.experiment_params || {},
        fault_label: annForm.fault_label,
        severity_label: annForm.severity_label,
        suitability_notes: annForm.suitability_notes,
      });
      const updated = { ...notes, [selectedSid]: annForm.notes };
      setNotes(updated);
      try { window.localStorage.setItem('torqva.session_notes', JSON.stringify(updated)); } catch {}
      setActionMessage(`Saved annotations for ${selectedSid}.`);
      await loadWorkspace(page);
    } catch (err) {
      setActionError(err.message || 'Failed to save annotations');
    } finally {
      setSavingAnn(false);
    }
  };

  const handleImportSubmit = async (e) => {
    e.preventDefault();
    if (!importFileObj) {
      setActionError('Select a .zip or .csv file to import');
      return;
    }
    setImporting(true);
    setImportProgress(0);
    setActionError(null);
    setActionMessage(null);
    try {
      const res = await recordingApi.importFile(
        importFileObj,
        {
          name: importName || importFileObj.name.replace(/\.(zip|csv)$/i, ''),
          mode: importMode,
          experiment_template: importTemplate,
          tags: importTags,
          notes: importNotes,
        },
        (loaded, tot) => setImportProgress(tot ? Math.round((loaded / tot) * 100) : 50),
      );
      setActionMessage(`Imported dataset ${res?.session_id} as IMPORTED / unverified.`);
      setImportFileObj(null);
      setImportName('');
      setImportNotes('');
      setImportTags('');
      await loadWorkspace(1);
      if (res?.session_id) {
        setSelectedSid(res.session_id);
        setActiveTab('preview');
      }
    } catch (err) {
      setActionError(err.message || 'Dataset import failed');
    } finally {
      setImporting(false);
      setImportProgress(null);
    }
  };

  const previewPoints = useMemo(() => {
    if (!previewRows?.rows || !previewRows?.columns) return [];
    const cols = previewRows.columns;
    const idx = (names) => names.map((n) => cols.indexOf(n)).find((i) => i >= 0) ?? -1;
    const ti = idx(['time_s']);
    const ri = idx(['rpm[rpm]', 'rpm']);
    const ci = idx(['current[A]', 'current']);
    const hi = idx(['housing_temp[C]', 'housing_temp']);
    const vi = idx(['vib_rms[g]', 'vib_rms', 'accel_mag[g]']);
    return previewRows.rows.map((r, k) => ({
      t_s: ti >= 0 && r[ti] != null ? r[ti] : k,
      rpm: ri >= 0 ? r[ri] : null,
      current: ci >= 0 ? r[ci] : null,
      temp: hi >= 0 ? r[hi] : null,
      vib: vi >= 0 ? r[vi] : null,
    }));
  }, [previewRows]);

  const filtersActive = Boolean(q.trim() || modeFilter || classFilter || completeFilter || hasVib || hasAudio || hasRfid);
  const clearFilters = () => {
    setQ(''); setModeFilter(''); setClassFilter(''); setCompleteFilter('');
    setHasVib(false); setHasAudio(false); setHasRfid(false);
  };

  const selectedSession = sessions.find((s) => s.session_id === selectedSid) || null;
  const activeTemplateObj = templates.find((t) => t.id === annForm.experiment_template);

  // Dialog behaviour: focus moves in, Tab stays inside, Escape closes, focus returns to what opened it.
  const dialogRef = useRef(null);
  const closeRef = useRef(onClose);
  closeRef.current = onClose;
  useEffect(() => {
    if (!open) return undefined;
    const opener = document.activeElement;
    dialogRef.current?.focus();
    const onKey = (e) => {
      const box = dialogRef.current;
      if (!box) return;
      if (e.key === 'Escape' && !e.defaultPrevented) { e.preventDefault(); closeRef.current(); return; }
      if (e.key !== 'Tab') return;
      const all = [...box.querySelectorAll('button, a[href], input, select, textarea, [tabindex]:not([tabindex="-1"])')].filter((el) => !el.disabled);
      if (!all.length) return;
      const first = all[0], last = all[all.length - 1], at = document.activeElement;
      if (e.shiftKey && (at === first || at === box || !box.contains(at))) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && (at === last || !box.contains(at))) { e.preventDefault(); first.focus(); }
    };
    document.addEventListener('keydown', onKey);
    return () => { document.removeEventListener('keydown', onKey); if (opener?.isConnected) opener.focus?.(); };
  }, [open]);

  if (!open) return null;

  const selectedClass = selectedSession ? classificationLabel(selectedSession.classification, selectedSession.imported, selectedSession.classification_reason) : null;

  // Rendered at the shell, not inside the header that holds the REC button.
  return createPortal((
    <div className="tq-modal-scrim" onClick={onClose}>
      <div
        className="tq-modal tq-recws"
        data-testid="recording-modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby="tq-recws-title"
        ref={dialogRef}
        tabIndex={-1}
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header */}
        <div className="tq-modal-head tq-recws-head">
          <div className="tq-recws-title">
            <span className={`tq-rec-dot ${status.active ? 'pulsing' : ''}`} aria-hidden="true">●</span>
            <h3 id="tq-recws-title">Dataset & Recording Workspace</h3>
            {facets && (
              <>
                <Badge>{facets.total_sessions} sessions</Badge>
                <Badge>{Number(facets.total_points || 0).toLocaleString()} pts</Badge>
                {facets.incomplete_count > 0 && <Badge tone="warn">{facets.incomplete_count} incomplete</Badge>}
                <Badge title={(facets.indexed_dirs || []).join('\n')}>{(facets.indexed_dirs || []).length || 1} folder(s)</Badge>
              </>
            )}
          </div>
          <button type="button" className="tq-iconbtn" onClick={onClose} aria-label="Close modal">
            <X size={18} aria-hidden="true" />
          </button>
        </div>

        <div className="tq-modal-body tq-recws-body">
          {actionError && (
            <div className="tq-error" role="alert">
              <AlertCircle size={14} aria-hidden="true" /> <span>{actionError}</span>
            </div>
          )}
          {actionMessage && (
            <div className="tq-callout ok" role="status">
              {actionMessage}
            </div>
          )}

          {/* Active Recording Strip */}
          <div className="tq-recws-panel tq-recws-strip">
            <div className="tq-recws-bar">
              <div>
                <strong>Status: </strong>
                <span className={status.active ? 'tq-recws-live' : 'tq-recws-idle'}>
                  {status.active ? 'RECORDING' : 'IDLE'}
                </span>
                {status.active ? (
                  <div className="tq-small tq-muted">
                    Session: <code>{status.session_id}</code> ({status.mode}) · {status.readings_count ?? status.sample_count ?? 0} pts · {formatDuration(status.duration_s)}
                  </div>
                ) : (
                  <div className="tq-row">
                    <select
                      value={startTemplate}
                      onChange={(e) => setStartTemplate(e.target.value)}
                      className="tq-recws-ctl"
                      aria-label="Experiment template for new recording"
                    >
                      <option value="">Experiment template (optional)…</option>
                      {templates.map((t) => (
                        <option key={t.id} value={t.id}>{t.name}</option>
                      ))}
                    </select>
                    <input
                      type="text"
                      value={startTags}
                      onChange={(e) => setStartTags(e.target.value)}
                      placeholder="Tags (comma-separated)"
                      className="tq-recws-ctl tq-recws-tags"
                      aria-label="Tags for new recording"
                    />
                  </div>
                )}
              </div>

              <div className="tq-row">
                {status.active ? (
                  <button
                    type="button"
                    className="tq-btn tq-danger"
                    onClick={handleStop}
                    disabled={!isOperator}
                    data-testid="recording-stop-btn"
                  >
                    <Square size={14} /> Stop Recording
                  </button>
                ) : (
                  <button
                    type="button"
                    className="tq-btn tq-primary"
                    onClick={handleStart}
                    disabled={!isOperator}
                    data-testid="recording-start-btn"
                  >
                    <Play size={14} /> Start Recording ({physicalMode ? 'PHYSICAL' : 'SIMULATION'})
                  </button>
                )}
                <CopySummaryButton mode={physicalMode ? 'PHYSICAL' : 'SIMULATION'} customSummary={selectedSummary} />
              </div>
            </div>
          </div>

          {/* Search & Filter Toolbar: one compact responsive row group */}
          <div className="tq-recws-filters" data-testid="recording-filters">
            <div className="tq-recws-search">
              <Search size={13} className="tq-recws-search-ico" aria-hidden="true" />
              <input
                type="text"
                value={q}
                onChange={(e) => setQ(e.target.value)}
                placeholder="Search session id, notes, tags, fault…"
                aria-label="Search recorded sessions"
              />
            </div>

            <select value={modeFilter} onChange={(e) => setModeFilter(e.target.value)} aria-label="Filter by mode">
              <option value="">All modes</option>
              <option value="PHYSICAL">PHYSICAL</option>
              <option value="SIMULATION">SIMULATION</option>
            </select>

            <select value={classFilter} onChange={(e) => setClassFilter(e.target.value)} aria-label="Filter by classification">
              <option value="">All classifications</option>
              <option value="VERIFIED_PHYSICAL">Verified physical</option>
              <option value="PHYSICAL_UNVERIFIED">Physical, unverified</option>
              <option value="IMPORTED">Imported, unverified</option>
              <option value="SIMULATION">Simulation</option>
              <option value="TEST_GENERATED_PHYSICAL">Excluded: test or mixed data</option>
              <option value="DEVELOPMENT_RUN">Development run</option>
              <option value="UNKNOWN">Excluded: origin unknown</option>
            </select>

            <select value={completeFilter} onChange={(e) => setCompleteFilter(e.target.value)} aria-label="Filter by completeness">
              <option value="">Any completeness</option>
              <option value="complete">Only complete</option>
              <option value="incomplete">Only incomplete</option>
            </select>

            <select
              value={`${sortBy}:${sortDir}`}
              onChange={(e) => {
                const [sb, sd] = e.target.value.split(':');
                setSortBy(sb);
                setSortDir(sd);
              }}
              aria-label="Sort recordings"
            >
              <option value="started_at_unix:desc">Newest first</option>
              <option value="started_at_unix:asc">Oldest first</option>
              <option value="duration_s:desc">Longest duration</option>
              <option value="sample_count:desc">Most samples</option>
              <option value="quality_score:desc">Highest quality</option>
            </select>

            <div className="tq-recws-checks" role="group" aria-label="Required channels">
              <label><input type="checkbox" checked={hasVib} onChange={(e) => setHasVib(e.target.checked)} /> VIB</label>
              <label><input type="checkbox" checked={hasAudio} onChange={(e) => setHasAudio(e.target.checked)} /> SND</label>
              <label><input type="checkbox" checked={hasRfid} onChange={(e) => setHasRfid(e.target.checked)} /> RFID</label>
            </div>

            <div className="tq-recws-filter-actions">
              {filtersActive && (
                <button type="button" className="tq-btn tq-ghost" onClick={clearFilters} data-testid="recording-clear-filters">
                  <X size={13} /> Clear
                </button>
              )}
              {compareIds.length >= 2 && (
                <button
                  type="button"
                  className="tq-btn tq-primary"
                  onClick={() => setShowCompare(!showCompare)}
                  data-testid="btn-toggle-compare"
                >
                  <GitCompare size={13} /> {showCompare ? 'Hide Comparison' : `Compare ${compareIds.length} Runs`}
                </button>
              )}
              <button type="button" className="tq-btn tq-ghost" onClick={() => loadWorkspace(page)} disabled={loadingSessions}>
                <RefreshCw size={13} className={loadingSessions ? 'tq-spin' : ''} /> Refresh
              </button>
            </div>
          </div>

          {/* Inline Run Comparison Table when toggled */}
          {showCompare && compareIds.length >= 2 && (
            <RunComparisonTable compareIds={compareIds} sessions={sessions} notes={notes} comparisonData={compareData} />
          )}

          {/* Sessions Table (paginated to 25 rows max) */}
          <div data-testid="recording-sessions-list" className="tq-recws-list" aria-busy={loadingSessions}>
            {sessions.length === 0 ? (
              <p className="tq-recws-empty" role="status">
                {loadingSessions
                  ? 'Loading recorded sessions…'
                  : filtersActive
                    ? 'No recorded sessions match these filters. Clear the filters to see every recording.'
                    : 'No recorded sessions yet. Start a recording above, or import a dataset below.'}
              </p>
            ) : (
              <table className="tq-recws-table">
                <colgroup>
                  <col style={{ width: '44px' }} />
                  <col />
                  <col style={{ width: '17%' }} />
                  <col style={{ width: '76px' }} />
                  <col style={{ width: '104px' }} />
                  <col style={{ width: '72px' }} />
                  <col style={{ width: '19%' }} />
                  <col style={{ width: '250px' }} />
                </colgroup>
                <thead>
                  <tr>
                    <th><abbr title="Select for comparison">Cmp</abbr></th>
                    <th>Session / Provenance</th>
                    <th>Mode & Channels</th>
                    <th>Points</th>
                    <th>Duration</th>
                    <th>Quality</th>
                    <th>Notes & Tags</th>
                    <th>Exports</th>
                  </tr>
                </thead>
                <tbody>
                  {sessions.map((s) => {
                    const cls = classificationLabel(s.classification, s.imported, s.classification_reason);
                    const qScore = s.quality?.quality_score ?? (s.quality?.valid_fraction != null ? s.quality.valid_fraction * 100 : null);
                    const isSelected = selectedSid === s.session_id;
                    const sNote = s.annotations ? (s.annotations.notes || '') : (notes[s.session_id] ?? '');
                    const sTags = s.annotations?.tags || [];
                    return (
                      <tr
                        key={s.session_id}
                        className={isSelected ? 'is-selected' : undefined}
                      >
                        <td>
                          <input
                            type="checkbox"
                            checked={compareIds.includes(s.session_id)}
                            onChange={() => toggleCompare(s.session_id)}
                            aria-label={`Select session ${s.session_id} for comparison`}
                          />
                        </td>
                        <td>
                          <button
                            type="button"
                            className="tq-linkbtn"
                            onClick={() => { setSelectedSid(s.session_id); if (activeTab === 'import') setActiveTab('preview'); }}
                            aria-pressed={isSelected}
                          >
                            <code>{s.session_id}</code>
                          </button>
                          <div className="tq-recws-badges">
                            {s.classification && (
                              <Badge tone={cls.tone} title={[s.classification, s.classification_reason].filter(Boolean).join(': ')}>
                                {cls.tone === 'ok' ? <ShieldCheck size={11} aria-hidden="true" /> : <ShieldAlert size={11} aria-hidden="true" />}
                                {cls.label}
                              </Badge>
                            )}
                            {s.incomplete && !s.recovered && (
                              <>
                                <Badge tone="warn">INCOMPLETE</Badge>
                                {isOperator && (
                                  <button
                                    type="button"
                                    className="tq-btn tq-recws-recover"
                                    onClick={() => handleRecover(s.session_id)}
                                    disabled={recoveringSid === s.session_id}
                                    data-testid={`recover-btn-${s.session_id}`}
                                  >
                                    <Wrench size={10} /> {recoveringSid === s.session_id ? 'Recovering…' : 'Recover'}
                                  </button>
                                )}
                              </>
                            )}
                            {s.recovered && (
                              <Badge tone="ok">RECOVERED</Badge>
                            )}
                          </div>
                        </td>
                        <td>
                          <div className="tq-recws-badges">
                            <Badge tone={s.mode === 'SIMULATION' ? 'sim' : undefined}>{s.mode}</Badge>
                            {s.has_vib && <Badge>VIB</Badge>}
                            {s.has_audio && <Badge>SND</Badge>}
                            {s.has_rfid && <Badge>RFID</Badge>}
                          </div>
                        </td>
                        <td>{s.readings_count ?? s.sample_count ?? 0}</td>
                        <td>{formatDuration(s.duration_s)}</td>
                        <td>
                          {qScore != null ? `${Number(qScore).toFixed(1)}%` : '—'}
                        </td>
                        <td className="tq-recws-notecell">
                          {editingNoteId === s.session_id ? (
                            <div className="tq-recws-noteedit">
                              <input
                                type="text"
                                value={noteText}
                                autoFocus
                                onChange={(e) => setNoteText(e.target.value)}
                                onKeyDown={(e) => {
                                  if (e.key === 'Enter') saveNote(s.session_id, noteText);
                                  else if (e.key === 'Escape') { e.preventDefault(); setEditingNoteId(null); }   // ends the edit, not the dialog
                                }}
                                aria-label={`Note for ${s.session_id}`}
                                placeholder="Add note…"
                              />
                              <button type="button" className="tq-btn tq-primary" onClick={() => saveNote(s.session_id, noteText)}>Save</button>
                              <button type="button" className="tq-btn tq-ghost" onClick={() => setEditingNoteId(null)} aria-label="Cancel note edit"><X size={12} aria-hidden="true" /></button>
                            </div>
                          ) : (
                            <div>
                              <button
                                type="button"
                                className="tq-linkbtn tq-small"
                                onClick={() => { setEditingNoteId(s.session_id); setNoteText(sNote); }}
                                title={sNote || undefined}
                              >
                                {sNote ? sNote.slice(0, 36) + (sNote.length > 36 ? '…' : '') : '+ Add note'}
                              </button>
                              {sTags.length > 0 && (
                                <div className="tq-recws-badges">
                                  {sTags.slice(0, 3).map((tg) => (
                                    <Badge key={tg}><Tag size={9} /> {tg}</Badge>
                                  ))}
                                </div>
                              )}
                            </div>
                          )}
                        </td>
                        <td>
                          <div className="tq-recws-exports">
                            <a
                              href={api.recordingExportUrl(s.session_id)}
                              download={`torqva_session_${s.session_id}.zip`}
                              onClick={(e) => {
                                if (getToken()) {
                                  e.preventDefault();
                                  recordingApi.downloadExport(s.session_id, 'zip').catch((err) => setActionError(err.message));
                                }
                              }}
                              className="tq-btn tq-ghost"
                              title="Download ZIP bundle"
                              data-testid={`export-zip-${s.session_id}`}
                            >
                              <Download size={11} aria-hidden="true" /> ZIP
                            </a>
                            <button
                              type="button"
                              className="tq-btn tq-ghost"
                              onClick={() => recordingApi.downloadExport(s.session_id, 'csv').catch((err) => setActionError(err.message))}
                              title="Download CSV readings"
                            >
                              CSV
                            </button>
                            <button
                              type="button"
                              className="tq-btn tq-ghost"
                              onClick={() => recordingApi.downloadExport(s.session_id, 'json').catch((err) => setActionError(err.message))}
                              title="Download JSON bundle"
                            >
                              JSON
                            </button>
                            <a
                              href={api.recordingReportUrl(s.session_id)}
                              target="_blank"
                              rel="noopener noreferrer"
                              onClick={(e) => {
                                if (getToken()) {
                                  e.preventDefault();
                                  api.openSessionReport(s.session_id).catch((err) => setActionError(err.message));
                                }
                              }}
                              className="tq-btn tq-ghost"
                              title="Open HTML session report"
                              data-testid={`view-report-${s.session_id}`}
                            >
                              <FileText size={11} aria-hidden="true" /> Report
                            </a>
                          </div>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            )}
          </div>

          {/* Pagination */}
          <div className="tq-recws-pager">
            <span className="tq-muted">
              {sessions.length === 0
                ? `0 matching sessions${facets ? ` of ${facets.total_sessions} recorded` : ''}`
                : `Showing ${(page - 1) * PAGE_SIZE + 1}–${(page - 1) * PAGE_SIZE + sessions.length} of ${total} matching sessions${facets && facets.total_sessions !== total ? ` (${facets.total_sessions} recorded)` : ''} · page ${page} / ${totalPages}`}
            </span>
            <div className="tq-row">
              <button
                type="button"
                className="tq-btn tq-ghost tq-recws-small"
                disabled={page <= 1 || loadingSessions}
                onClick={() => loadWorkspace(page - 1)}
              >
                <ChevronLeft size={13} /> Prev
              </button>
              <button
                type="button"
                className="tq-btn tq-ghost tq-recws-small"
                disabled={page >= totalPages || loadingSessions}
                onClick={() => loadWorkspace(page + 1)}
              >
                Next <ChevronRight size={13} />
              </button>
            </div>
          </div>

          {/* Details / Preview / Annotations / Compare / Import Pane */}
          <div className="tq-recws-panel">
            <div className="tq-recws-bar tq-recws-tabbar">
              <div className="tq-row">
                {[
                  { id: 'preview', label: 'Preview & Replay', icon: Activity },
                  { id: 'annotate', label: 'Annotations & Metadata', icon: Tag },
                  { id: 'compare', label: `Compare (${compareIds.length}/4)`, icon: GitCompare },
                  { id: 'import', label: 'Import Dataset', icon: Upload },
                ].map((tab) => {
                  const Icon = tab.icon;
                  const active = activeTab === tab.id;
                  return (
                    <button
                      key={tab.id}
                      type="button"
                      className={`tq-btn tq-recws-small ${active ? 'tq-primary' : 'tq-ghost'}`}
                      aria-pressed={active}
                      onClick={() => setActiveTab(tab.id)}
                      data-testid={`workspace-tab-${tab.id}`}
                    >
                      <Icon size={13} /> {tab.label}
                    </button>
                  );
                })}
              </div>
              {selectedSid && activeTab !== 'import' && activeTab !== 'compare' && (
                <span className="tq-small tq-muted">Selected: <code>{selectedSid}</code></span>
              )}
            </div>
            {selectedClass && (activeTab === 'preview' || activeTab === 'annotate') && (
              <p className="tq-recws-prov" data-testid="recording-provenance">
                <Badge tone={selectedClass.tone} title={selectedSession.classification}>{selectedClass.label}</Badge>
                {selectedSession.classification_reason && <span>{selectedSession.classification_reason}</span>}
              </p>
            )}

            {activeTab === 'preview' && (
              <div>
                {!selectedSid ? (
                  <p className="tq-recws-hint">Select a session above to inspect telemetry, quality audit, and events.</p>
                ) : loadingDetail ? (
                  <p className="tq-recws-hint">Loading telemetry preview…</p>
                ) : (
                  <div className="tq-recws-split">
                    <div>
                      <div className="tq-recws-bar tq-recws-subhead">
                        <strong>Synchronized Telemetry Replay</strong>
                        {selectedSession?.mode === 'SIMULATION' && <Badge tone="sim">SIMULATED</Badge>}
                      </div>
                      <CompactTraceSvg
                        points={previewPoints}
                        seriesDefs={[
                          { key: 'rpm', label: 'RPM', color: 'var(--tq-viz-1)', digits: 0 },
                          { key: 'current', label: 'Current (A)', color: 'var(--tq-viz-2)', digits: 2 },
                          { key: 'temp', label: 'Temp (°C)', color: 'var(--tq-viz-4)', digits: 1 },
                          { key: 'vib', label: 'Vib RMS (g)', color: 'var(--tq-viz-3)', digits: 3 },
                        ]}
                      />
                    </div>

                    <div>
                      <strong className="tq-recws-subhead">Quality & Channel Audit</strong>
                      {previewQuality ? (
                        <div className="tq-recws-audit">
                          <div className="tq-recws-badges">
                            <Badge>Valid: {previewQuality.quality_score != null ? `${previewQuality.quality_score}%` : '—'}</Badge>
                            <Badge>Rate: {previewQuality.estimated_sample_rate_hz != null ? `${previewQuality.estimated_sample_rate_hz} Hz` : '—'}</Badge>
                            <Badge>Gaps: {previewQuality.missing_nan_gaps}</Badge>
                            <Badge>Dropouts: {previewQuality.stall_dropout_count}</Badge>
                          </div>
                          <div className="tq-recws-badges">
                            {Object.entries(previewQuality.channels || {}).map(([ch, info]) => (
                              <Badge
                                key={ch}
                                tone={info.present && info.valid_count > 0 ? 'ok' : 'off'}
                              >
                                {ch}: {info.present ? `${info.valid_count}` : 'absent'}
                              </Badge>
                            ))}
                          </div>
                          <p className="tq-recws-hint">{previewQuality.suitability_summary}</p>
                        </div>
                      ) : (
                        <p className="tq-recws-hint">Quality metrics unavailable.</p>
                      )}

                      <strong className="tq-recws-subhead tq-mt">
                        Event Timeline ({(previewRows?.events || []).length})
                      </strong>
                      <div className="tq-recws-events" tabIndex={0} aria-label="Recorded events">
                        {(previewRows?.events || []).length === 0 ? (
                          <span className="tq-muted">No recorded events.</span>
                        ) : (
                          (previewRows.events || []).slice(-25).map((ev, i) => (
                            <div key={i}>
                              <code>{ev.time_s != null ? `${ev.time_s}s` : '—'}</code> · <strong>{ev.type}</strong> ({ev.level}) — {ev.details}
                            </div>
                          ))
                        )}
                      </div>
                    </div>
                  </div>
                )}
              </div>
            )}

            {activeTab === 'annotate' && (
              <div>
                {!selectedSid ? (
                  <p className="tq-recws-hint">Select a session above to edit server-persisted annotations and metadata.</p>
                ) : (
                  <form onSubmit={handleSaveAnnotations} className="tq-recws-form">
                    <label>
                      <span>Experiment Template</span>
                      <select
                        value={annForm.experiment_template}
                        onChange={(e) => {
                          const tplId = e.target.value;
                          const tpl = templates.find((t) => t.id === tplId);
                          setAnnForm((prev) => ({
                            ...prev,
                            experiment_template: tplId,
                            tags: prev.tags || (tpl?.default_tags || []).join(', '),
                          }));
                        }}
                        disabled={!isOperator}
                      >
                        <option value="">None</option>
                        {templates.map((t) => (
                          <option key={t.id} value={t.id}>{t.name}</option>
                        ))}
                      </select>
                    </label>

                    <label>
                      <span>Tags (comma-separated)</span>
                      <input
                        type="text"
                        value={annForm.tags}
                        onChange={(e) => setAnnForm({ ...annForm, tags: e.target.value })}
                        placeholder="baseline, 1800rpm, healthy"
                        disabled={!isOperator}
                      />
                    </label>

                    <label>
                      <span>Fault Label</span>
                      <input
                        type="text"
                        value={annForm.fault_label}
                        onChange={(e) => setAnnForm({ ...annForm, fault_label: e.target.value })}
                        placeholder="e.g. healthy, imbalance, looseness"
                        disabled={!isOperator}
                      />
                    </label>

                    <label>
                      <span>Severity Label</span>
                      <input
                        type="text"
                        value={annForm.severity_label}
                        onChange={(e) => setAnnForm({ ...annForm, severity_label: e.target.value })}
                        placeholder="e.g. nominal, mild, severe"
                        disabled={!isOperator}
                      />
                    </label>

                    {activeTemplateObj?.fields?.map((f) => (
                      <label key={f.key}>
                        <span>{f.label}</span>
                        {f.type === 'select' ? (
                          <select
                            value={annForm.experiment_params?.[f.key] ?? f.default ?? ''}
                            onChange={(e) => setAnnForm({ ...annForm, experiment_params: { ...annForm.experiment_params, [f.key]: e.target.value } })}
                            disabled={!isOperator}
                          >
                            {(f.options || []).map((opt) => (
                              <option key={opt} value={opt}>{opt}</option>
                            ))}
                          </select>
                        ) : (
                          <input
                            type={f.type === 'number' ? 'number' : 'text'}
                            value={annForm.experiment_params?.[f.key] ?? f.default ?? ''}
                            onChange={(e) => setAnnForm({ ...annForm, experiment_params: { ...annForm.experiment_params, [f.key]: e.target.value } })}
                            disabled={!isOperator}
                          />
                        )}
                      </label>
                    ))}

                    <label className="tq-recws-wide">
                      <span>Operator Notes</span>
                      <textarea
                        rows={2}
                        value={annForm.notes}
                        onChange={(e) => setAnnForm({ ...annForm, notes: e.target.value })}
                        placeholder="Document test conditions, physical rig setup, observations…"
                        disabled={!isOperator}
                      />
                    </label>

                    <div className="tq-recws-wide tq-recws-end">
                      <button type="submit" className="tq-btn tq-primary" disabled={!isOperator || savingAnn}>
                        {savingAnn ? 'Saving…' : 'Save Annotations'}
                      </button>
                    </div>
                  </form>
                )}
              </div>
            )}

            {activeTab === 'compare' && (
              <div>
                {compareIds.length < 2 ? (
                  <p className="tq-recws-hint">
                    Check 2 to 4 sessions in the table above to compare stats, deltas against Run 1, and aligned traces.
                  </p>
                ) : (
                  <div>
                    {loadingCompare && <p className="tq-recws-hint" role="status">Computing multi-run alignment…</p>}
                    <RunComparisonTable compareIds={compareIds} sessions={sessions} notes={notes} comparisonData={compareData} />
                    {compareData?.aligned_series?.length > 0 && (
                      <div>
                        <div className="tq-recws-bar tq-recws-subhead">
                          <strong>Aligned Multi-Run Overlay</strong>
                          <select value={compareChannel} onChange={(e) => setCompareChannel(e.target.value)} className="tq-recws-ctl" aria-label="Channel shown in the overlay">
                            <option value="rpm">RPM</option>
                            <option value="current">Current (A)</option>
                            <option value="temp">Housing Temp (°C)</option>
                            <option value="vib">Vib RMS (g)</option>
                          </select>
                        </div>
                        <CompactTraceSvg
                          points={compareData.aligned_series}
                          seriesDefs={compareData.sessions.map((r, idx) => ({
                            key: `s${idx}_${compareChannel}`,
                            label: r.session_id.slice(-14),
                            color: `var(--tq-viz-${(idx % 4) + 1})`,
                            digits: compareChannel === 'vib' ? 3 : compareChannel === 'current' ? 2 : 1,
                          }))}
                        />
                      </div>
                    )}
                  </div>
                )}
              </div>
            )}

            {activeTab === 'import' && (
              <form onSubmit={handleImportSubmit} className="tq-recws-form">
                <div className="tq-recws-wide tq-callout warn">
                  Imported datasets are always labelled <strong>IMPORTED / unverified</strong> and are never promoted to <code>VERIFIED_PHYSICAL</code>.
                </div>

                <label>
                  <span>Bundle (.zip) or Telemetry (.csv)</span>
                  <input
                    type="file"
                    accept=".zip,.csv"
                    onChange={(e) => setImportFileObj(e.target.files?.[0] || null)}
                    disabled={!isOperator || importing}
                  />
                </label>

                <label>
                  <span>Dataset Name</span>
                  <input
                    type="text"
                    value={importName}
                    onChange={(e) => setImportName(e.target.value)}
                    placeholder="Optional display slug"
                    disabled={!isOperator || importing}
                  />
                </label>

                <label>
                  <span>Mode Label</span>
                  <select value={importMode} onChange={(e) => setImportMode(e.target.value)} disabled={!isOperator || importing}>
                    <option value="PHYSICAL">PHYSICAL (unverified import)</option>
                    <option value="SIMULATION">SIMULATION</option>
                  </select>
                </label>

                <label>
                  <span>Experiment Template</span>
                  <select value={importTemplate} onChange={(e) => setImportTemplate(e.target.value)} disabled={!isOperator || importing}>
                    <option value="">None</option>
                    {templates.map((t) => (
                      <option key={t.id} value={t.id}>{t.name}</option>
                    ))}
                  </select>
                </label>

                <label>
                  <span>Tags</span>
                  <input
                    type="text"
                    value={importTags}
                    onChange={(e) => setImportTags(e.target.value)}
                    placeholder="imported, bench"
                    disabled={!isOperator || importing}
                  />
                </label>

                <label>
                  <span>Notes</span>
                  <input
                    type="text"
                    value={importNotes}
                    onChange={(e) => setImportNotes(e.target.value)}
                    placeholder="Source / context"
                    disabled={!isOperator || importing}
                  />
                </label>

                <div className="tq-recws-wide tq-recws-bar">
                  <span className="tq-muted">{importProgress != null ? `Uploading: ${importProgress}%` : 'Requires time_s and rpm headers.'}</span>
                  <button type="submit" className="tq-btn tq-primary" disabled={!isOperator || importing}>
                    <Upload size={13} aria-hidden="true" /> {importing ? 'Importing…' : 'Import Dataset'}
                  </button>
                </div>
              </form>
            )}
          </div>
        </div>

        <div className="tq-modal-foot tq-recws-foot">
          <button type="button" className="tq-btn" onClick={onClose}>
            Done
          </button>
        </div>
      </div>
    </div>
  ), document.querySelector('.tq-shell') || document.body);
}

/** Header Recording Indicator and Sessions Manager Modal */
export function RecordingIndicator({ physicalMode = false, role = 'operator' }) {
  const [status, setStatus] = useState({ active: false, session_id: null, readings_count: 0, duration_s: 0 });
  const [open, setOpen] = useState(false);

  const fetchStatus = useCallback(async () => {
    try {
      const res = await api.recordingStatus();
      if (res) setStatus(res);
    } catch (_) {
      // Backend not running or unreachable
    }
  }, []);

  useEffect(() => {
    fetchStatus();
    const id = setInterval(() => {
      if (typeof document !== 'undefined' && document.hidden) return;
      fetchStatus();
    }, 2500);
    const onVis = () => {
      if (typeof document !== 'undefined' && !document.hidden) fetchStatus();
    };
    if (typeof document !== 'undefined') document.addEventListener('visibilitychange', onVis);
    return () => {
      clearInterval(id);
      if (typeof document !== 'undefined') document.removeEventListener('visibilitychange', onVis);
    };
  }, [fetchStatus]);

  return (
    <>
      <button
        type="button"
        className={`tq-rec-indicator ${status.active ? 'active' : 'idle'}`}
        onClick={() => setOpen((prev) => !prev)}
        data-testid="recording-indicator"
        aria-label={status.active ? `Recording Active (${status.readings_count} pts)` : 'Recording Idle'}
        title={status.active ? `Recording Active: ${status.readings_count} samples recorded (${formatDuration(status.duration_s)})` : 'Telemetry Recording & Dataset Workspace'}
      >
        <span className={`tq-rec-dot ${status.active ? 'pulsing' : ''}`} aria-hidden="true">●</span>
        <span className="tq-rec-label">
          {status.active ? `REC ${formatDuration(status.duration_s)}` : 'REC'}
        </span>
      </button>

      <RecordingModal
        open={open}
        onClose={() => setOpen(false)}
        status={status}
        physicalMode={physicalMode}
        role={role}
        onStatusRefresh={fetchStatus}
      />
    </>
  );
}
