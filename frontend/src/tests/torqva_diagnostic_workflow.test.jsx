// Diagnostic Workflow coordinator (Page 1) and the shared Copilot. Every backend answer below is an explicitly labelled SYNTHETIC FIXTURE.
import React from 'react';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, fireEvent, waitFor, within, act } from '@testing-library/react';
import { setToken } from '../access/token.js';
import { DiagnosticWorkflowPage, ago } from '../pages/workflow/coordinator.jsx';
import { CopilotProvider, CopilotPanel, CopilotLauncher, Answer } from '../shared/copilot/Copilot.jsx';

const NOW = 1_800_000_000;
const ok = (b) => ({ ok: true, status: 200, json: async () => b, text: async () => JSON.stringify(b) });
const LIFE = ['collect', 'detect', 'predict', 'investigate', 'recommend', 'intervene', 'verify', 'learn'];
const INC = { id: 'PHY-INC-0001', mode: 'PHYSICAL', signature: 'NO_SHAFT_RESPONSE', title: 'Drive commanded but the shaft is not turning', summary: 'Duty ≥ 15 % for 6 s while measured speed is 0 rpm',
  severity: 'warn', state: 'DETECTED', open: true, condition_active: true, opened_at: NOW - 60, updated_at: NOW - 5, device_id: 'FIXTURE-1', session: null, links: {}, n_evidence: 1, n_events: 1, n_notes: 0 };
const DETAIL = { ...INC, evidence: [{ id: 'PHY-INC-0001-EV001', at: NOW - 60, kind: 'command_response', source: 'MEASURED', rule: 'R4', summary: 'duty ≥ 15 % for 6 s, speed 0 rpm', data: { hold_s: 6 } }],
  events: [{ id: 'PHY-INC-0001-E001', at: NOW - 60, kind: 'detected', summary: 'Duty ≥ 15 % for 6 s', evidence_ref: 'PHY-INC-0001-EV001' }], notes: [], learning: { eligible: false } };
function overview(over = {}) {
  return {
    mode: 'PHYSICAL', generated_at: NOW, condition: { state: 'ABNORMAL_BEHAVIOR_DETECTED', label: 'Abnormal behaviour detected', tone: 'warn', explanation: '1 condition' },
    active_incidents: 1, readiness: [{ key: 'telemetry', label: 'Physical telemetry', state: 'ANALYSIS_AVAILABLE', detail: '4 measured' }, { key: 'reference', label: 'Healthy reference comparison', state: 'REFERENCE_UNAVAILABLE', detail: 'none captured' }],
    last_assessment: null, situation: { what: INC.title, why: INC.summary, evidence: ['Shaft speed: 0 rpm (measured)'], next: 'Open the incident below', limitations: ['none captured'] },
    lifecycle: LIFE.map((k, i) => ({ key: k, label: `Stage ${k}`, page: ['live', 'diagnostics', 'predictions', 'tests', 'interventions', 'interventions', 'recovery', 'learning'][i], state: i === 1 ? 'active' : 'limited', detail: `detail ${k}` })),
    findings: [{ key: 'detection', label: 'Detection', page: 'diagnostics', tone: 'warn', headline: INC.title, detail: INC.summary, incident: INC.id, source: 'MEASURED' },
      { key: 'prediction', label: 'Prediction', page: 'predictions', tone: 'off', headline: 'No prediction available', detail: 'no model validated', source: null }],
    next_steps: [{ id: 'supply', label: 'Check the motor supply and driver connection', why: 'bus 0.34 V', action: { type: 'navigate', page: 'device' } }, { id: 'analyze', label: 'Analyze now', why: 'record', action: { type: 'analyze' } }],
    incidents: [INC], workflow_runs: [],
    measurements: { mode: 'PHYSICAL', handshake: true, telemetry_fresh: true, values: { rpm: { key: 'rpm', label: 'Shaft speed', unit: 'rpm', source: 'MEASURED', value: 0, age_s: 0.1 },
      rpm2: { key: 'rpm2', label: 'Speed estimate', unit: 'rpm', source: 'UNAVAILABLE', value: null, reason: 'no validated speed-estimation model', fallback: { available: false, reason: 'PWM duty is a command' } } }, firmware: { available: false } },
    ...over,
  };
}

