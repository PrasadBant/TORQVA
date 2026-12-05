import React, { useEffect, useId, useRef, useState, useSyncExternalStore } from 'react';
import {
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  Compass,
  HelpCircle,
  Info,
  Layers,
  Loader2,
  ShieldAlert,
  Sparkles,
  X,
} from 'lucide-react';

/**
 * Shared Intelligence UI/UX workspace primitives (Sections A-G, Level 1-3 progressive disclosure,
 * plain-language contextual help, chart interpretability guides, unified states, and per-mode context).
 *
 * Strictly presentational: never computes synthetic metrics, alters thresholds, or crosses modes.
 */

export const TERMS = {
  reconstruction_error: {
    label: 'Reconstruction error',
    plain: 'Measures how far the motor acoustic signature sits from the trained healthy baseline.',
    detail: 'Normalized so 1.0 equals the calibrated healthy ceiling. Sustained readings above 1.0 warrant inspection alongside speed and sensor health.',
  },
  multivariate_score: {
    label: 'Multivariate anomaly score',
    plain: 'Combined distance from healthy operation across speed, current, temperature, and vibration together.',
    detail: 'Captures cross-sensor shifts (for example higher current than expected at a given RPM) that single-channel thresholds miss.',
  },
  operating_regime: {
    label: 'Operating regime',
    plain: 'The motor speed and load zone where current readings are compared against matching healthy data.',
    detail: 'Idle, acceleration, steady cruise, and high-RPM zones naturally have different heat, current, and acoustic baselines.',
  },
  forecast_horizon: {
    label: 'Forecast horizon',
    plain: 'How far ahead in time the prediction projects motor trends (for example 30s to 120s).',
    detail: 'Uncertainty widens naturally at longer horizons; always inspect the upper prediction band against safety limits.',
  },
  prediction_interval: {
    label: 'Prediction interval',
    plain: 'Expected lower-to-upper range around the forecast rather than a single point guess.',
    detail: 'Sized using held-out forecast residuals (conformal calibration) in the active mode.',
  },
  conformal_calibration: {
    label: 'Conformal calibration',
    plain: 'Distribution-free error calibration that sizes forecast uncertainty bands from past residuals.',
    detail: 'Simulation conformal bounds apply to simulated runs only and do not guarantee coverage on uncalibrated physical motors.',
  },
  reference_calibration: {
    label: 'Healthy reference calibration',
    plain: 'Verified healthy runs used to anchor normal behavior across operating speeds.',
    detail: 'Physical calibration requires driven physical recordings at operating RPM; stationary runs cannot validate moving-motor baselines.',
  },
  auroc: {
    label: 'AUROC',
    plain: 'Separation accuracy between faulty and healthy windows (0.50 = random chance, 1.00 = perfect).',
    detail: 'Independent of a single fixed cutoff threshold, making it useful when comparing candidate detectors.',
  },
  abstention: {
    label: 'Safe abstention',
    plain: 'The AI holds back from making an anomaly claim when input signals are clipped, quiet, or off-regime.',
    detail: 'Prevents false alarms caused by sensor dropouts, disconnected microphones, or unfamiliar speed zones.',
  },
  int8_quantization: {
    label: 'INT8 quantization',
    plain: '8-bit integer weight compression so the tiny neural model runs in microseconds on the microcontroller.',
    detail: 'Preserves detection quality while shrinking memory footprint under 1 KB on the ESP32-S3.',
  },
  champion_challenger: {
    label: 'Champion-challenger promotion',
    plain: 'A candidate update replaces the current active reference only after beating it on frozen benchmarks.',
    detail: 'Enforces explicit provenance, sign-off gates, and rollback safety before any update affects live judgment.',
  },
  recovery_sustained: {
    label: 'Sustained recovery',
    plain: 'Confirms metrics return toward healthy baseline and stay stable across the full observation window.',
    detail: 'Protects against declaring false recovery if heat or friction rises again shortly after a quick change.',
  },
  root_cause: {
    label: 'Root-cause ranking',
    plain: 'Orders plausible physical explanations by how well multi-sensor evidence and tests support them.',
    detail: 'Conflicting sensor evidence lowers certainty and highlights distinguishing checks to confirm the cause.',
  },
  signal_health: {
    label: 'Signal health check',
    plain: 'Verifies audio and sensor quality (clipping, flatness, sampling rate) before running inference.',
    detail: 'Corrupted or dead-channel inputs force upstream abstention instead of speculative anomaly alerts.',
  },
  skill_score: {
    label: 'Forecast skill score',
    plain: 'How much better the forecaster performs than simply repeating the latest value (0 = no gain).',
    detail: 'A score near 0 means noise or erratic actuation dominates over predictable physical drift.',
  },
  false_positive_rate: {
    label: 'False-positive rate',
    plain: 'Fraction of genuinely healthy windows incorrectly flagged as an anomaly.',
    detail: 'Lower is better; excessive false positives cause alert fatigue during normal speed changes.',
  },
};

