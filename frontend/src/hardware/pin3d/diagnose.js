// Plain-language status of a component for the wiring studio. PURE. A reading problem is never traced to one specific wire: a sensor that does not answer may have a
// wiring problem, a power problem or a faulty device, and the software cannot tell which. No reading is produced here; only the registry's state words are explained.
const COMMON_CAUSES = [
  'a wiring problem (a loose, swapped or missing connection)',
  'a power problem (the part is not getting the supply it needs)',
  'a faulty device',
];

/**
 * component: the scene model's component (or null); item: the inventory item (or null); snap: the live snapshot ({ connection, handshake, telemetry_fresh }).
 * Returns { level: 'ok'|'fault'|'unavailable'|'stale'|'disconnected'|'unknown', label, detail, causes }.
 */
export function componentStatus(component, item, snap) {
  const name = component?.short || component?.name || item?.name || 'This part';
  const state = item?.state || component?.state || null;
  const linked = !!snap?.handshake;                                    // the same rule as the connection indicator (live.js): a completed handshake
  if (!linked) return { level: 'disconnected', label: 'No device connected', detail: `No TORQVA device is connected, so the state of ${name} is not known.`, causes: [] };
  if (!state) return { level: 'unknown', label: 'State not reported', detail: `The registry has not reported a state for ${name}.`, causes: [] };
  switch (state) {
    case 'signal_valid': case 'responding': case 'detected':
      if (snap.telemetry_fresh === false) return { level: 'stale', label: 'Reading is not fresh', detail: `${name} last reported "${item?.state_label || state}", but telemetry is not fresh right now.`, causes: [] };
      return { level: 'ok', label: item?.state_label || 'OK', detail: `${name} reports "${item?.state_label || state}".`, causes: [] };
    case 'stale':
      return { level: 'stale', label: item?.state_label || 'Stale', detail: `${name} has not reported recently.`, causes: [...COMMON_CAUSES, 'a stopped data stream'] };
    case 'unresponsive': case 'invalid_readings': case 'unidentified':
      return { level: 'fault', label: item?.state_label || 'Fault', detail: `${name} reports "${item?.state_label || state}". The software cannot tell which wire, if any, is the cause.`, causes: COMMON_CAUSES };
    case 'unavailable':
      return { level: 'unavailable', label: item?.state_label || 'Unavailable', detail: `${name} is unavailable. The software cannot tell why.`, causes: COMMON_CAUSES };
    case 'awaiting_motion': case 'awaiting_measurement': case 'configured':
      return { level: 'unknown', label: item?.state_label || 'Configured', detail: `${name} is configured and has not produced a reading to judge yet.`, causes: [] };
    default:
      return { level: 'unknown', label: item?.state_label || String(state), detail: `${name} is in state "${state}", which this view does not interpret.`, causes: [] };
  }
}