let calls; let ov;
function server({ chat } = {}) {
  calls = [];
  vi.stubGlobal('fetch', vi.fn(async (url, opts = {}) => {
    const u = String(url).replace('/api/torqva', '');
    const path = u.split('?')[0];
    calls.push({ method: opts.method || 'GET', path, url: u, body: opts.body ? JSON.parse(opts.body) : undefined });
    if (path === '/diagnostics/overview') return ok(ov);
    if (path === '/diagnostics/analyze') return ok({ assessment: { id: 'PHY-AS-1-01', at: NOW, requested_by: 'tester', kind: 'manual', stages: [{ stage: 'Read telemetry', status: 'completed', detail: '4 measured', started_at: NOW, finished_at: NOW + 0.01 }], unavailable: ['Failure prediction'] }, overview: ov });
    if (path === `/diagnostics/incidents/${INC.id}`) return ok(DETAIL);
    if (path === '/diagnostics/incidents') return ok([INC]);
    if (path === '/diagnostics/timeline') return ok([{ ...DETAIL.events[0], incident: INC.id, incident_title: INC.title }, { id: 'x', at: NOW - 2, kind: 'operator_observation', summary: 'Checked the connector', incident: INC.id, incident_title: INC.title, by: 'olga' }]);
    if (path === '/diagnostics/sessions') return ok([{ id: '20261123_170324_physical', mode: 'PHYSICAL', duration_s: 1131.7, readings: 6059 }]);
    if (path.startsWith('/diagnostics/sessions/')) return ok({ id: 'PHY-AS-2', kind: 'historical', session: '20261123_170324_physical', samples: 6059, duration_s: 1131.7, source: 'MEASURED', findings: [{ rule: 'R4', tone: 'warn', summary: 'duty up to 50 % was commanded but measured speed stayed 0 rpm' }], signals: { rpm: { valid_fraction: 1, min: 0, max: 0 } }, derived: { energy_j: null }, basis: 'readings.csv as recorded' });
    if (path === '/workflow/patterns') return ok({ patterns: [], context: null });
    if (path === '/workflow/runs') return ok([]);
    if (path === '/copilot/status') return ok({ available: false, model: 'llama3.2:3b', reason: 'Ollama not reachable' });
    if (path === '/copilot/chat') {
      const lines = chat || [{ type: 'meta', context: [{ key: 'page', label: 'workflow · physical' }], sources: [], model: null }, { type: 'final', text: '**Answer**\nDrive commanded but the shaft is not turning.\n- Shaft speed: 0 rpm (measured)', fallback: true, reason: 'model offline', validation: { ok: true, unsupported: [], checked: 0 } }];
      return { ok: true, status: 200, body: null, text: async () => lines.map((l) => JSON.stringify(l)).join('\n'), json: async () => ({}) };
    }
    return ok([]);
  }));
}
const renderPage = (props = {}) => render(<CopilotProvider mode="PHYSICAL" device="FIXTURE-1" page="workflow"><DiagnosticWorkflowPage mode="PHYSICAL" role="operator" go={props.go || (() => {})} stream={{ snap: { last_rx_unix: NOW } }} /><CopilotPanel /></CopilotProvider>);

beforeEach(() => { ov = overview(); setToken('t'); window.sessionStorage.clear(); });
afterEach(() => { vi.unstubAllGlobals(); setToken(''); });

