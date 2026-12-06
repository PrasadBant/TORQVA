// Diagnostic Intelligence V2: the shared building blocks of the eight diagnostic pages.
// Every page has the same two parts: an upper workspace that answers "what is the situation, why, what evidence, what next" in plain language,
// and a lower "Detailed engineering evidence" section that keeps the existing matrices, charts and calculations.
// These blocks hold no data of their own: a page passes in values the backend already computed, and a missing value is shown as unavailable,
// never as a zero or a default.
import React, { useId, useState } from 'react';
import { ArrowRight, AlertTriangle, CheckCircle2, ChevronDown, HelpCircle, Clock, WifiOff, Info } from 'lucide-react';

const TONE_ICON = { ok: CheckCircle2, warn: AlertTriangle, crit: AlertTriangle, info: Info, neutral: HelpCircle, wait: Clock, off: WifiOff };

/** The page's one-sentence conclusion: a tone, a title, a short explanation and optional actions. */
export function Assessment({ tone = 'neutral', icon, title, children, label = 'Assessment', actions = null, testid = 'dv2-assessment', state }) {
  const I = icon || TONE_ICON[tone] || Info;
  return (
    <section className={`dv2-assess tone-${tone}`} data-testid={testid} data-state={state} aria-label={label}>
      <span className="dv2-assess-icon" aria-hidden="true"><I size={24} /></span>
      <div className="dv2-assess-body">
        <span className="dv2-eyebrow">{label}</span>
        <h3 className="dv2-assess-title">{title}</h3>
        {children && <p className="dv2-assess-text">{children}</p>}
      </div>
      {actions && <div className="dv2-assess-actions">{actions}</div>}
    </section>
  );
}

/** A row of key measurements. */
export function MeasureGrid({ children, cols, label = 'Key measurements' }) {
  return <div className="dv2-measures" role="group" aria-label={label} style={cols ? { '--dv2-cols': cols } : undefined}>{children}</div>;
}

/** One measurement: a label, a value with its unit, and one short note (its source, freshness or meaning). Clickable when it selects something. */
export function Measure({ label, value, unit, note, tone, selected = false, onClick, testid, title: tip }) {
  const body = (
    <>
      <span className="dv2-measure-label">{label}</span>
      <span className={`dv2-measure-value${tone ? ` tone-${tone}` : ''}${typeof value === 'string' && value.length > 14 ? ' is-text' : ''}`}>{value ?? '—'}{unit && value != null && value !== '—' ? <span className="dv2-unit"> {unit}</span> : null}</span>
      {note && <span className="dv2-measure-note">{note}</span>}
    </>
  );
  if (!onClick) return <div className="dv2-measure" data-testid={testid} title={tip}>{body}</div>;
  return <button type="button" className={`dv2-measure is-button${selected ? ' is-selected' : ''}`} aria-pressed={selected} onClick={onClick} data-testid={testid} title={tip}>{body}</button>;
}

/** Two columns: the main interactive visualization and the plain-language reading beside it. */
export function UpperSplit({ main, aside }) {
  return <div className="dv2-split"><div className="dv2-col">{main}</div><div className="dv2-col">{aside}</div></div>;
}

/** A surface with a heading. Used for everything in the upper workspace so the pages share one rhythm. */
export function Panel({ title, sub, right, children, testid, className = '' }) {
  return (
    <section className={`dv2-panel ${className}`.trim()} data-testid={testid}>
      {(title || right) && (
        <header className="dv2-panel-head">
          <div>{title && <h3>{title}</h3>}{sub && <p className="dv2-sub">{sub}</p>}</div>
          {right && <div className="dv2-panel-right">{right}</div>}
        </header>
      )}
      {children}
    </section>
  );
}

/** Short findings: a title and one or two sentences each. */
export function Findings({ items = [], empty = 'Nothing to report.' }) {
  if (!items.length) return <p className="dv2-sub">{empty}</p>;
  return (
    <ul className="dv2-findings">
      {items.map((f, i) => (
        <li key={f.id || i} className={f.tone ? `tone-${f.tone}` : undefined} data-testid={f.testid}>
          <h4>{f.title}</h4>
          {f.text && <p>{f.text}</p>}
          {f.action && <button type="button" className="dv2-link" onClick={f.action.onClick}>{f.action.label} <ArrowRight size={13} aria-hidden="true" /></button>}
        </li>
      ))}
    </ul>
  );
}

/** The one clear next step, with at most a couple of secondary actions. */
export function NextAction({ title, text, label, onClick, disabled = false, why, secondary = [], testid = 'dv2-next', goTestid }) {
  return (
    <div className="dv2-next" data-testid={testid}>
      <h4>{title}</h4>
      {text && <p>{text}</p>}
      <div className="dv2-next-row">
        {label && (
          <button type="button" className="tq-btn tq-primary" onClick={onClick} disabled={disabled || !onClick} data-testid={goTestid || `${testid}-go`}>
            {label} <ArrowRight size={15} aria-hidden="true" />
          </button>
        )}
        {secondary.map((s) => <button key={s.label} type="button" className="tq-btn" onClick={s.onClick} disabled={s.disabled} data-testid={s.testid}>{s.label}</button>)}
      </div>
      {disabled && why && <p className="dv2-sub" role="note">{why}</p>}
    </div>
  );
}

