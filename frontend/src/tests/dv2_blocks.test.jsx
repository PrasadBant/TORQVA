import React from 'react';
import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent, within } from '@testing-library/react';
import { Assessment, Measure, MeasureGrid, Matrix, NextAction, EngineeringSection, Findings, MISSING_CELL } from '../shared/v2/blocks.jsx';

describe('Diagnostic Intelligence V2 building blocks', () => {
  it('a missing measurement is shown as a dash, never as zero', () => {
    render(<MeasureGrid><Measure label="Vibration" value={undefined} unit="g RMS" testid="m" /></MeasureGrid>);
    expect(screen.getByTestId('m')).toHaveTextContent('—');
    expect(screen.getByTestId('m')).not.toHaveTextContent('0');
  });

  it('a selectable measurement reports its pressed state and calls back', () => {
    const on = vi.fn();
    render(<Measure label="Speed" value="1,480" unit="RPM" selected onClick={on} testid="m" />);
    const b = screen.getByTestId('m');
    expect(b).toHaveAttribute('aria-pressed', 'true');
    fireEvent.click(b);
    expect(on).toHaveBeenCalledTimes(1);
  });

  it('every matrix cell is selectable and explains itself; a missing cell says so instead of inventing a value', () => {
    render(<Matrix title="Evidence" corner="Cause" columns={['A', 'B']} testid="mx"
      rows={[{ key: 'r1', label: 'Imbalance', cells: [{ text: 'Supports', tone: 'ok', detail: 'Vibration rose at a steady speed.' }, null] }]} />);
    expect(screen.getByRole('region', { name: /Evidence/ })).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('mx-r1-0'));
    expect(screen.getByTestId('mx-r1-0')).toHaveAttribute('aria-pressed', 'true');
    expect(document.querySelector('.dv2-readout')).toHaveTextContent('Imbalance · A: Vibration rose at a steady speed.');
    fireEvent.click(screen.getByTestId('mx-r1-1'));
    expect(screen.getByTestId('mx-r1-1')).toHaveTextContent(MISSING_CELL.text);
    expect(document.querySelector('.dv2-readout')).toHaveTextContent('No value is invented');
  });

  it('an empty matrix says so', () => {
    render(<Matrix title="Empty" columns={[]} rows={[]} emptyText="No data to compare yet." />);
    expect(screen.getByText('No data to compare yet.')).toBeInTheDocument();
  });

  it('next action: the primary button is disabled and the reason is shown when the step is not available', () => {
    render(<NextAction title="Verify recovery" label="Verify" onClick={() => {}} disabled why="No action has been applied." />);
    expect(screen.getByRole('button', { name: /Verify/ })).toBeDisabled();
    expect(screen.getByRole('note')).toHaveTextContent('No action has been applied.');
  });

  it('assessment, findings and engineering section render their text', () => {
    render(<><Assessment tone="warn" title="Attention needed">Vibration is above its reference.</Assessment><Findings items={[{ title: 'Unusual vibration', text: 'Above reference.' }]} /><EngineeringSection><p>evidence</p></EngineeringSection></>);
    expect(screen.getByRole('heading', { name: 'Attention needed' })).toBeInTheDocument();
    expect(screen.getByText('Unusual vibration')).toBeInTheDocument();
    expect(within(screen.getByTestId('dv2-engineering')).getByRole('heading', { name: 'Detailed engineering evidence' })).toBeInTheDocument();
  });
});
