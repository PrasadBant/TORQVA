import React from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { api } from '../shared/api.js';
import { ActionWorkspace } from '../pages/interventions/ActionWorkspace.jsx';

const v = (value) => ({ value, valid: true, stale: false });
const mkSnap = (o = {}) => ({
  connection: 'CONNECTED', origin: 'physical_device', handshake: true, telemetry_fresh: true, drive: 'CLOSED_LOOP', safety_state: 'OK',
  values: { rpm: v(1480), setpoint: v(1480) }, command_status: { rpm_feedback_available: true, requested_rpm: 1480, control_mode: 'CLOSED_LOOP' }, ...o,
});
const rec = {
  recommendation_id: 'REC-PHY-0001', key: 'hypothetical_reduce_demand', title: 'Reduce speed to 1,000 rpm', status: 'available_for_review', incident_id: 'INC-PHY-0003',
  proposed_action_type: 'reduce_demand_whatif',
  whatif_scenario: { hypothetical_operating_change: { scenario_type: 'reduce_demand', target_rpm: 1000 }, assumptions: { initial_rpm: 1480 } },
};
const cmdRec = (state, id = 41) => ({ id, action: 'SET_SPEED', params: { rpm: 1000 }, state, reasons: [], ack_reason: '' });

function Harness({ stream, mode = 'PHYSICAL', r = rec, ctx = {}, setCtx = () => {}, canControl = true, go }) {
  return <ActionWorkspace mode={mode} stream={stream} rec={r} canControl={canControl} ctx={ctx} setCtx={setCtx} incidentId="INC-PHY-0003" go={go} onRecorded={() => {}} />;
}

let deviceCommand; let recIntervention;
beforeEach(() => {
  deviceCommand = vi.spyOn(api, 'deviceCommand').mockResolvedValue(cmdRec('SENT'));
  recIntervention = vi.spyOn(api, 'recIntervention').mockResolvedValue({ intervention: { intervention_id: 'INT-PHY-0001' } });
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); window.sessionStorage.clear(); });