export function TermHelp({ term, label, inline = true, className = '' }) {
  const entry = TERMS[term];
  const [open, setOpen] = useState(false);
  const wrapRef = useRef(null);
  const popId = useId();

  useEffect(() => {
    if (!open) return undefined;
    const onKey = (e) => { if (e.key === 'Escape') setOpen(false); };
    const onDown = (e) => {
      if (wrapRef.current && !wrapRef.current.contains(e.target)) setOpen(false);
    };
    window.addEventListener('keydown', onKey);
    window.addEventListener('mousedown', onDown);
    return () => {
      window.removeEventListener('keydown', onKey);
      window.removeEventListener('mousedown', onDown);
    };
  }, [open]);

  if (!entry) return label ? <span className={className}>{label}</span> : null;

  return (
    <span
      ref={wrapRef}
      className={`tq-term-wrap ${inline ? 'is-inline' : ''} ${className}`.trim()}
      data-testid={`term-help-${term}`}
    >
      {label && <span className="tq-term-label">{label}</span>}
      <button
        type="button"
        className="tq-term-btn"
        aria-expanded={open}
        aria-controls={popId}
        aria-label={`Explain ${entry.label}`}
        title={`${entry.label}: ${entry.plain}`}
        onClick={() => setOpen((v) => !v)}
      >
        <HelpCircle size={15} aria-hidden="true" />
      </button>
      {open && (
        <span id={popId} role="note" className="tq-term-popover">
          <span className="tq-term-pop-head">
            <strong>{entry.label}</strong>
            <button
              type="button"
              className="tq-term-close"
              aria-label={`Close ${entry.label} explanation`}
              onClick={() => setOpen(false)}
            >
              <X size={12} aria-hidden="true" />
            </button>
          </span>
          <span className="tq-term-plain">{entry.plain}</span>
          {entry.detail && <span className="tq-term-detail">{entry.detail}</span>}
        </span>
      )}
    </span>
  );
}

const TONE_ICON = {
  ok: CheckCircle2,
  warn: AlertTriangle,
  crit: ShieldAlert,
  info: Info,
  neutral: Compass,
};

/**
 * Section B — Immediate Conclusion Banner.
 * Gives operators a concise 4-part summary above the primary KPIs & visualizations without altering engine logic.
 */