describe('Diagnostic Workflow coordinator', () => {
  it('shows the condition, incident count, readiness and situation from the backend overview', async () => {
    server(); renderPage();
    expect(await screen.findByTestId('dg-condition')).toHaveTextContent('Abnormal behaviour detected');
    expect(screen.getByTestId('dg-active')).toHaveTextContent('1');
    expect(screen.getByTestId('dg-readiness')).toHaveTextContent('1 of 2 available');
    expect(screen.getByTestId('dg-what')).toHaveTextContent(INC.title);
    expect(screen.queryByText(/health\s*\d+\s*%/i)).toBeNull();                   // no fabricated health percentage
  });

  it('shows the Page 7 and Page 8 summaries and links to their pages without recalculating anything', async () => {
    ov = overview({
      learning: { readiness: 'ACTIVE_MODEL', scope: 'PHYSICAL', active_model: { id: 'MDL-PHY-0002', version: 2, activated_at: NOW - 30 }, eligible_sessions: 8, required_sessions: 4, verified_physical_sessions: 8,
        latest_candidate: { id: 'MDL-PHY-0002', state: 'ACTIVE', validation_passed: true, false_alarm: 0.01 }, latest_activation: { event: 'activated', at: NOW - 30, by: 'op', model: 'MDL-PHY-0002' }, drift: 'STABLE', page: 'learning' },
      evaluation: { status: 'COMPLETED', running: null, latest: { id: 'BM-0007', finished_at: NOW - 100, seed: 1, suites: 8, headline: 'synthetic anomaly benchmark BM-0007: Page 2 recall 1.00 (n=17)' }, physical_validation: 'UNAVAILABLE', page: 'evaluation' },
    });
    server(); const go = vi.fn(); renderPage({ go });
    const card = await screen.findByTestId('dg-intel');
    expect(screen.getByTestId('dg-intel-learning')).toHaveTextContent(/active MDL-PHY-0002 \(v2\)/);
    expect(screen.getByTestId('dg-intel-learning')).toHaveTextContent(/8 of 4 qualifying recordings · 8 verified physical/);
    expect(screen.getByTestId('dg-intel-learning')).toHaveTextContent(/last activated/i);
    expect(screen.getByTestId('dg-intel-learning')).toHaveTextContent(/drift stable/i);
    expect(screen.getByTestId('dg-intel-eval')).toHaveTextContent(/Latest run BM-0007/);
    fireEvent.click(screen.getByTestId('dg-intel-learning-link')); expect(go).toHaveBeenCalledWith('learning');
    fireEvent.click(screen.getByTestId('dg-intel-eval-link')); expect(go).toHaveBeenCalledWith('evaluation');
    expect(card).not.toHaveTextContent(/\b(99|100)\s?%/);
  });

  it('Page 1 stays usable when the Page 7 and 8 summaries are absent', async () => {
    ov = overview({ learning: null, evaluation: null });
    server(); renderPage();
    expect(await screen.findByTestId('dg-condition')).toBeInTheDocument();
    expect(screen.queryByTestId('dg-intel')).toBeNull();
  });

  // Diagnostic Intelligence V2 removed the eight-stage lifecycle stepper (Collect > Detect > ... > Learn): it was a diagnostic progress tracker.
  // Each specialist page and its backend state is now one row of the findings matrix, and the next step comes from the conclusion.
  it('has no lifecycle or progress tracker; the findings matrix lists each specialist page and opens its real state', async () => {
    server(); const go = vi.fn(); renderPage({ go });
    const mx = await screen.findByTestId('dg-matrix');
    expect(screen.queryByTestId('dg-lifecycle')).toBeNull();
    expect(document.querySelector('[data-stage]')).toBeNull();
    expect(document.querySelector('.tq-steps')).toBeNull();
    fireEvent.click(within(mx).getByTestId('dg-matrix-detection-0'));
    expect(mx).toHaveTextContent('Drive commanded but the shaft is not turning');
    fireEvent.click(within(mx).getByTestId('dg-matrix-prediction-0'));
    expect(mx).toHaveTextContent('no model validated');
  });

  it('the conclusion offers one primary next action chosen from the backend state, and an abnormal motor leads to the anomaly page', async () => {
    server(); const go = vi.fn(); renderPage({ go });
    fireEvent.click(await screen.findByTestId('dv2-next-go'));
    expect(go).toHaveBeenCalledWith('diagnostics');
  });

  it('Analyze now is passive: it posts only to the analyze route and shows timestamped stages', async () => {
    server(); renderPage();
    fireEvent.click(await screen.findByTestId('dg-analyze'));
    expect(await screen.findByTestId('dg-assessment')).toHaveTextContent('Read telemetry');
    const posts = calls.filter((c) => c.method !== 'GET').map((c) => c.path);
    expect(posts).toEqual(['/diagnostics/analyze']);
    expect(calls.some((c) => /\/(workflow\/runs|device\/commands|device\/test)/.test(c.path) && c.method !== 'GET')).toBe(false);
  });

  it('next steps perform real navigation or analysis', async () => {
    server(); const go = vi.fn(); renderPage({ go });
    fireEvent.click(await screen.findByTestId('dg-step-supply'));
    expect(go).toHaveBeenCalledWith('device');
  });

  it('the incident workspace shows linked evidence, keeps the incident id, and records operator notes', async () => {
    server(); renderPage();
    const detail = await screen.findByTestId('dg-inc-detail');
    expect(detail.dataset.incident).toBe(INC.id);
    expect(within(detail).getByText('duty ≥ 15 % for 6 s, speed 0 rpm')).toBeInTheDocument();
    fireEvent.change(within(detail).getByLabelText('Note text'), { target: { value: 'Supply switched off at the bench' } });
    fireEvent.click(within(detail).getByRole('button', { name: 'Record' }));
    await waitFor(() => expect(calls.some((c) => c.path === `/diagnostics/incidents/${INC.id}/notes` && c.body.text === 'Supply switched off at the bench')).toBe(true));
  });

  it('timeline filters by event group and expands an event', async () => {
    server(); renderPage();
    fireEvent.click(await screen.findByText(/Diagnostic event timeline and audit log/i));
    const tl = await screen.findByTestId('dg-timeline');
    const list = within(tl).getByTestId('dg-tl');
    await waitFor(() => expect(within(list).getAllByRole('listitem').length).toBe(2));
    fireEvent.click(within(tl).getByRole('button', { name: /^Operator/ }));
    expect(within(list).getAllByRole('listitem')).toHaveLength(1);
    fireEvent.click(within(list).getByRole('button', { name: /Checked the connector/ }));
    expect(within(list).getByRole('button', { name: /Checked the connector/ })).toHaveAttribute('aria-expanded', 'true');
  });

  it('historical diagnosis analyses a recorded session and labels it historical', async () => {
    server(); renderPage();
    fireEvent.click(await screen.findByText(/Incident history and recorded sessions/i));
    const sel = await screen.findByTestId('dg-session-select');
    await waitFor(() => expect(sel.querySelectorAll('option').length).toBe(2));
    fireEvent.change(sel, { target: { value: '20261123_170324_physical' } });
    fireEvent.click(screen.getByTestId('dg-session-run'));
    const res = await screen.findByTestId('dg-hist-result');
    expect(res).toHaveTextContent('Historical analysis of session 20261123_170324_physical');
    expect(res).toHaveTextContent('measured speed stayed 0 rpm');
  });

  it('a disconnected device gives an honest waiting state and keeps the page usable', async () => {
    ov = overview({ condition: { state: 'TELEMETRY_UNAVAILABLE', label: 'Telemetry unavailable', tone: 'off', explanation: 'no physical device has completed the TORQVA handshake' },
      active_incidents: 0, incidents: [], situation: { what: 'No live telemetry', why: 'no physical device has completed the TORQVA handshake', evidence: [], next: 'Connect the device' },
      readiness: [{ key: 'telemetry', label: 'Physical telemetry', state: 'WAITING_FOR_TELEMETRY', detail: 'no handshake' }], measurements: { values: {}, reason: 'no handshake' } });
    server(); renderPage();
    expect(await screen.findByTestId('dg-condition')).toHaveAttribute('data-state', 'TELEMETRY_UNAVAILABLE');
    expect(screen.getByText(/No incident has been recorded in physical mode/)).toBeInTheDocument();
    expect(screen.getByTestId('dg-analyze')).toBeEnabled();
  });

  it('shows unavailable measurements with their reason instead of a number', async () => {
    server(); renderPage();
    fireEvent.click(await screen.findByText(/Technical measurements and provenance/i));
    const tech = await screen.findByTestId('dg-tech');
    const row = within(tech).getByText('Speed estimate').closest('tr');
    expect(row.dataset.source).toBe('UNAVAILABLE');
    expect(row).toHaveTextContent('—');
    expect(row).toHaveTextContent('PWM duty is a command');
  });

  it('keeps the active diagnostic tests separate, with the motor-safety note in physical mode', async () => {
    server(); renderPage();
    fireEvent.click(await screen.findByText(/Run an active diagnostic test/i));
    const sec = await screen.findByTestId('dg-active-tests');
    const note = within(sec).getByTestId('dg-safety-note');
    expect(note).toHaveTextContent('direct operator control');
    expect(note).toHaveTextContent('HEARTBEAT_LOST');                         // the link-loss behaviour the firmware source defines, scoped as not verified on the deployed board
    expect(note).toHaveTextContent('not verified on the deployed board');
    expect(note.textContent).not.toMatch(/link loss does not|software interlock/i);   // the claims this note used to make
  });

  it('an unexpected backend answer is reported, not rendered as data', async () => {
    ov = [];
    server(); renderPage();
    expect(await screen.findByText(/without a diagnostic overview/)).toBeInTheDocument();
  });
});

