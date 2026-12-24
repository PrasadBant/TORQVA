// The step card of a guided tour, shown over the model: "Guided inspection" (one component at a time, from the outside in) and "How it works" (from the
// electrical input to the turning shaft). It only changes the view and the selection. What moves in "How it works" is an illustration and says so.
import React, { useEffect, useRef } from 'react';
import { ArrowLeft, ArrowRight, X } from 'lucide-react';
import { COMPONENT } from '../twinParts.js';
import { GUIDE } from '../twinGuide.js';
import { NUMBER, TOURS, toStep } from '../twinExplore.js';
import { STREAM_COLORS, STREAM_LABEL, demoColors } from './streams.js';

export default function TourCard({ tour, step, setOpts, onSelect, onEnd, reduced }) {
  const { label, steps } = TOURS[tour], s = steps[step], last = step === steps.length - 1;
  const head = useRef(null);
  const go = (at) => { setOpts((o) => toStep(o, tour, at)); onSelect(steps[at].focus); };
  useEffect(() => { head.current?.focus({ preventScroll: true }); }, [tour]);
  const c = COMPONENT[s.id], how = tour === 'how';
  const onKeyDown = (e) => {
    const to = { ArrowRight: step + 1, ArrowLeft: step - 1, Home: 0, End: steps.length - 1 }[e.key];
    if (to === undefined || to < 0 || to >= steps.length) return;
    e.preventDefault(); e.stopPropagation(); go(to);
  };
  return (
    <section className="tq-t3-tour" aria-label={`${label}, step ${step + 1} of ${steps.length}`} data-testid="t3-tour" data-step={s.id} onKeyDown={onKeyDown}>
      <header>
        <span className="tq-tw-eyebrow">{label} · {step + 1} of {steps.length}</span>
        {how && <span className="tq-t3-illus" data-testid="t3-tour-note">Illustration, not live data</span>}
        <button type="button" className="tq-t3-tool is-icon" onClick={onEnd} aria-label={`End: ${label}`} title="End and show the whole model" data-testid="t3-tour-end"><X size={14} aria-hidden="true" /></button>
      </header>
      <div aria-live="polite">
        <h4 ref={head} tabIndex={-1} data-testid="t3-tour-title">{how ? s.title : `${NUMBER[s.id]} · ${c.name}`}</h4>
        <p>{how ? s.text : `${GUIDE[s.id].where} ${GUIDE[s.id].what}`}</p>
        {how && reduced && <p className="tq-muted">Shown without movement: your system asks for reduced motion.</p>}
      </div>
      {how && <ul className="tq-t3-keys" aria-label="What the colours mean">{demoColors(s.demo).map((k) => <li key={k}><i style={{ background: STREAM_COLORS[k] }} aria-hidden="true" />{STREAM_LABEL[k]}</li>)}</ul>}
      <footer>
        <button type="button" className="tq-btn tq-btn-sm" onClick={() => go(step - 1)} disabled={step === 0} data-testid="t3-tour-back"><ArrowLeft size={14} aria-hidden="true" />Back</button>
        <div className="tq-t3-dots" aria-hidden="true">{steps.map((x, i) => <i key={x.id} className={i === step ? 'is-on' : i < step ? 'is-done' : ''} />)}</div>
        <button type="button" className="tq-btn tq-btn-sm tq-primary" onClick={() => (last ? onEnd() : go(step + 1))} data-testid="t3-tour-next">{last ? 'Finish' : 'Next'}{!last && <ArrowRight size={14} aria-hidden="true" />}</button>
      </footer>
    </section>
  );
}
