// Recovery Verification. Page 6 — evaluates pre/post intervention telemetry, 3-way healthy reference comparisons, stability, and recurrence without writing to hardware.
import React from 'react';
import { RecoveryVerificationPage } from '../recovery/RecoveryVerificationPage.jsx';

export function PhysicalRecoveryPage({ go, role, stream, d, stale = false, banner = null, simView = null, physicalMode = true }) {
  return (
    <RecoveryVerificationPage
      mode={physicalMode ? 'PHYSICAL' : 'SIMULATION'}
      stream={stream}
      d={d}
      role={role}
      go={go}
      stale={stale}
      banner={banner}
      simWorkbenchNode={physicalMode ? null : simView}
    />
  );
}
