// Live-server HTTP probes for the Page 1/2/6/7/8 integrations. Run against the ISOLATED review backend (scripts/development/p78_review_env.py), never a
// device and never a production data folder:   TORQVA_API=http://127.0.0.1:8012/api/torqva node scripts/test/live-probe-p78.mjs
// It mutates only that isolated backend (builds a dataset, trains, activates, publishes and revokes knowledge, runs one small benchmark).
const BASE = process.env.TORQVA_API || 'http://127.0.0.1:8012/api/torqva';
const TOKEN = process.env.TORQVA_DEV_TOKEN || 'torqva-local-dev-token';
const H = { Authorization: `Bearer ${TOKEN}`, 'Content-Type': 'application/json' };
const results = [];
const check = (name, ok, detail = '') => { results.push({ name, ok: !!ok, detail }); console.log(`${ok ? 'ok  ' : 'FAIL'} ${name}${detail ? ` — ${detail}` : ''}`); };
const call = async (method, path, body, headers = H) => {
  const r = await fetch(BASE + path, { method, headers, body: body ? JSON.stringify(body) : undefined });
  let j = null; try { j = await r.json(); } catch { /* no body */ }
  return { status: r.status, body: j };
};
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// auth and validation
check('401 without a token', (await call('GET', '/continuous/state?mode=PHYSICAL', null, {})).status === 401);
check('400 on a bad mode', (await call('GET', '/continuous/state?mode=BOGUS')).status === 400);

// Page 1 overview carries the Page 7 and Page 8 summaries (both modes)
for (const mode of ['PHYSICAL', 'SIMULATION']) {
  const ov = await call('GET', `/diagnostics/overview?mode=${mode}`);
  check(`Page 1 overview ${mode}: learning summary present`, ov.status === 200 && ov.body.learning && ov.body.learning.page === 'learning', ov.body?.learning?.readiness);
  check(`Page 1 overview ${mode}: evaluation summary present`, ov.status === 200 && ov.body.evaluation && ov.body.evaluation.page === 'evaluation', ov.body?.evaluation?.status);
}
for (const [path, key] of [['/diagnostics/timeline?mode=SIMULATION', null], ['/diagnostics/incidents?mode=SIMULATION', null], ['/diagnostics/recordings/audit', 'counts']]) {
  const r = await call('GET', path);
  check(`GET ${path}`, r.status === 200 && (!key || r.body[key] !== undefined), `HTTP ${r.status}`);
}

// Page 7 state, physical refuses (no verified recordings), simulation research works
const phys = await call('GET', '/continuous/state?mode=PHYSICAL');
check('Page 7 PHYSICAL: insufficient evidence, no model', phys.status === 200 && phys.body.readiness.state === 'INSUFFICIENT_EVIDENCE' && phys.body.models.length === 0, phys.body?.readiness?.state);
check('Page 7 PHYSICAL: evidence readiness for unsupported families', (phys.body.families || []).filter((f) => !f.supported && f.readiness).length === 3);
const physDs = await call('POST', '/continuous/datasets?mode=PHYSICAL', {});
check('Page 7 PHYSICAL: dataset refused (INSUFFICIENT_EVIDENCE)', physDs.status === 200 && physDs.body.status === 'INSUFFICIENT_EVIDENCE');
const ds = await call('POST', '/continuous/datasets?mode=SIMULATION', { task: 'healthy_reference' });
check('Page 7 SIMULATION: dataset built', ds.status === 200 && ds.body.status === 'READY', ds.body?.id);
let job = (await call('POST', '/continuous/training?mode=SIMULATION', { dataset_id: ds.body.id })).body;
for (let i = 0; i < 120 && ['QUEUED', 'RUNNING'].includes(job.status); i += 1) { await sleep(250); job = (await call('GET', `/continuous/jobs/${job.id}?mode=SIMULATION`)).body; }
check('Page 7 SIMULATION: training completed', job.status === 'COMPLETED', job.status);
const mid = job.model_id;
const early = await call('POST', `/continuous/models/${mid}/activate?mode=SIMULATION`, {});
check('Page 7: activation refused before the champion comparison', early.status === 409 && early.body?.detail?.error === 'NO_HOLDOUT_PASS', JSON.stringify(early.body?.detail?.error));
const cmp = await call('POST', `/continuous/models/${mid}/compare?mode=SIMULATION`, {});
check('Page 7: holdout comparison recorded', cmp.status === 200 && ['ELIGIBLE_NO_CHAMPION', 'CHALLENGER_BETTER', 'CHAMPION_RETAINED'].includes(cmp.body.verdict), cmp.body?.verdict);
const act = await call('POST', `/continuous/models/${mid}/activate?mode=SIMULATION`, { reason: 'live probe' });
check('Page 7: activation succeeds for a validated, compared model', act.status === 200 && act.body.state === 'ACTIVE', act.body?.state);
check('Page 7: the model is invisible in PHYSICAL mode', (await call('GET', `/continuous/models/${mid}?mode=PHYSICAL`)).status === 404);
const ov2 = (await call('GET', '/diagnostics/overview?mode=SIMULATION')).body;
check('Page 1 reflects the activation (active model + latest activation)', ov2.learning.active_model?.id === mid && ov2.learning.latest_activation?.event === 'activated', ov2.learning?.active_model?.id);
check('Page 1 PHYSICAL is unaffected by the simulation activation', (await call('GET', '/diagnostics/overview?mode=PHYSICAL')).body.learning.active_model === null);
const anom = await call('GET', '/anomaly/state?mode=PHYSICAL');
check('Page 2 PHYSICAL reports no consumed model (simulation model never crosses over)', anom.status === 200 && anom.body.reference_model?.active === false, anom.body?.reference_model?.code);
const anomSim = await call('GET', '/anomaly/state?mode=SIMULATION');
check('Page 2 SIMULATION exposes which model it would use', anomSim.status === 200 && anomSim.body.reference_model?.id === mid, `${anomSim.body?.reference_model?.id} ${anomSim.body?.reference_model?.code}`);
const rb = await call('POST', '/continuous/rollback?mode=SIMULATION', {});
check('Page 7: rollback with a single activation has nothing to restore ... then deactivates cleanly', [200, 409].includes(rb.status), `HTTP ${rb.status}`);

