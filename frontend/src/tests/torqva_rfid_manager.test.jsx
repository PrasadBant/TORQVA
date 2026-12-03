import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, fireEvent, waitFor, cleanup } from '@testing-library/react';
import { RfidManagerCard } from '../device/rfidManager.jsx';
import { api } from '../shared/api.js';

const H1 = '795860dc1264b03e';
const snap = (over = {}) => ({ handshake: true, connection: 'CONNECTED', drive: 'IDLE', rfid: { health: 1, events: [], keys: { keys: [], count: 0, max: 8, enrolling: false, left_s: 0, persisted: true, stale: false }, ...over } });
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

describe('RFID key manager', () => {
  it('shows the reader, the empty list and offers enrolment only to an operator with a stopped motor', () => {
    render(<RfidManagerCard snap={snap()} operator />);
    expect(screen.getByText('READER ONLINE')).toBeInTheDocument();
    expect(screen.getByText(/No key is registered/)).toBeInTheDocument();
    expect(screen.getByTestId('rfid-enrol')).toBeEnabled();
    cleanup();
    render(<RfidManagerCard snap={snap()} operator={false} />);
    expect(screen.queryByTestId('rfid-enrol')).toBeNull();
    cleanup();
    render(<RfidManagerCard snap={{ ...snap(), drive: 'CLOSED_LOOP' }} operator />);
    expect(screen.getByTestId('rfid-enrol')).toBeDisabled();
  });

  it('starts an enrolment window through the API and reports the device result, not the receipt', async () => {
    const spy = vi.spyOn(api, 'rfidEnroll').mockResolvedValue({ state: 'SENT', reasons: [] });
    const { rerender } = render(<RfidManagerCard snap={snap()} operator />);
    fireEvent.click(screen.getByTestId('rfid-enrol'));
    await waitFor(() => expect(spy).toHaveBeenCalledWith(20));
    expect(await screen.findByTestId('rfid-msg')).toHaveTextContent('Enrolment open');
    const t = Date.now() / 1000 + 1;
    rerender(<RfidManagerCard operator snap={snap({ keys: { keys: [H1], count: 1, max: 8, enrolling: false, left_s: 0, persisted: true, stale: false }, events: [{ event: 'TAP', action: 'ENROLL', reason: 'KEY_ENROLLED', tag_hash: H1, received_unix: t }] })} />);
    expect(await screen.findByText(/Key enrolled/)).toBeInTheDocument();
    expect(screen.getByTestId('rfid-keys')).toHaveTextContent(H1);
  });

  it('surfaces a device refusal and a failed save, and removes a key by slot directly', async () => {
    vi.spyOn(api, 'rfidEnroll').mockResolvedValue({ state: 'REJECTED', reasons: [], ack_reason: 'MOTOR_RUNNING' });
    const { rerender } = render(<RfidManagerCard snap={snap()} operator />);
    fireEvent.click(screen.getByTestId('rfid-enrol'));
    expect(await screen.findByText(/MOTOR_RUNNING/)).toBeInTheDocument();
    const rm = vi.spyOn(api, 'rfidRemove').mockResolvedValue({ state: 'SENT' });
    rerender(<RfidManagerCard operator snap={snap({ keys: { keys: [H1], count: 1, max: 8, enrolling: false, left_s: 0, persisted: false, stale: false } })} />);
    expect(screen.getByText(/last save failed/)).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText(`Remove key ${H1}`));
    await waitFor(() => expect(rm).toHaveBeenCalledWith(1));
  });
});
