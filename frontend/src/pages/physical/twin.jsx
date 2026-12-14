// Digital Twin, physical mode: maps the device stream (useDeviceStream: /device/status + the read-only WebSocket) onto the shared twin workspace.
// Read-only by construction: this module imports no command API and renders no control. A reading is shown only as the device reported it; a missing,
// invalid or stale reading stays marked as such. The shaft is animated only from a fresh, valid, physically measured speed.
import React from 'react';
import { DigitalTwin, TwinUnavailable } from '../../shared/twin.jsx';
import { physTwin } from '../../shared/twinPhysMap.js';

export { physTwin };

export function PhysTwinPage({ stream, go }) {
  if (!stream.snap && stream.error && !stream.unreachable) return <TwinUnavailable error={stream.error} onRetry={stream.refresh} />;   // the API answered with an error: state unknown
  const model = physTwin(stream.snap, { unreachable: stream.unreachable });
  return <DigitalTwin model={model} go={go} replay={{ mode: 'PHYSICAL', map: (snap) => physTwin(snap) }}
    aside={<p className="tq-muted tq-tw-aside">This page is read-only. It sends no command to the device.</p>} />;
}