describe('Copilot', () => {
  it('Ask Copilot attaches the incident and mode to the question and shows the evidence answer when the model is offline', async () => {
    server(); renderPage();
    fireEvent.click(await screen.findByTestId('dg-ask-incident'));
    const panel = await screen.findByTestId('copilot-panel');
    await waitFor(() => expect(calls.some((c) => c.path === '/copilot/chat')).toBe(true));
    const body = calls.find((c) => c.path === '/copilot/chat').body;
    expect(body).toMatchObject({ mode: 'PHYSICAL', incident: INC.id, page: 'workflow' });
    expect(await within(panel).findByTestId('copilot-answer')).toHaveTextContent('Drive commanded but the shaft is not turning');
    expect(within(panel).getByText('evidence answer')).toBeInTheDocument();
    expect(within(panel).getByText(`Incident ${INC.id}`)).toBeInTheDocument();
    expect(await within(panel).findByTestId('copilot-status')).toHaveTextContent('evidence answers only');
  });

  it('context chips can be removed and the question carries only the chosen context', async () => {
    server(); renderPage();
    fireEvent.click(await screen.findByTestId('dg-ask-situation'));
    const panel = await screen.findByTestId('copilot-panel');
    await waitFor(() => expect(calls.filter((c) => c.path === '/copilot/chat')).toHaveLength(1));
    fireEvent.click(within(panel).getByRole('button', { name: 'Documents' }));
    fireEvent.change(within(panel).getByTestId('copilot-input'), { target: { value: 'What is missing?' } });
    fireEvent.click(within(panel).getByTestId('copilot-send'));
    await waitFor(() => expect(calls.filter((c) => c.path === '/copilot/chat')).toHaveLength(2));
    const body = calls.filter((c) => c.path === '/copilot/chat')[1].body;
    expect(body.include).not.toContain('documents');
    expect(body.history.map((h) => h.role)).toEqual(['user', 'assistant']);
  });

  it('threads are kept per mode and device: a physical conversation never appears in simulation', async () => {
    server();
    window.sessionStorage.setItem('torqva.copilot.PHYSICAL|FIXTURE-1', JSON.stringify([{ role: 'user', content: 'physical question' }]));
    render(<CopilotProvider mode="SIMULATION" device="simulator" page="workflow"><CopilotLauncher /><CopilotPanel /></CopilotProvider>);
    fireEvent.click(screen.getByTestId('copilot-launch'));
    const panel = await screen.findByTestId('copilot-panel');
    expect(within(panel).queryByText('physical question')).toBeNull();
    expect(within(panel).getByText('workflow · simulation')).toBeInTheDocument();
  });

  it('no internal layer id reaches the panel through streamed text or cited document headings', async () => {
    server({ chat: [{ type: 'meta', context: [{ key: 'page', label: 'workflow · physical' }], sources: [{ n: 1, path: 'docs/architecture/PROJECT_OVERVIEW.md', heading: 'AI Layers (C1–C6)' }], model: 'fixture-model' },
      { type: 'token', text: '**Answer** C1 flagged nothing [doc 1]' }, { type: 'final', text: '**Answer** C1 flagged nothing [doc 1]', fallback: false, validation: { ok: true, unsupported: [], checked: 0 } }] });
    renderPage();
    fireEvent.click(await screen.findByTestId('dg-ask-incident'));
    const panel = await screen.findByTestId('copilot-panel');
    const ans = await within(panel).findByTestId('copilot-answer');
    await waitFor(() => expect(ans).not.toHaveAttribute('aria-busy'));
    fireEvent.click(within(ans).getByRole('button', { name: 'doc 1' }));
    expect(panel.textContent).not.toMatch(/\bC[1-6]\b/);
  });

  it('renders answer structure safely (no HTML injection) and citations as buttons', () => {
    render(<Answer text={'**Answer**\nIt is <b>bold</b> [doc 1]\n- one'} />);
    expect(screen.getByRole('heading', { name: 'Answer' })).toBeInTheDocument();
    expect(screen.getByText(/It is <b>bold<\/b>/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'doc 1' })).toBeInTheDocument();
  });
});