/** The divider between the upper workspace and the engineering evidence (collapsed by default so main surface stays clean). */
export function EngineeringSection({
  title = 'Detailed engineering evidence',
  sub = 'Matrices, calculations and records that support the conclusion above.',
  chip,
  children,
  defaultOpen = false,
  open: openProp,
  onOpenChange,
  testid = 'dv2-engineering',
}) {
  const [innerOpen, setInnerOpen] = useState(defaultOpen);
  const open = openProp ?? innerOpen;
  const toggle = (e) => {
    e.preventDefault();
    const next = !open;
    if (openProp === undefined) setInnerOpen(next);
    onOpenChange?.(next);
  };
  return (
    <details className="dv2-eng" open={open} aria-label={title} data-testid={testid}>
      <summary className="dv2-eng-summary" onClick={toggle} aria-expanded={open}>
        <header className="dv2-eng-head">
          <div>
            <h2>{title}</h2>
            {sub && <p className="dv2-sub">{sub}</p>}
          </div>
          <span className="dv2-eng-right">
            {chip && <span className="dv2-chip">{chip}</span>}
            <span className="dv2-eng-toggle">
              {open ? 'Hide Technical Evidence' : 'View Technical Evidence'}
              <ChevronDown size={15} className="dv2-eng-chev" aria-hidden="true" />
            </span>
          </span>
        </header>
      </summary>
      <div className="dv2-eng-body">{children}</div>
    </details>
  );
}

export const MISSING_CELL = { text: 'Not available', tone: 'none', detail: 'No validated result exists for this cell. No value is invented.' };

/** A matrix whose every cell can be selected to read what it means. Cells: { text, tone: ok|warn|crit|accent|none, detail }. */
export function Matrix({ title, sub, corner = '', columns = [], rows = [], legend = [], testid, emptyText = 'No data to compare yet.' }) {
  const [pick, setPick] = useState(null);
  const id = useId();
  const hasRows = rows.length > 0 && columns.length > 0;
  const picked = pick && (rows.find((r) => r.key === pick.r)?.cells?.[pick.c] || MISSING_CELL);
  return (
    <Panel title={title} sub={sub} testid={testid} className="dv2-matrix-panel">
      {!hasRows ? <p className="dv2-empty">{emptyText}</p> : (
        <>
          <div className="dv2-matrix-scroll" tabIndex={0} role="region" aria-label={`${title} (scrolls sideways on narrow screens)`}>
            <table className="dv2-matrix">
              <thead><tr><th scope="col">{corner}</th>{columns.map((c) => <th key={c} scope="col">{c}</th>)}</tr></thead>
              <tbody>
                {rows.map((r) => (
                  <tr key={r.key}>
                    <th scope="row">{r.label}</th>
                    {r.cells.map((cell, ci) => {
                      const c = cell || MISSING_CELL;
                      const on = pick && pick.r === r.key && pick.c === ci;
                      return (
                        <td key={ci}>
                          <button type="button" className={`dv2-cell tone-${c.tone || 'none'}${on ? ' is-on' : ''}`} aria-pressed={on} aria-describedby={`${id}-read`}
                            onClick={() => setPick(on ? null : { r: r.key, c: ci })} data-testid={testid ? `${testid}-${r.key}-${ci}` : undefined}>{c.text}</button>
                        </td>
                      );
                    })}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {legend.length > 0 && <div className="dv2-legend">{legend.map(([tone, text]) => <span key={text} className={`tone-${tone}`}><i aria-hidden="true" />{text}</span>)}</div>}
          <div id={`${id}-read`} className="dv2-readout" aria-live="polite">
            {picked
              ? <><strong>{rows.find((r) => r.key === pick.r).label} · {columns[pick.c]}:</strong> {picked.detail || picked.text}</>
              : 'Select any cell to read what it means.'}
          </div>
        </>
      )}
    </Panel>
  );
}

/** A dated list of events, newest information last. */
export function EventList({ events = [], empty = 'No events recorded.' }) {
  if (!events.length) return <p className="dv2-empty">{empty}</p>;
  return (
    <ol className="dv2-events">
      {events.map((e, i) => <li key={e.id || i}><h4>{e.title}</h4>{e.text && <p>{e.text}</p>}{e.when && <time>{e.when}</time>}</li>)}
    </ol>
  );
}

/** A named, collapsible block for the less frequently needed calculations and long explanations. With `lazy` its content is not mounted (so
 *  it fetches nothing) until it is first opened. Controlled with open/onOpenChange, or uncontrolled. */
export function Expand({ title, summary, children, defaultOpen = false, open: openProp, onOpenChange, lazy = false, testid }) {
  const [inner, setInner] = useState(defaultOpen);
  const open = openProp ?? inner;
  const [seen, setSeen] = useState(open);
  React.useEffect(() => { if (open) setSeen(true); }, [open]);
  const toggle = (e) => { e.preventDefault(); const n = !open; if (openProp === undefined) setInner(n); onOpenChange?.(n); };
  return (
    <details className="dv2-expand" open={open} data-testid={testid} id={testid}>
      <summary onClick={toggle} aria-expanded={open}><span>{title}</span>{summary && <span className="dv2-sub">{summary}</span>}</summary>
      <div className="dv2-expand-body">{(!lazy || seen) && children}</div>
    </details>
  );
}
