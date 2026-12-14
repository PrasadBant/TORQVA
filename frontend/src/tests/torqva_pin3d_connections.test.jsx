// GuidePanel and ConnectionTable: render, keyboard and click behaviour (no Three.js involved).
import React from 'react';
import { render, screen, fireEvent, cleanup } from '@testing-library/react';
import { vi, describe, it, expect, afterEach } from 'vitest';
import { buildSceneModel, searchConnections } from '../hardware/pin3d/scene.js';
import { buildGuide } from '../hardware/pin3d/guide.js';
import { GuidePanel } from '../hardware/pin3d/GuidePanel.jsx';
import { ConnectionTable } from '../hardware/pin3d/ConnectionTable.jsx';
import { composeInventory } from '../hardware/hwUtil.js';
import pins from './fixtures/hw_pins.json';
import descriptor from './fixtures/hw_descriptor.json';
import states from './fixtures/hw_states.json';

afterEach(cleanup);
const model = buildSceneModel(pins, composeInventory(descriptor, states));
const { steps } = buildGuide(model);

function Host({ start = 0, handlers = {} }) {
  const [i, setI] = React.useState(start);
  const [done, setDone] = React.useState(new Set());
  const [cf, setCf] = React.useState(null);
  return <GuidePanel model={model} steps={steps} done={done} index={i} onIndex={setI} componentFilter={cf} onComponentFilter={setCf}
    onToggle={(id) => setDone((d) => { const n = new Set(d); n.has(id) ? n.delete(id) : n.add(id); return n; })} onReset={() => setDone(new Set())} onFocusStep={handlers.focus || (() => {})} />;
}

describe('GuidePanel', () => {
  it('walks the steps with Next and Previous, focusing each step, and starts with safety', () => {
    const focus = vi.fn();
    render(<Host handlers={{ focus }} />);
    expect(screen.getByTestId('pin3d-guide-step').dataset.kind).toBe('safety');
    expect(screen.getByTestId('pin3d-guide-prev').disabled).toBe(true);
    fireEvent.click(screen.getByTestId('pin3d-guide-next'));
    expect(focus).toHaveBeenCalledWith(expect.objectContaining({ id: steps[1].id }));
    expect(screen.getByTestId('pin3d-guide-step').dataset.step).toBe(steps[1].id);
    fireEvent.click(screen.getByTestId('pin3d-guide-prev'));
    expect(screen.getByTestId('pin3d-guide-step').dataset.kind).toBe('safety');
  });

  it('ticks a connection step, counts it as user-reported progress, and resets', () => {
    const k = steps.findIndex((s) => s.kind === 'connection');
    render(<Host start={k} />);
    const total = steps.filter((s) => s.kind === 'connection').length;
    expect(screen.getByTestId('pin3d-guide-progress').textContent).toBe(`0 of ${total} connections checked (user-reported)`);
    const box = screen.getByLabelText('I have made this connection');
    fireEvent.click(box);
    expect(screen.getByTestId('pin3d-guide-progress').textContent).toMatch(/^1 of /);
    expect(screen.getByTestId('pin3d-guide-check').checked).toBe(true);
    fireEvent.click(screen.getByTestId('pin3d-guide-reset'));
    expect(screen.getByTestId('pin3d-guide-progress').textContent).toMatch(/^0 of /);
  });

  it('filters by component, shows "not recorded" and the A3144 VCC note, and never offers a checkbox on a note', () => {
    render(<Host />);
    fireEvent.change(screen.getByTestId('pin3d-guide-component'), { target: { value: 'a3144' } });
    const note = steps.findIndex((s) => s.component === 'a3144' && s.kind === 'note');
    expect(note).toBeGreaterThan(0);
    const view = steps.filter((s) => s.component === 'a3144' || s.kind === 'safety');
    fireEvent.click(screen.getByTestId(`pin3d-guide-item-${view.find((s) => s.kind === 'note').id}`));
    expect(screen.getByTestId('pin3d-guide-step').textContent).toMatch(/NOT VERIFIED/);
    expect(screen.queryByTestId('pin3d-guide-check')).toBeNull();
    const c = view.find((s) => s.kind === 'connection' && s.requirements == null);
    if (c) { fireEvent.click(screen.getByTestId(`pin3d-guide-item-${c.id}`)); expect(screen.getByTestId('pin3d-guide-step').textContent).toMatch(/Requirements: not recorded/); }
  });

  it('shows big from and to labels, GPIO and glossary explainers for a signal step', () => {
    const k = steps.findIndex((s) => s.connectionId?.startsWith('sig:') && /PWM|I\u00b2C|SPI/.test(s.purpose));
    expect(k).toBeGreaterThan(0);
    render(<Host start={k} />);
    const pinsShown = screen.getAllByTestId('pin3d-guide-pin').map((e) => e.textContent);
    expect(pinsShown[0]).toMatch(/^GPIO \d+$/);
    expect(screen.getByTestId('pin3d-guide-step').textContent).toMatch(/GPIO \d+/);
    expect(document.querySelectorAll('abbr[title]').length).toBeGreaterThan(0);
  });
});

describe('ConnectionTable', () => {
  it('renders every row with a colour swatch plus a text tag, selects on click and on Enter', () => {
    const onSelect = vi.fn();
    render(<ConnectionTable model={model} rows={model.connections} selectedId={null} onSelect={onSelect} query="" onQuery={() => {}} />);
    expect(screen.getByTestId('pin3d-conn-table')).toBeTruthy();
    model.connections.forEach((c) => expect(screen.getByTestId(`pin3d-conn-row-${c.id}`)).toBeTruthy());
    const sig = model.connections.find((c) => c.kind === 'signal');
    const row = screen.getByTestId(`pin3d-conn-row-${sig.id}`);
    expect(row.textContent).toMatch(/I²C|PWM|SPI|1-Wire|Digital|I²S/);
    fireEvent.click(row);
    expect(onSelect).toHaveBeenLastCalledWith(expect.objectContaining({ id: sig.id }));
    fireEvent.keyDown(row, { key: 'Enter' });
    expect(onSelect).toHaveBeenCalledTimes(2);
    expect(screen.getByTestId('pin3d-conn-undocumented').textContent).toMatch(/Not documented/);
  });

  it('search input reports the query and the parent filters the rows', () => {
    const Q = () => {
      const [q, setQ] = React.useState('');
      return <ConnectionTable model={model} rows={q ? searchConnections(model, q) : model.connections} query={q} onQuery={setQ} onSelect={() => {}} />;
    };
    render(<Q />);
    fireEvent.change(screen.getByTestId('pin3d-conn-search'), { target: { value: 'spi' } });
    const n = model.wires.filter((w) => w.cls === 'spi').length;
    expect(document.querySelectorAll('[data-testid^="pin3d-conn-row-"]').length).toBe(n);
  });

  it('compact mode has fewer columns and marks the selected row', () => {
    const { container, rerender } = render(<ConnectionTable model={model} rows={model.connections} onSelect={() => {}} compact />);
    expect(container.querySelectorAll('thead th')).toHaveLength(4);
    const id = model.connections[0].id;
    rerender(<ConnectionTable model={model} rows={model.connections} selectedId={id} onSelect={() => {}} />);
    expect(container.querySelectorAll('thead th')).toHaveLength(9);
    expect(screen.getByTestId(`pin3d-conn-row-${id}`).getAttribute('aria-selected')).toBe('true');
  });
});
