// Searchable connection table (Engineering mode and the compact side list). No Three.js. Colour is always paired with the category's text tag.
import React from 'react';
import { SIGNAL_CATEGORY } from '../pinStyle.js';
import { VERIFICATION_TEXT } from './guide.js';

const DIR = { out: 'out (controller drives)', in: 'in (controller reads)', bidir: 'two-way' };
const SOURCE = { firmware: 'Firmware pin table', documented: 'Documented intent' };

const Swatch = ({ category }) => {
  const c = SIGNAL_CATEGORY[category] || SIGNAL_CATEGORY.digital;
  return <span className="pin3d-conn-cat"><i className="pin3d-conn-swatch" aria-hidden="true" style={{ background: c.hex, display: 'inline-block', width: '0.8em', height: '0.8em', marginRight: '0.35em', borderRadius: 2 }} />{c.tag}</span>;
};

export function ConnectionTable({ model, rows, selectedId, onSelect, compact, query, onQuery }) {
  const list = rows || [];
  const pick = (r) => onSelect?.(r);
  const onKey = (e, r) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); pick(r); } };
  const undocumented = model?.undocumented || [];
  return (
    <div className={`pin3d-conntable${compact ? ' is-compact' : ''}`}>
      <input type="search" className="pin3d-conn-search" data-testid="pin3d-conn-search" aria-label="Search connections by GPIO, signal, component or protocol" placeholder="Search GPIO, signal, part, protocol"
        value={query || ''} onChange={(e) => onQuery?.(e.target.value)} />
      <table className="pin3d-conn-table" data-testid="pin3d-conn-table">
        <caption className="tq-small tq-muted">{list.length} connection{list.length === 1 ? '' : 's'}. Firmware rows are configured in firmware and need verification; documented rows are intent from the docs, not verified on the rig.</caption>
        <thead>
          {compact
            ? <tr><th scope="col">Signal</th><th scope="col">From to To</th><th scope="col">GPIO</th><th scope="col">Status</th></tr>
            : <tr><th scope="col">Signal</th><th scope="col">From</th><th scope="col">To</th><th scope="col">GPIO</th><th scope="col">Protocol</th><th scope="col">Direction</th><th scope="col">Purpose</th><th scope="col">Voltage</th><th scope="col">Status</th></tr>}
        </thead>
        <tbody>
          {list.map((r) => {
            const sel = r.id === selectedId;
            const status = <><span>{SOURCE[r.source] || r.source}</span><br /><span className="tq-small tq-muted">{VERIFICATION_TEXT[r.verification] || r.verification}</span></>;
            return (
              <tr key={r.id} data-testid={`pin3d-conn-row-${r.id}`} tabIndex={0} aria-selected={sel} className={sel ? 'is-selected' : undefined} onClick={() => pick(r)} onKeyDown={(e) => onKey(e, r)}>
                <td><Swatch category={r.category} /> <span>{r.signal}</span></td>
                {compact
                  ? <td>{r.from.label} {'→'} {r.to.label}</td>
                  : <><td>{r.from.label}</td><td>{r.to.label}</td></>}
                <td>{r.gpio != null ? r.gpio : '–'}</td>
                {!compact && <><td>{r.protocol || '–'}</td><td>{r.direction ? DIR[r.direction] || r.direction : '–'}</td><td>{r.purpose}</td><td>{r.voltage || 'not recorded'}</td></>}
                <td>{status}</td>
              </tr>
            );
          })}
          {list.length === 0 && <tr><td colSpan={compact ? 4 : 9} className="tq-muted">No connection matches.</td></tr>}
        </tbody>
      </table>
      {undocumented.length > 0 && (
        <section className="pin3d-conn-undocumented tq-callout" data-testid="pin3d-conn-undocumented">
          <h4>Not documented / not verified</h4>
          <ul>{undocumented.map((u) => <li key={u.id}><strong>{model?.byId?.[u.component]?.short || u.component || 'Rig'}{u.terminal ? ` ${u.terminal}` : ''}:</strong> {u.text}</li>)}</ul>
        </section>
      )}
    </div>
  );
}

export default ConnectionTable;
