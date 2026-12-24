// Component Info for one piece inside or on a component (a motor part, the disc magnet, a group of wires). It adds to the plain-language card what supports the
// drawn shape and what the piece belongs to. No sensor measures such a piece itself, so nothing here is a health statement about it.
import React from 'react';
import { COMPONENT } from '../twinParts.js';

/** head / guide / evidence: rendered by the page, which owns the rules for readings and evidence. */
export default function PartCard({ id, onSelect, head, guide, evidence }) {
  const c = COMPONENT[id], parent = COMPONENT[c.parent];
  const siblings = Object.values(COMPONENT).filter((p) => p.parent === c.parent && p.node === c.node && p.id !== id);
  return (
    <div className="tq-tw-detail" data-testid="twin-detail" aria-live="polite">
      {head}
      {guide}
      <dl className="tq-tw-facts" data-testid="twin-part-facts">
        <div><dt>Material</dt><dd>{c.material}</dd></div>
        <div><dt>How the shape is drawn</dt><dd>{c.basis}. Not measured on this unit.</dd></div>
      </dl>
      <section className="tq-tw-sec" aria-labelledby={`tw-rel-${id}`}>
        <h4 id={`tw-rel-${id}`}>Belongs to</h4>
        <div className="tq-tw-partlinks">
          <button type="button" className="tq-linkbtn" onClick={() => onSelect(parent.id)}>{parent.name}</button>
          {siblings.map((s) => <button key={s.id} type="button" className="tq-linkbtn" onClick={() => onSelect(s.id)}>{s.name}</button>)}
        </div>
      </section>
      {evidence}
      <div className="tq-tw-detail-foot">
        <button type="button" className="tq-btn tq-btn-sm" onClick={() => onSelect(parent.id)} data-testid="twin-back-parent">Back to {parent.name}</button>
        <button type="button" className="tq-btn tq-btn-sm" onClick={() => onSelect(null)} data-testid="twin-back-rig">Back to rig</button>
      </div>
    </div>
  );
}
