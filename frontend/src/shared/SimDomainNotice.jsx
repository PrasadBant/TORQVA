import React, { useEffect, useState } from 'react';
import { AlertPanel } from '../components/components.jsx';
import { api } from './api.js';
import { visibleInterval } from './visiblePoll.js';

// Simulation-mode intelligence pages: what the ACTIVE live detector was fitted on, and whether the current run is inside that domain
// (docs/reports/ai-intelligence-v2/MODEL_CARDS.md). Outside it the incident pipeline reports insufficient evidence and takes no corrective action
// on its own (backend/torqva/incident_pipeline/domain.py). Read-only: GET /simulation/models/status starts no fit.
export const INTEL_VIEWS = new Set(['workflow', 'diagnostics', 'predictions', 'tests', 'interventions', 'recovery', 'learning', 'evaluation']);

const STATE_TEXT = { not_initialised: 'not initialised (fitted on the first Simulation start)', fitting: 'fitting', ready: 'ready', failed: 'failed: no run starts without its model' };
const reasonText = (r) => String(r).replace(/_/g, ' ');

export default function SimDomainNotice({ view }) {
  const [st, setSt] = useState(null);
  const [err, setErr] = useState(false);
  const show = INTEL_VIEWS.has(view);
  useEffect(() => {
    if (!show) return undefined;
    let live = true;
    const load = () => api.simModelsStatus().then((s) => { if (live) { setSt(s); setErr(false); } }).catch(() => { if (live) setErr(true); });
    load();
    const stopPoll = visibleInterval(load, 15000);
    return () => { live = false; stopPoll(); };
  }, [show]);
  if (!show) return null;
  const dom = st?.domain || null;
  const outside = !!dom && dom.validated === false;
  return (
    <AlertPanel tone={outside ? 'warn' : 'info'} role="note" testid="sim-domain-notice"
      title={outside ? 'This simulation run is outside the validated domain' : 'Simulation results only, not physical validation'}>
      <span>
        The live detector is fitted on healthy runs of the nominal simulated motor at zero load and default noise, at the run&apos;s supply, 600–1800 rpm.
        Other conditions are not validated: every detector evaluated raised false alarms on 25–61 % of healthy windows on unfamiliar motors and operating ranges.
      </span>
      {outside && (
        <span data-testid="sim-domain-outside">
          {' '}Reasons: {(dom.reasons || []).map(reasonText).join('; ') || 'not stated'}. Findings are reported as insufficient evidence, and no corrective action is taken automatically.
        </span>
      )}
      {st && <span data-testid="sim-model-state">{' '}Simulation models: {STATE_TEXT[st.state] || st.state}.</span>}
      {err && <span>{' '}Model status unavailable.</span>}
    </AlertPanel>
  );
}
