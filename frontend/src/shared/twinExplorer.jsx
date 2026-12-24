// Explore mode of the Digital Twin, page side: the searchable component tree and the plain-language card. It changes
// only what the drawing shows. Every reading on the card is one the page already has; a missing one is shown as unavailable.
import React, { useEffect, useMemo, useRef } from 'react';
import { AlertTriangle, ChevronRight, Eye, EyeOff, Search, X } from 'lucide-react';
import { ProvBadge } from '../components/components.jsx';
import { COMPONENT } from './twinParts.js';
import { GUIDE, PRESENCE, SIGNAL, guideReadings } from './twinGuide.js';
import { hide, isHidden, parentOf, searchTree, unhide } from './twinExplore.js';

/** Search field over the tree. Without explore mode the tree appears only while something is typed, so the panel keeps its usual content. */
export function ComponentSearch({ query, setQuery }) {
  const input = useRef(null);
  return (
    <div className="tq-tw-search">
      <Search size={14} aria-hidden="true" />
      <input ref={input} type="search" value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Find a component" aria-label="Find a component" data-testid="twin-search"
        onKeyDown={(e) => {
          if (e.key === 'Escape' && query) { e.preventDefault(); e.stopPropagation(); setQuery(''); }
          if (e.key === 'ArrowDown') { const first = document.querySelector('.tq-tw-tree [data-row]'); if (first) { e.preventDefault(); first.focus(); } }
        }} />
      {query && <button type="button" onClick={() => { setQuery(''); input.current?.focus(); }} aria-label="Clear the search" data-testid="twin-search-clear"><X size={14} aria-hidden="true" /></button>}
    </div>
  );
}

function Row({ id, no, child, more, view, setView, selected, onSelect, alert }) {
  const c = COMPONENT[id], gone = isHidden(view, id);
  return (
    <div className={`tq-tw-row${child ? ' is-child' : ''}${selected === id ? ' is-sel' : ''}${gone ? ' is-gone' : ''}`}>
      <button type="button" data-row className="tq-tw-row-main" aria-pressed={selected === id} onClick={() => onSelect(id)} data-testid={`twin-tree-${id}`}>
        <span className="tq-tw-no" aria-hidden="true">{no}</span><span className="tq-tw-row-name">{c.name}</span>
        {alert && <AlertTriangle size={13} className={`tq-tw-row-alert is-${alert}`} role="img" aria-label="evidence names this component" />}
        {more > 0 && <span className="tq-tw-row-more"><ChevronRight size={12} aria-hidden="true" />{more} parts</span>}
      </button>
      {view.explore && <button type="button" className="tq-tw-row-eye" onClick={() => setView((v) => (gone ? unhide(v, id) : hide(v, id)))} aria-label={`${gone ? 'Show' : 'Hide'} ${c.name}`} title={gone ? 'Show' : 'Hide'} aria-pressed={gone} data-testid={`twin-eye-${id}`}>
        {gone ? <EyeOff size={14} aria-hidden="true" /> : <Eye size={14} aria-hidden="true" />}
      </button>}
    </div>
  );
}