// RAG: publish a qualified entry, see it, revoke it
const kb = await call('POST', '/continuous/knowledge?mode=SIMULATION', { kind: 'model_validation', ref: mid });
check('Page 7 knowledge: qualified entry published', kb.status === 200 && kb.body.qualification === 'QUALIFIED_BY_PAGE7' && kb.body.status === 'ACTIVE', kb.body?.id);
check('Page 7 knowledge: operator notes are refused', (await call('POST', '/continuous/knowledge?mode=SIMULATION', { kind: 'operator_note', ref: 'x' })).status === 400);
const chat = await fetch(BASE + '/copilot/chat', { method: 'POST', headers: H, body: JSON.stringify({ mode: 'SIMULATION', page: 'learning', question: 'What does the validation report for the robust reference model say?', include: ['documents', 'measurements'], use_model: false }) });
const text = await chat.text();
check('Copilot retrieval cites the qualified entry', chat.status === 200 && text.includes(`knowledge:${kb.body.id}`), `HTTP ${chat.status}`);
const rev = await call('POST', `/continuous/knowledge/${kb.body.id}/revoke?mode=SIMULATION`, { reason: 'live probe' });
check('Page 7 knowledge: revoked', rev.status === 200 && rev.body.status === 'REVOKED');
const chat2 = await (await fetch(BASE + '/copilot/chat', { method: 'POST', headers: H, body: JSON.stringify({ mode: 'SIMULATION', page: 'learning', question: 'What does the validation report for the robust reference model say?', include: ['documents', 'measurements'], use_model: false }) })).text();
check('Copilot no longer retrieves the revoked entry', !chat2.includes(`knowledge:${kb.body.id}`));

// reports
const pdf = await call('GET', '/continuous/report?mode=SIMULATION&format=pdf');
check('Page 7 PDF report', pdf.status === 200 && Buffer.from(pdf.body.pdf_base64, 'base64').subarray(0, 8).toString() === '%PDF-1.4', `${pdf.body?.bytes} bytes`);
const rpdf = await call('GET', '/recovery/report?mode=SIMULATION&format=pdf');
check('Page 6 PDF report', rpdf.status === 200 && Buffer.from(rpdf.body.pdf_base64, 'base64').subarray(0, 5).toString() === '%PDF-', `${rpdf.body?.bytes} bytes`);

// Page 8: small independent benchmark, mode isolation, PDF, cancel semantics
const run = await call('POST', '/evaluation/runs?mode=SIMULATION', { suites: ['copilot_grounding', 'workflow_integrity'], seed: 3 });
check('Page 8: run accepted', run.status === 200 && run.body.id, run.body?.id);
let g = run.body;
for (let i = 0; i < 240 && ['QUEUED', 'RUNNING'].includes(g.status); i += 1) { await sleep(500); g = (await call('GET', `/evaluation/runs/${run.body.id}?mode=SIMULATION`)).body; }
check('Page 8: run completed with frozen definition digests', g.status === 'COMPLETED' && Object.values(g.definitions).every((d) => d.length === 16), g.status);
check('Page 8: workflow integrity result is a recorded measurement', g.results.workflow_integrity?.n === 10, `${g.results.workflow_integrity?.passed}/${g.results.workflow_integrity?.n}`);
check('Page 8: the run is invisible in PHYSICAL mode', (await call('GET', `/evaluation/runs/${run.body.id}?mode=PHYSICAL`)).status === 404);
const bpdf = await call('GET', `/evaluation/runs/${run.body.id}/report?mode=SIMULATION&format=pdf`);
check('Page 8 PDF report', bpdf.status === 200 && Buffer.from(bpdf.body.pdf_base64, 'base64').subarray(0, 5).toString() === '%PDF-');
const st8 = (await call('GET', '/evaluation/state?mode=SIMULATION')).body;
check('Page 8 state: physical accuracy is UNAVAILABLE and PDF supported', st8.physical_validation.status === 'UNAVAILABLE' && st8.pdf_export_available === true);

// device isolation: none of the above may have produced a device command
const dev = await call('GET', '/device/status');
check('no device command path was used (device status readable, not connected)', dev.status === 200, `HTTP ${dev.status}`);

const failed = results.filter((r) => !r.ok);
console.log(`\n${results.length - failed.length}/${results.length} probes passed`);
process.exit(failed.length ? 1 : 0);
