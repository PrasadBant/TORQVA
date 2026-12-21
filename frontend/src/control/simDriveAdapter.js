// The ONE seam between Direct Manual Control (MotionPanel) and the simulated drive route.
// MotionPanel speaks the physical shapes: it sends {action, ...} and reads a device snapshot ({connection, drive, values, ...}) and a command
// record ({id, action, state, ack_reason, ...}). In Simulation mode the transport is POST /simulation/drive and the replies are shaped
// differently ({ack: {id, status, reason, type, history}, record, drive}); the three functions below translate in both directions and nothing
// else in the panel knows about the simulator. Pinned against REAL backend replies in src/tests/fixtures/sim_drive_responses.json
// and sim_status_drive.json (captured from the review backend). Nothing here reaches a /device route.

const finite = (v) => typeof v === 'number' && Number.isFinite(v);

/** Physical command body -> /simulation/drive body. Only the fields the route declares are forwarded. */
export function toSimBody(body) {
  const { action, ...rest } = body || {};
  const out = { command: action };
  for (const k of ['duty_pct', 'rpm', 'ramp_up', 'ramp_down', 'mode']) if (rest[k] !== undefined) out[k] = rest[k];
  return out;
}

// Simulated-device ack status -> the command states MotionPanel already renders (STATE_TONE / the three-step progress strip).
const STATE_OF = { ACCEPTED: 'ACKNOWLEDGED', COMPLETED: 'EXECUTED', REJECTED: 'REJECTED', NO_ACK: 'TIMED_OUT' };

/** /simulation/drive reply -> a physical-shaped command record. An unknown ack status is shown as UNKNOWN_OUTCOME, never as success. */
export function fromSimResponse(res, body) {
  const ack = res && typeof res.ack === 'object' && res.ack ? res.ack : {};
  const state = STATE_OF[String(ack.status || '').toUpperCase()] || 'UNKNOWN_OUTCOME';
  return {
    id: ack.id ?? '—',
    action: body?.action || ack.type || res?.record?.command || '—',
    state,
    ack_reason: ack.reason || null,
    reasons: state === 'REJECTED' && ack.reason ? [ack.reason] : [],
    source: 'Simulation',
    requested_by: res?.record?.user || 'operator',
    provenance: 'SIMULATED',
  };
}

const LOOP_OF = { IDLE: 'IDLE', OPEN: 'OPEN_LOOP', CLOSED: 'CLOSED_LOOP' };

/** The /status reply -> a physical-shaped snapshot. Reads ONLY status.drive and status.last_window (the measured window). It never reads
 *  status.ground_truth: the hidden true speed must not appear in an operator control. */
export function simSnapshot(status) {
  const has = !!status && status.t !== undefined && status.t !== null;
  if (!has) return { connection: 'DISCONNECTED', telemetry_fresh: false, drive: null, values: {} };
  const dr = status.drive || null;
  const w = status.last_window || null;
  const reading = (v, valid = true) => ({ valid: valid && finite(v), value: finite(v) ? v : null, stale: false });
  const closed = dr?.mode === 'CLOSED';
  return {
    connection: 'CONNECTED',
    telemetry_fresh: true,
    drive: dr ? (LOOP_OF[dr.mode] || null) : null,
    operating_mode: dr?.operating_mode || undefined,
    values: {
      rpm: reading(w?.rpm, w ? w.valid !== false : false),                 // the measured Hall reading of the last window
      duty: reading(dr?.applied_duty),
      setpoint: closed ? reading(dr?.requested_rpm) : { valid: false, value: null },
      pwm_req: reading(dr?.requested_duty),
      ramp_up: reading(dr?.ramp_up),
      ramp_down: reading(dr?.ramp_down),
    },
  };
}