export function ConclusionBanner({
  tone = 'neutral',
  headline,
  what,
  why,
  reliability,
  next,
  actionLabel,
  onAction,
  testId = 'conclusion-banner',
  extra,
}) {
  const Icon = TONE_ICON[tone] || Compass;
  return (
    <section
      className={`tq-ux-conclusion is-${tone}`}
      data-testid={testId}
      aria-label="Current diagnostic conclusion"
    >
      <div className="tq-ux-concl-top">
        <div className="tq-ux-concl-title">
          <Icon size={18} aria-hidden="true" />
          <strong>{headline || 'Current summary'}</strong>
        </div>
        {(extra || (actionLabel && typeof onAction === 'function')) && (
          <div className="tq-ux-concl-actions">
            {extra && <div className="tq-ux-concl-extra">{extra}</div>}
            {actionLabel && typeof onAction === 'function' && (
              <button type="button" className="tq-btn tq-sm tq-primary" onClick={onAction}>
                {actionLabel} <ArrowRight size={14} aria-hidden="true" />
              </button>
            )}
          </div>
        )}
      </div>
      <div className="tq-ux-concl-grid">
        {what && (
          <div className="tq-ux-concl-cell">
            <span className="tq-ux-concl-k">What is happening</span>
            <p className="tq-ux-concl-v">{what}</p>
          </div>
        )}
        {why && (
          <div className="tq-ux-concl-cell">
            <span className="tq-ux-concl-k">Why it matters</span>
            <p className="tq-ux-concl-v">{why}</p>
          </div>
        )}
        {reliability && (
          <div className="tq-ux-concl-cell">
            <span className="tq-ux-concl-k">Confidence &amp; reliability</span>
            <p className="tq-ux-concl-v">{reliability}</p>
          </div>
        )}
        {next && (
          <div className="tq-ux-concl-cell">
            <span className="tq-ux-concl-k">Recommended next step</span>
            <p className="tq-ux-concl-v">{next}</p>
          </div>
        )}
      </div>
    </section>
  );
}

/**
 * Structured workspace section header wrapper for Sections C, D, E, F, G.
 */
export function WorkspaceSection({
  id,
  stepLabel,
  title,
  helpTerm,
  summary,
  badge,
  actions,
  children,
  className = '',
  compact = false,
  testId,
}) {
  const headingId = id || undefined;
  return (
    <section
      className={`tq-ux-section ${compact ? 'is-compact' : ''} ${className}`.trim()}
      aria-labelledby={headingId}
      data-testid={testId}
    >
      <div className="tq-ux-sec-head">
        <div className="tq-ux-sec-titles">
          {stepLabel && <span className="tq-ux-sec-eyebrow">{stepLabel}</span>}
          <div className="tq-ux-sec-row">
            <h3 id={headingId} className="tq-ux-sec-title">{title}</h3>
            {helpTerm && <TermHelp term={helpTerm} />}
            {badge}
          </div>
          {summary && <p className="tq-ux-sec-sub">{summary}</p>}
        </div>
        {actions && <div className="tq-ux-sec-actions">{actions}</div>}
      </div>
      <div className="tq-ux-sec-body">{children}</div>
    </section>
  );
}

/**
 * Chart interpretability bar — explains What it shows, How to read, Current indication, and Limitations.
 */
export function ChartGuide({
  title = 'How to read this chart',
  shows,
  howToRead,
  reading,
  limitations,
  onExplain,
  defaultOpen = false,
}) {
  const [open, setOpen] = useState(defaultOpen);
  return (
    <div className="tq-ux-guide" data-open={open}>
      <div className="tq-ux-guide-bar">
        <button
          type="button"
          className="tq-ux-guide-toggle"
          aria-expanded={open}
          onClick={() => setOpen((v) => !v)}
        >
          <HelpCircle size={14} aria-hidden="true" />
          <span>{title}</span>
        </button>
        {reading && <span className="tq-ux-guide-reading">{reading}</span>}
        {typeof onExplain === 'function' && (
          <button type="button" className="tq-ux-guide-ask" onClick={onExplain}>
            <Sparkles size={13} aria-hidden="true" /> Explain chart
          </button>
        )}
      </div>
      {open && (
        <div className="tq-ux-guide-grid">
          {shows && <div><b>Shows</b><span>{shows}</span></div>}
          {howToRead && <div><b>Read</b><span>{howToRead}</span></div>}
          {reading && <div><b>Now</b><span>{reading}</span></div>}
          {limitations && <div><b>Note</b><span>{limitations}</span></div>}
        </div>
      )}
    </div>
  );
}

/**
 * Collapsible disclosure for secondary methodology, technical parameters, and deep history.
 */
export function AdvancedDisclosure({ title = 'Advanced technical details', summary, children, defaultOpen = false, testId }) {
  return (
    <details className="tq-ux-disclosure" open={defaultOpen || undefined} data-testid={testId}>
      <summary>
        <span>{title}</span>
        {summary && <small>{summary}</small>}
      </summary>
      <div className="tq-ux-disclosure-body">{children}</div>
    </details>
  );
}

