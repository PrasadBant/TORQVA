// Puts the isolated review backend into an abnormal state with a recorded action, so the screenshots show populated pages.
import { simStart, simStep, call } from './dv2-lib.mjs';
await simStart({ fault: 'imbalance', severity: 0.8, inject_after_s: 5, require_human_approval: true }); await simStep(30);
for (let i = 0; i < 4; i++) { await call('GET', '/diagnostics/overview?mode=SIMULATION'); await new Promise((r) => setTimeout(r, 1200)); }
await call('POST', '/approvals/approve');
for (let i = 0; i < 30; i++) { await simStep(5); await call('GET', '/diagnostics/overview?mode=SIMULATION'); await call('GET', '/recommendations/state?mode=SIMULATION'); await call('GET', '/recovery/state?mode=SIMULATION'); }
console.log('prepared', (await call('GET', '/recovery/state?mode=SIMULATION')).body.overall.verdict);