describe('Page 5 corrective-action executor', () => {
  it('sends nothing on mount or remount, even when a command id is remembered', () => {
    const stream = { snap: mkSnap(), commands: [cmdRec('EXECUTED')], refresh: () => {} };
    const { unmount } = render(<Harness stream={stream} ctx={{ commandId: 41, commandRecommendationId: 'REC-PHY-0001', recommendationId: 'REC-PHY-0001' }} />);
    unmount();
    render(<Harness stream={stream} ctx={{ commandId: 41, commandRecommendationId: 'REC-PHY-0001', recommendationId: 'REC-PHY-0001' }} />);
    expect(deviceCommand).not.toHaveBeenCalled();
    expect(recIntervention).not.toHaveBeenCalled();
    // the remembered command is read back from the bridge's log, not re-sent
    expect(screen.getByTestId('rc5-status')).toHaveAttribute('data-state', 'executed');
    expect(screen.getByTestId('rc5-apply')).toBeDisabled();
  });

  it('Scenario C: previews the exact command, sends it once on a double click, links the record to the command id, and offers recovery', async () => {
    const setCtx = vi.fn(); const go = vi.fn();
    const stream = { snap: mkSnap(), commands: [], refresh: () => {} };
    render(<Harness stream={stream} setCtx={setCtx} go={go} />);
    expect(screen.getByTestId('rc5-preview')).toHaveTextContent('SET_SPEED');
    expect(screen.getByTestId('rc5-preview')).toHaveTextContent('1,000 rpm');
    expect(screen.getByTestId('rc5-preview')).toHaveTextContent('Can be sent now');
    const apply = screen.getByTestId('rc5-apply');
    await act(async () => { fireEvent.click(apply); fireEvent.click(apply); });
    await waitFor(() => expect(recIntervention).toHaveBeenCalledTimes(1));
    expect(deviceCommand).toHaveBeenCalledTimes(1);
    expect(deviceCommand).toHaveBeenCalledWith({ action: 'SET_SPEED', rpm: 1000 });
    const [mode, body] = recIntervention.mock.calls[0];
    expect(mode).toBe('PHYSICAL');
    expect(body).toMatchObject({ command_id: 41, recommendation_id: 'REC-PHY-0001', incident_id: 'INC-PHY-0003', planned_only: false, idempotency_key: 'cmd-41' });
    expect(body.execution_state).toBeUndefined();                       // the page never claims a state; the backend takes it from the bridge
    expect(setCtx).toHaveBeenCalledWith(expect.objectContaining({ commandId: 41, actionId: 'INT-PHY-0001' }));
    await waitFor(() => expect(screen.getByTestId('rc5-receipt')).toHaveTextContent('INT-PHY-0001'));
    fireEvent.click(screen.getByTestId('rc5-verify'));
    expect(go).toHaveBeenCalledWith('recovery');
  });

  it('a second press after the command was sent does nothing, so a command is never duplicated', async () => {
    const stream = { snap: mkSnap(), commands: [], refresh: () => {} };
    render(<Harness stream={stream} />);
    await act(async () => { fireEvent.click(screen.getByTestId('rc5-apply')); });
    await waitFor(() => expect(screen.getByTestId('rc5-apply')).toBeDisabled());
    await act(async () => { fireEvent.click(screen.getByTestId('rc5-apply')); });
    expect(deviceCommand).toHaveBeenCalledTimes(1);
  });

  it('Scenario F: with the motor stopped the button is disabled, the reason is shown, and nothing can be sent', () => {
    const stream = { snap: mkSnap({ drive: 'IDLE', values: { rpm: v(0), setpoint: v(0) } }), commands: [], refresh: () => {} };
    render(<Harness stream={stream} />);
    expect(screen.getByTestId('rc5-apply')).toBeDisabled();
    expect(screen.getByTestId('rc5-blockers')).toHaveTextContent(/would START it/);
    fireEvent.click(screen.getByTestId('rc5-apply'));
    expect(deviceCommand).not.toHaveBeenCalled();
  });

  it('revalidates at click time: a snapshot that changed after render is what decides', async () => {
    const stream = { snap: mkSnap(), commands: [], refresh: () => {} };
    const { rerender } = render(<Harness stream={stream} />);
    expect(screen.getByTestId('rc5-apply')).not.toBeDisabled();
    // the motor is stopped by someone else; the state update arrives
    rerender(<Harness stream={{ ...stream, snap: mkSnap({ drive: 'IDLE', values: { rpm: v(0), setpoint: v(0) } }) }} />);
    fireEvent.click(screen.getByTestId('rc5-apply'));
    expect(deviceCommand).not.toHaveBeenCalled();
  });

  it('Scenario I: STOP is available and sends immediately, while a reduction is still being requested', async () => {
    let release; deviceCommand.mockImplementationOnce(() => new Promise((r) => { release = r; }));
    deviceCommand.mockResolvedValue({ id: 42, action: 'STOP', params: {}, state: 'SENT', reasons: [] });
    const stream = { snap: mkSnap(), commands: [], refresh: () => {} };
    render(<Harness stream={stream} />);
    await act(async () => { fireEvent.click(screen.getByTestId('rc5-apply')); });
    expect(screen.getByTestId('rc5-apply')).toBeDisabled();
    expect(screen.getByTestId('rc5-stop')).not.toBeDisabled();
    await act(async () => { fireEvent.click(screen.getByTestId('rc5-stop')); });
    expect(deviceCommand).toHaveBeenNthCalledWith(2, { action: 'STOP' });
    await act(async () => { release(cmdRec('SENT')); });
  });

  it('a newer STOP supersedes the reduction in the status', () => {
    const stream = { snap: mkSnap(), commands: [{ id: 42, action: 'STOP', params: {}, state: 'EXECUTED', reasons: [] }, cmdRec('EXECUTED')], refresh: () => {} };
    render(<Harness stream={stream} ctx={{ commandId: 41, commandRecommendationId: 'REC-PHY-0001', recommendationId: 'REC-PHY-0001' }} />);
    expect(screen.getByTestId('rc5-status')).toHaveAttribute('data-state', 'superseded');
  });

  it('a request that fails without an answer is "execution uncertain" and is never resent', async () => {
    deviceCommand.mockRejectedValueOnce(new TypeError('Failed to fetch'));
    const stream = { snap: mkSnap(), commands: [], refresh: () => {} };
    render(<Harness stream={stream} />);
    await act(async () => { fireEvent.click(screen.getByTestId('rc5-apply')); });
    await waitFor(() => expect(screen.getByTestId('rc5-status')).toHaveAttribute('data-state', 'uncertain'));
    expect(screen.getByTestId('rc5-apply')).toBeDisabled();            // it may have reached the motor: no second send is offered
    await act(async () => { fireEvent.click(screen.getByTestId('rc5-apply')); });
    expect(deviceCommand).toHaveBeenCalledTimes(1);
    expect(recIntervention).not.toHaveBeenCalled();                    // and no record claims it happened
  });

  it('a refusal by the backend (4xx) is "failed", with the reason; the command may be requested again', async () => {
    const err = Object.assign(new Error('requires role operator'), { status: 403 });
    deviceCommand.mockRejectedValueOnce(err);
    const stream = { snap: mkSnap(), commands: [], refresh: () => {} };
    render(<Harness stream={stream} />);
    await act(async () => { fireEvent.click(screen.getByTestId('rc5-apply')); });
    await waitFor(() => expect(screen.getByTestId('rc5-status')).toHaveAttribute('data-state', 'failed'));
    expect(screen.getByTestId('rc5-status')).toHaveTextContent('requires role operator');
  });

  it('a command the device refused is recorded as failed, never as executed, and no action record claims success', async () => {
    deviceCommand.mockResolvedValueOnce({ ...cmdRec('REJECTED'), reasons: ['RPM_OUT_OF_RANGE'] });
    const stream = { snap: mkSnap(), commands: [{ ...cmdRec('REJECTED'), reasons: ['RPM_OUT_OF_RANGE'] }], refresh: () => {} };
    render(<Harness stream={stream} />);
    await act(async () => { fireEvent.click(screen.getByTestId('rc5-apply')); });
    await waitFor(() => expect(screen.getByTestId('rc5-status')).toHaveAttribute('data-state', 'failed'));
    expect(recIntervention).not.toHaveBeenCalled();
  });

  it('the action record failing to save does not resend the command and offers a retry that only saves', async () => {
    recIntervention.mockRejectedValueOnce(new Error('backend busy'));
    const stream = { snap: mkSnap(), commands: [cmdRec('ACKNOWLEDGED')], refresh: () => {} };
    render(<Harness stream={stream} />);
    await act(async () => { fireEvent.click(screen.getByTestId('rc5-apply')); });
    const retry = await screen.findByTestId('rc5-retry-save');
    await act(async () => { fireEvent.click(retry); });
    await waitFor(() => expect(recIntervention).toHaveBeenCalledTimes(2));
    expect(deviceCommand).toHaveBeenCalledTimes(1);
  });

  it('Scenario L: in simulation nothing can reach the command path, the apply button does not exist, and STOP is not shown', async () => {
    const simRec = { ...rec, simulation_action: { action: 'REDUCE_SPEED', target_rpm: 1000 } };
    const stream = { snap: mkSnap(), commands: [], refresh: () => {} };
    render(<Harness stream={stream} mode="SIMULATION" r={simRec} />);
    expect(screen.queryByTestId('rc5-apply')).toBeNull();
    expect(screen.queryByTestId('rc5-stop')).toBeNull();
    expect(screen.getByTestId('rc5-blockers')).toHaveTextContent(/simulation/i);
    expect(deviceCommand).not.toHaveBeenCalled();
  });

  it('a viewer cannot send, sees why, and may not record; the physical STOP stays available', () => {
    const stream = { snap: mkSnap(), commands: [], refresh: () => {} };
    render(<Harness stream={stream} canControl={false} />);
    expect(screen.getByTestId('rc5-apply')).toBeDisabled();
    expect(screen.getByTestId('rc5-blockers')).toHaveTextContent(/role/i);
    expect(screen.queryByTestId('rc5-manual')).toBeNull();
    expect(screen.getByTestId('rc5-stop')).not.toBeDisabled();
  });

  it('a manual action is recorded as reported by the operator, with no command and no claim that the device did it', async () => {
    const inspection = { recommendation_id: 'REC-PHY-0002', key: 'inspect_cooling_thermal', proposed_action_type: 'cooling_inspection', title: 'Inspect cooling', status: 'available_for_review' };
    const setCtx = vi.fn();
    render(<Harness stream={{ snap: mkSnap(), commands: [], refresh: () => {} }} r={inspection} setCtx={setCtx} />);
    expect(screen.queryByTestId('rc5-apply')).toBeNull();
    fireEvent.click(screen.getByText(/I did this myself/));
    fireEvent.change(screen.getByTestId('rc5-manual-note'), { target: { value: 'cleared the vent' } });
    await act(async () => { fireEvent.click(screen.getByTestId('rc5-manual-record')); });
    await waitFor(() => expect(recIntervention).toHaveBeenCalledTimes(1));
    const [, body] = recIntervention.mock.calls[0];
    expect(body).toMatchObject({ category: 'cooling_maintenance', recommendation_id: 'REC-PHY-0002', observations: 'cleared the vent', planned_only: false });
    expect(body.command_id).toBeUndefined();
    expect(deviceCommand).not.toHaveBeenCalled();
    expect(setCtx).toHaveBeenCalledWith(expect.objectContaining({ actionId: 'INT-PHY-0001' }));
  });

  it('a command sent for option A is never shown against option B after B is selected and the page is remounted', async () => {
    const recB = { ...rec, recommendation_id: 'REC-PHY-0002', key: 'hypothetical_reduce_demand', title: 'Another reduction' };
    const stream = { snap: mkSnap(), commands: [cmdRec('EXECUTED')], refresh: () => {} };
    // what the page's context holds after the send for A and then selecting B: selection moved recommendationId, the command link did not
    const ctx = { commandId: 41, commandRecommendationId: 'REC-PHY-0001', recommendationId: 'REC-PHY-0002' };
    const { unmount } = render(<Harness stream={stream} r={recB} ctx={ctx} />);
    expect(screen.queryByTestId('rc5-status')).toBeNull();
    expect(screen.queryByTestId('rc5-receipt')).toBeNull();
    expect(screen.getByTestId('rc5-apply')).not.toBeDisabled();
    unmount();
    render(<Harness stream={stream} r={rec} ctx={ctx} />);
    expect(screen.getByTestId('rc5-status')).toHaveAttribute('data-state', 'executed');
    expect(screen.getByTestId('rc5-apply')).toBeDisabled();
  });

  it('a remembered command with no recommendation link is attributed to no option', () => {
    const stream = { snap: mkSnap(), commands: [cmdRec('EXECUTED')], refresh: () => {} };
    render(<Harness stream={stream} ctx={{ commandId: 41 }} />);
    expect(screen.queryByTestId('rc5-status')).toBeNull();
  });
});