/**
 * Unified empty / loading / error / unavailable state card for intelligence workspaces.
 */
export function AnalysisStatePanel({
  kind = 'empty',
  title,
  detail,
  actionLabel,
  onAction,
  testId,
}) {
  const map = {
    loading: { cls: 'is-loading', Icon: Loader2, fallbackTitle: 'Loading engineering analysis' },
    error: { cls: 'is-error', Icon: ShieldAlert, fallbackTitle: 'Could not load analysis' },
    unavailable: { cls: 'is-unavailable', Icon: AlertTriangle, fallbackTitle: 'Measurement unavailable' },
    empty: { cls: 'is-empty', Icon: Compass, fallbackTitle: 'Waiting for data' },
  };
  const cfg = map[kind] || map.empty;
  const Icon = cfg.Icon;
  return (
    <div className={`tq-ux-state ${cfg.cls}`} data-testid={testId || `ux-state-${kind}`}>
      <Icon size={18} className={kind === 'loading' ? 'tq-spin' : undefined} aria-hidden="true" />
      <div className="tq-ux-state-body">
        <strong>{title || cfg.fallbackTitle}</strong>
        {detail && <p>{detail}</p>}
      </div>
      {actionLabel && typeof onAction === 'function' && (
        <button type="button" className="tq-btn tq-sm" onClick={onAction}>{actionLabel}</button>
      )}
    </div>
  );
}

/**
 * Inline subtle indicator showing how Level 1 / Level 2 (Default) / Level 3 relate to Beginner / Operator / Engineer.
 */
export function DepthHint({ level = 'operator' }) {
  const copy = {
    beginner: 'Level 1 · Summary view: plain-language takeaway and key status',
    operator: 'Level 2 · Default workspace: active metrics, primary charts, and next actions',
    engineer: 'Level 3 · Technical view: thresholds, calibration residuals, provenance, and raw internals',
  };
  return (
    <span className="tq-ux-depth-hint" data-testid="depth-hint">
      <Layers size={12} aria-hidden="true" /> {copy[level] || copy.operator}
    </span>
  );
}

/* --------------------------------------------------------------------------
 * Per-mode Shared Analysis Context (PHYSICAL and SIMULATION strictly isolated)
 * -------------------------------------------------------------------------- */

// The context carries identifiers only. Records are always re-read from the backend by id, so a stale copy can never disagree with the
// authoritative one. Each mode has its own entry, kept in sessionStorage so a refresh keeps the selection; a Simulation id is never
// readable from Physical mode because the two are stored and read under different keys.
const initialModeContext = () => ({
  incidentId: null,
  sessionId: null,
  recommendationId: null,
  wbSelection: null,
  focusLabel: null,
  sourcePage: null,
  anomalySignature: null,     // the anomaly selected on Anomaly Detection
  affectedSignals: [],        // its measurements (signal keys)
  hypothesisId: null,         // the cause selected on Root Cause Analysis
  actionId: null,             // the corrective-action record (intervention id) created on Action Recommendations
  commandId: null,            // the device command receipt id that action produced
  commandRecommendationId: null, // the recommendation that command was sent for; written with commandId and never by selection
  updatedAt: null,
});
const CTX_KEYS = Object.keys(initialModeContext()).filter((k) => k !== 'updatedAt');
const ctxStorageKey = (mode) => `torqva.ctx.${mode}`;
function loadModeContext(mode) {
  const base = initialModeContext();
  try {
    const raw = typeof window !== 'undefined' ? window.sessionStorage.getItem(ctxStorageKey(mode)) : null;
    if (!raw) return base;
    const o = JSON.parse(raw);
    CTX_KEYS.forEach((k) => { if (o && k in o) base[k] = o[k]; });
    if (!Array.isArray(base.affectedSignals)) base.affectedSignals = [];
  } catch { /* unreadable stored context: start empty */ }
  return base;
}
function saveModeContext(mode, ctx) {
  try {
    const o = {}; CTX_KEYS.forEach((k) => { o[k] = ctx[k]; });
    window.sessionStorage.setItem(ctxStorageKey(mode), JSON.stringify(o));
  } catch { /* storage unavailable: the context lives in memory only */ }
}

