// Guided wiring panel. No Three.js: the lead wires onFocusStep to the 3D view. The checklist is user-reported completion only and never gates anything else.
import React from 'react';
import { GLOSSARY, termsIn } from './glossary.js';
import { progress } from './guide.js';

/** Text with an explainer for each glossary term found in it (an <abbr> with the definition in its title, plus a visible list for touch and keyboard users). */
export function Explained({ text }) {
  const keys = termsIn(text);
  if (!text) return null;
  return (
    <>
      <span>{text}</span>
      {keys.length > 0 && (
        <span className="pin3d-terms tq-small tq-muted">
          {' '}{keys.map((k) => <abbr key={k} className="pin3d-term" tabIndex={0} title={GLOSSARY[k].text} aria-label={`${GLOSSARY[k].term}: ${GLOSSARY[k].text}`}>{GLOSSARY[k].term}?</abbr>).reduce((a, x) => (a.length ? [...a, ' ', x] : [x]), [])}
        </span>
      )}
    </>
  );
}

const PinBadge = ({ end }) => (
  <span className="pin3d-guide-pin" data-testid="pin3d-guide-pin">
    <strong>{end?.label || 'not documented'}</strong>
  </span>
);

export function GuidePanel({ model, steps, done, onToggle, onReset, index, onIndex, onFocusStep, componentFilter, onComponentFilter }) {
  const all = steps || [];
  const comps = React.useMemo(() => {
    const ids = [...new Set(all.map((s) => s.component).filter(Boolean))];
    return ids.map((id) => ({ id, name: model?.byId?.[id]?.name || model?.documentedById?.[id]?.name || id }));
  }, [all, model]);
  const view = componentFilter ? all.filter((s) => s.component === componentFilter || s.kind === 'safety') : all;
  const i = Math.min(Math.max(index || 0, 0), Math.max(view.length - 1, 0));
  const step = view[i] || null;
  const p = progress(all, done);
  const go = (n) => { const k = Math.min(Math.max(n, 0), view.length - 1); onIndex?.(k); if (view[k]) onFocusStep?.(view[k]); };
  if (!step) return <section className="pin3d-guide" data-testid="pin3d-guide"><p className="tq-muted">No guide steps are available.</p></section>;
  const isConn = step.kind === 'connection';
  return (
    <section className="pin3d-guide" data-testid="pin3d-guide" aria-label="Guided wiring">
      <header className="pin3d-guide-head">
        <p className="tq-small" data-testid="pin3d-guide-progress" role="status">{p.done} of {p.total} connections checked (user-reported)</p>
        <label className="tq-small">Component{' '}
          <select data-testid="pin3d-guide-component" value={componentFilter || ''} onChange={(e) => { onComponentFilter?.(e.target.value || null); onIndex?.(0); }}>
            <option value="">All components</option>
            {comps.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
          </select>
        </label>
      </header>

      <article className={`pin3d-guide-card pin3d-guide-${step.kind}`} data-testid="pin3d-guide-step" data-step={step.id} data-kind={step.kind} aria-live="polite">
        <p className="tq-small tq-muted">Step {i + 1} of {view.length}</p>
        <h3>{step.title}</h3>
        <p><Explained text={step.purpose} /></p>
        {step.kind === 'safety' && <ul>{(step.items || []).map((t) => <li key={t}>{t}</li>)}</ul>}
        {isConn && (
          <p className="pin3d-guide-route" aria-label={`From ${step.from?.label} to ${step.to?.label}`}>
            <PinBadge end={step.from} /> <span aria-hidden="true">{'→'}</span> <PinBadge end={step.to} />
            {step.gpio != null && <span className="tq-pill"> GPIO {step.gpio}</span>}
          </p>
        )}
        {step.why && step.kind !== 'safety' && <p><strong>Why: </strong><Explained text={step.why} /></p>}
        {step.kind !== 'note' && step.kind !== 'safety' && <p><strong>Requirements: </strong>{step.requirements || 'not recorded'}</p>}
        {step.caution && <p className="tq-callout" role="note"><strong>Caution: </strong>{step.caution}</p>}
        <p className="tq-small"><span className="tq-pill">{step.verification}</span></p>
        {isConn && (
          <label className="tq-check">
            <input type="checkbox" data-testid="pin3d-guide-check" checked={!!done?.has(step.id)} onChange={() => onToggle?.(step.id)} />
            {' '}I have made this connection
          </label>
        )}
      </article>

      <div className="pin3d-guide-nav">
        <button type="button" className="tq-btn tq-small" data-testid="pin3d-guide-prev" disabled={i <= 0} onClick={() => go(i - 1)}>Previous</button>
        <button type="button" className="tq-btn tq-small" data-testid="pin3d-guide-next" disabled={i >= view.length - 1} onClick={() => go(i + 1)}>Next</button>
        <button type="button" className="tq-btn tq-small" data-testid="pin3d-guide-reset" onClick={() => onReset?.()}>Reset checklist</button>
      </div>
      <p className="tq-small tq-muted">Ticks are your own report of what you wired. They are not checked against the rig and never affect motor control.</p>

      <ol className="pin3d-guide-list tq-small" aria-label="All steps">
        {view.map((s, k) => (
          <li key={s.id}>
            <button type="button" className="tq-btn tq-small" aria-current={k === i ? 'step' : undefined} data-testid={`pin3d-guide-item-${s.id}`} onClick={() => go(k)}>
              {s.kind === 'connection' ? (done?.has(s.id) ? '✓ ' : '○ ') : ''}{s.title}
            </button>
          </li>
        ))}
      </ol>
    </section>
  );
}

export default GuidePanel;