describe('helpers', () => {
  it('formats elapsed time', () => {
    expect(ago(NOW - 5, NOW)).toBe('5 s ago');
    expect(ago(NOW - 600, NOW)).toBe('10 min ago');
    expect(ago(null, NOW)).toBe('never');
  });
});

// ------------------------------------------------------------------------------------------------ honest physical specialist pages (labelled fixtures)
import { PhysicalCapabilityPage, PhysicalEvaluationHonest, PhysicalRecoveryHonest, PhysicalReferencesHonest } from '../pages/physical/honest.jsx';

function honestServer(routes) {
  vi.stubGlobal('fetch', vi.fn(async (url) => {
    const path = String(url).replace('/api/torqva', '').split('?')[0];
    return ok(routes[path] ?? []);
  }));
}

describe('honest physical specialist pages', () => {
  it('Anomaly Detection shows the shared readiness and never a score', async () => {
    honestServer({ '/diagnostics/overview': overview({ readiness: [{ key: 'detection', label: 'Anomaly detection', state: 'MODEL_VALIDATION_REQUIRED', detail: 'not validated on this motor' }] }) });
    render(<PhysicalCapabilityPage kind="diagnostics" go={() => {}} />);
    expect(await screen.findByTestId('phys-honest-state')).toHaveTextContent('model validation required');
    expect(screen.getByText('not validated on this motor')).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/anomaly (severity|score)\s*[:\d]/i);
  });

  it('Performance Evaluation shows no statistic when nothing was measured, and says what is unavailable', async () => {
    honestServer({ '/evaluation/physical': { live: false, sample_count: 0, reason: 'no telemetry has been received', basis: 'no telemetry history', speed: {}, electrical: {}, thermal: {},
      motion: { vibration_rms: { reason: 'the firmware does not measure vibration RMS' } }, link: {}, validity: {}, detector: { status: 'NOT_AVAILABLE', reason: 'no detector validated' }, benchmark: { status: 'NOT_AVAILABLE', reason: 'no labelled runs' } } });
    render(<PhysicalEvaluationHonest />);
    expect(await screen.findByText('no telemetry has been received')).toBeInTheDocument();
    expect(screen.getByText(/no detector validated/)).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/\b12(\.0+)? V\b|\b25(\.0+)? °C/);
  });

  it('Recovery Verification shows no verdict without a recorded intervention', async () => {
    honestServer({ '/recovery/physical': { state: 'NO_INTERVENTION_RECORDED', cases: [], reason: 'recovery can be assessed only after an intervention is recorded on an incident' } });
    render(<PhysicalRecoveryHonest role="operator" go={() => {}} />);
    expect(await screen.findByText(/No intervention is recorded/)).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/recovery verified|recovered/i);
  });

  it('Continuous Intelligence starts at "no reference", lists rejected candidates with their reasons and offers actions per state', async () => {
    const cand = (state, extra = {}) => ({ id: `C-${state}`, state, device_id: 'RIG-1', created_by: 'olga', eligibility: { checks: [{ id: 'E4', name: 'driven and turning', passed: false, detail: 'the drive was not commanded' }] }, ...extra });
    honestServer({ '/attestation/physical/references': { readiness: { state: 'NO_REFERENCE', detail: 'no reference has been captured from this motor' }, collecting: null, active_version: null,
      gates: { min_duration_s: 30, min_samples: 200, max_rpm_cv_pct: 5 }, candidates: [cand('REJECTED', { rejected_because: ['E4 driven and turning'] }), cand('CANDIDATE_PREPARED')] } });
    render(<PhysicalReferencesHonest role="operator" />);
    expect(await screen.findByTestId('ref-steps')).toBeInTheDocument();
    expect(screen.getByText('no reference has been captured from this motor')).toBeInTheDocument();
    expect(screen.getByText(/Rejected because: E4 driven and turning/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Evaluate on held-out data' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Activate' })).toBeNull();                      // nothing validated, nothing to activate
  });
});
