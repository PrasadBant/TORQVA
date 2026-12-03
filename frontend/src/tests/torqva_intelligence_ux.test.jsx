import React from 'react';
import { fireEvent, render, screen, act } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  AnalysisStatePanel,
  ChartGuide,
  ConclusionBanner,
  DepthHint,
  RelatedPagesBar,
  TermHelp,
  getAnalysisContext,
  resetAnalysisContext,
  setAnalysisContext,
} from '../shared/IntelligenceWorkspace.jsx';

describe('IntelligenceWorkspace UX primitives', () => {
  afterEach(() => {
    act(() => { resetAnalysisContext(); });
  });

  it('renders ConclusionBanner with all four diagnostic pillars and triggers action CTA', () => {
    const onAction = vi.fn();
    render(
      <ConclusionBanner
        tone="warn"
        headline="Transient deviation observed"
        what="Current sits above speed baseline."
        why="Elevated load raises thermal slope."
        reliability="Simulation data only — never physical motor proof."
        next="Inspect competing causes in Diagnostic Investigation."
        actionLabel="Investigate"
        onAction={onAction}
      />,
    );

    const banner = screen.getByTestId('conclusion-banner');
    expect(banner).toHaveTextContent('Transient deviation observed');
    expect(banner).toHaveTextContent('Current sits above speed baseline.');
    expect(banner).toHaveTextContent('Simulation data only');
    fireEvent.click(screen.getByRole('button', { name: /Investigate/i }));
    expect(onAction).toHaveBeenCalledTimes(1);
  });

  it('toggles TermHelp popover and dismisses cleanly on Escape', () => {
    render(<TermHelp term="reconstruction_error" label="Score" />);
    const btn = screen.getByRole('button', { name: /Explain Reconstruction error/i });
    expect(btn).toHaveAttribute('aria-expanded', 'false');

    fireEvent.click(btn);
    expect(btn).toHaveAttribute('aria-expanded', 'true');
    const note = screen.getByRole('note');
    expect(note).toHaveTextContent(/1\.0 equals the calibrated healthy ceiling/i);

    fireEvent.keyDown(window, { key: 'Escape' });
    expect(btn).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByRole('note')).toBeNull();
  });

  it('toggles ChartGuide details and fires Explain chart callback', () => {
    const onExplain = vi.fn();
    render(
      <ChartGuide
        title="How to read score trajectory"
        shows="Normalized deviation over time."
        howToRead="Values >= 1.0 cross the healthy ceiling."
        reading="0.82 (normal)"
        limitations="Simulated envelope only."
        onExplain={onExplain}
      />,
    );

    const toggle = screen.getByRole('button', { name: /How to read score trajectory/i });
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByText(/Values >= 1\.0 cross the healthy ceiling/i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /Explain chart/i }));
    expect(onExplain).toHaveBeenCalledTimes(1);
  });

  it('strictly isolates PHYSICAL vs SIMULATION context and renders RelatedPagesBar', () => {
    act(() => {
      setAnalysisContext('PHYSICAL', { incidentId: 'INC-PHYS-9', sourcePage: 'workflow' });
      setAnalysisContext('SIMULATION', { incidentId: 'INC-SIM-4', sessionId: 'sim_run_12', sourcePage: 'diagnostics' });
    });

    expect(getAnalysisContext('PHYSICAL').incidentId).toBe('INC-PHYS-9');
    expect(getAnalysisContext('PHYSICAL').sessionId).toBeNull();
    expect(getAnalysisContext('SIMULATION').incidentId).toBe('INC-SIM-4');

    const go = vi.fn();
    const { rerender } = render(
      <RelatedPagesBar
        mode="SIMULATION"
        currentRoute="diagnostics"
        go={go}
        links={[
          { route: 'diagnostics', label: 'Anomaly Detection' },
          { route: 'predictions', label: 'Failure Prediction', primary: true },
        ]}
      />,
    );

    expect(screen.getByTestId('carried-context-pill')).toHaveTextContent('Simulation');
    expect(screen.getByTestId('carried-context-pill')).toHaveTextContent('INC-SIM-4');
    expect(screen.getByTestId('carried-context-pill')).not.toHaveTextContent('INC-PHYS-9');
    expect(screen.queryByRole('button', { name: /Anomaly Detection/i })).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: /Failure Prediction/i }));
    expect(go).toHaveBeenCalledWith('predictions');

    rerender(
      <RelatedPagesBar
        mode="PHYSICAL"
        currentRoute="diagnostics"
        go={go}
        links={[{ route: 'tests', label: 'Diagnostic Investigation' }]}
      />,
    );
    expect(screen.getByTestId('carried-context-pill')).toHaveTextContent('INC-PHYS-9');
    expect(screen.getByTestId('carried-context-pill')).not.toHaveTextContent('INC-SIM-4');
  });

  it('renders unified AnalysisStatePanel and DepthHint variants without internal C1-C6 tokens', () => {
    render(
      <div>
        <DepthHint level="operator" />
        <AnalysisStatePanel
          kind="unavailable"
          title="Physical reference uncalibrated"
          detail="6 stationary physical runs only; driven runs are required before physical scoring."
        />
      </div>,
    );
    expect(screen.getByTestId('depth-hint')).toHaveTextContent(/Level 2 · Default workspace/i);
    expect(screen.getByTestId('ux-state-unavailable')).toHaveTextContent(/Physical reference uncalibrated/i);
    expect(document.body.textContent).not.toMatch(/\b[Cc][1-6]\b/);
  });
});