/** The component tree. Arrow keys move between the rows; the pieces of a component are listed under it while it (or one of them) is selected, or found by the search. */
export function ComponentTree({ query, view, setView, selected, onSelect, items }) {
  const groups = useMemo(() => searchTree(query), [query]);
  const root = useRef(null), family = parentOf(selected) || selected, searching = !!query.trim();
  // a part picked on the model: bring its row into the visible piece of the list, without scrolling the page
  useEffect(() => {
    const box = root.current, el = selected && box?.querySelector(`[data-testid="twin-tree-${selected}"]`);
    if (!el) return;
    const a = el.getBoundingClientRect(), b = box.getBoundingClientRect();
    if (a.top < b.top + 8 || a.bottom > b.bottom - 8) box.scrollTop += a.top - b.top - box.clientHeight / 2 + a.height / 2;
  }, [selected]);
  const alertOf = Object.fromEntries(items.map((i) => [i.id, i.alert]));
  const count = groups.reduce((n, g) => n + g.items.reduce((m, i) => m + (searching && !i.hit ? 0 : 1) + i.children.length, 0), 0);
  const onKeyDown = (e) => {
    if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(e.key)) return;
    const rows = [...root.current.querySelectorAll('[data-row]')], at = rows.indexOf(document.activeElement);
    if (at < 0) return;
    e.preventDefault();
    rows[{ ArrowDown: Math.min(rows.length - 1, at + 1), ArrowUp: Math.max(0, at - 1), Home: 0, End: rows.length - 1 }[e.key]].focus();
  };
  const row = (id, no, child, more) => <Row key={id} id={id} no={no} child={child} more={more} view={view} setView={setView} selected={selected} onSelect={onSelect} alert={alertOf[id]} />;
  return (
    <div className="tq-tw-tree" ref={root} onKeyDown={onKeyDown} role="group" aria-label="Component tree" data-testid="twin-tree">
      {searching && <p className="tq-tw-hint tq-muted" role="status" data-testid="twin-search-count">{count ? `${count} found` : 'Nothing found. Try a word such as speed, magnet or wire.'}</p>}
      {groups.map((g) => (
        <section key={g.label} aria-label={g.label}>
          <h4>{g.label}</h4>
          <ul>
            {g.items.map((i) => {
              const open = i.children.length > 0 && (searching || family === i.id);
              return (
                <li key={i.id}>
                  {row(i.id, i.no, false, open ? 0 : i.children.length)}
                  {open && <ul>{i.children.map((c) => <li key={c.id}>{row(c.id, c.no, true)}</li>)}</ul>}
                </li>
              );
            })}
          </ul>
        </section>
      ))}
    </div>
  );
}

/** The plain-language card of one component. hasValue / shown: the page's own rules for printing a reading. */
export function GuideCard({ id, parts, hasValue, shown, onSelect }) {
  const g = GUIDE[id];
  if (!g) return null;
  const pres = PRESENCE[g.presence], sig = SIGNAL[g.signal], reads = guideReadings(id, parts);
  return (
    <section className="tq-tw-guide" aria-label="In simple words" data-testid="twin-guide">
      <p className="tq-tw-guide-what"><strong>{g.what}</strong> <span className="tq-muted">{g.where}</span></p>
      <dl>
        <div><dt>How it works</dt><dd>{g.how}</dd></div>
        <div><dt>Why it matters</dt><dd>{g.why}</dd></div>
        <div><dt>Signs of trouble</dt><dd><ul>{g.signs.map((s) => <li key={s}>{s}</li>)}</ul></dd></div>
      </dl>
      {reads.length > 0 && (
        <div className="tq-tw-guide-reads" data-testid="twin-guide-reads">
          <h4>{g.signal === 'indirect' ? 'Readings that may show it' : 'Related readings'}</h4>
          <ul>
            {reads.map(({ part, keys, reading }) => (
              <li key={keys[0]}><button type="button" onClick={() => onSelect(part)} disabled={part === id}>
                <span>{reading ? reading.label : COMPONENT[part].name}</span>
                <strong className={`tq-num${hasValue(reading) ? '' : ' is-na'}`}>{shown(reading)}{reading?.status === 'stale' ? ' (stale)' : ''}</strong>
                {hasValue(reading) && <ProvBadge kind={reading.prov} />}
              </button></li>
            ))}
          </ul>
          {g.signal === 'indirect' && <p className="tq-tw-hint tq-muted">A change here is a hint, not proof that this part is the cause.</p>}
        </div>
      )}
      <ul className="tq-tw-status2" data-testid="twin-guide-status">
        <li title={pres.text}><b>{pres.label}</b><span>{pres.text}</span></li>
        <li title={sig.text}><b>{sig.label}</b><span>{sig.text}</span></li>
      </ul>
    </section>
  );
}