const contextStore = {
  PHYSICAL: loadModeContext('PHYSICAL'),
  SIMULATION: loadModeContext('SIMULATION'),
};

const listeners = new Set();

function modeKey(mode) {
  return mode === 'PHYSICAL' ? 'PHYSICAL' : 'SIMULATION';
}

export function getAnalysisContext(mode) {
  return contextStore[modeKey(mode)];
}

export function setAnalysisContext(mode, patch) {
  const key = modeKey(mode);
  const prev = contextStore[key];
  const next = {
    ...prev,
    ...patch,
    updatedAt: Date.now(),
  };
  const same = (k) => (Array.isArray(prev[k]) || Array.isArray(next[k]) ? JSON.stringify(prev[k] || []) === JSON.stringify(next[k] || []) : prev[k] === next[k]);
  const changed = CTX_KEYS.some((k) => !same(k));
  if (!changed) return;
  contextStore[key] = next;
  saveModeContext(key, next);
  listeners.forEach((fn) => fn());
}

export function resetAnalysisContext(mode) {
  if (mode) {
    contextStore[modeKey(mode)] = initialModeContext();
    saveModeContext(modeKey(mode), contextStore[modeKey(mode)]);
  } else {
    contextStore.PHYSICAL = initialModeContext();
    contextStore.SIMULATION = initialModeContext();
    saveModeContext('PHYSICAL', contextStore.PHYSICAL);
    saveModeContext('SIMULATION', contextStore.SIMULATION);
  }
  listeners.forEach((fn) => fn());
}

export function useAnalysisContext(mode) {
  const key = modeKey(mode);
  const snap = useSyncExternalStore(
    (cb) => {
      listeners.add(cb);
      return () => listeners.delete(cb);
    },
    () => contextStore[key],
    () => contextStore[key],
  );
  return [snap, (patch) => setAnalysisContext(key, patch)];
}

/**
 * Section F — Related Pages & Carried Context Continuity Bar.
 */
export function RelatedPagesBar({
  mode,
  currentRoute,
  go,
  links = [],
  summary,
  maxLinks = 2,
  testId = 'related-pages-bar',
}) {
  const [ctx] = useAnalysisContext(mode);
  const contextBits = [
    ctx?.incidentId ? `Incident ${ctx.incidentId}` : null,
    ctx?.sessionId ? `Session ${ctx.sessionId}` : null,
    ctx?.focusLabel || null,
  ].filter(Boolean);
  const visibleLinks = links.filter((l) => l.route && l.route !== currentRoute).slice(0, maxLinks);

  if (!visibleLinks.length && !contextBits.length) return null;

  return (
    <nav className="tq-ux-related" aria-label="Related intelligence workspaces" data-testid={testId}>
      <div className="tq-ux-rel-meta">
        <span className="tq-ux-rel-eyebrow">Next step</span>
        {summary && <span className="tq-ux-rel-summary">{summary}</span>}
        {contextBits.length > 0 && (
          <span className="tq-ux-rel-ctx" data-testid="carried-context-pill">
            {mode === 'PHYSICAL' ? 'Physical' : 'Simulation'}: {contextBits.join(' · ')}
          </span>
        )}
      </div>
      {visibleLinks.length > 0 && typeof go === 'function' && (
        <div className="tq-ux-rel-links">
          {visibleLinks.map((l) => (
            <button
              key={l.route}
              type="button"
              className={`tq-btn tq-sm ${l.primary ? 'tq-primary' : ''}`.trim()}
              aria-label={`Continue to ${l.label}`}
              onClick={() => go(l.route)}
            >
              {l.label} <ArrowRight size={14} aria-hidden="true" />
            </button>
          ))}
        </div>
      )}
    </nav>
  );
}
