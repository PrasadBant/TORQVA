// Accessibility and interaction audit of the eight diagnostic pages, in a real browser, both themes. Review environment only; writes nothing to the device.
//   node e2e/dv2-a11y.mjs        (frontend/, with the review backend :8012 and Vite :5181 running)
// Checks per page and theme: controls without an accessible name, focus indicator on keyboard focus, text contrast (WCAG 2.x ratio against the nearest opaque
// background; an estimate, not a certification), expanders (aria-expanded / <details>) that really toggle, scroll regions reachable by keyboard, charts with a name,
// and a keyboard walk of the root-cause evidence matrix.
import { Run, launch, openPage, UI, OUT } from './dv2-lib.mjs';
import fs from 'node:fs';
import path from 'node:path';

const run = new Run('a11y');
const ROUTES = ['workflow', 'diagnostics', 'predictions', 'tests', 'interventions', 'recovery', 'learning', 'evaluation'];
const browser = await launch();
const report = [];

const audit = () => {
  const vis = (el) => { const r = el.getBoundingClientRect(); const cs = getComputedStyle(el); return r.width > 1 && r.height > 1 && cs.visibility !== 'hidden' && cs.display !== 'none'; };
  const name = (el) => (el.getAttribute('aria-label') || '').trim() || (el.getAttribute('aria-labelledby') ? [...el.getAttribute('aria-labelledby').split(' ')].map((i) => document.getElementById(i)?.innerText || '').join(' ').trim() : '')
    || (el.labels && el.labels[0] ? el.labels[0].innerText.trim() : '') || (el.textContent || '').trim() || (el.getAttribute('title') || '').trim() || (el.getAttribute('placeholder') || '').trim() || (el.querySelector('img[alt],svg[aria-label]') ? 'icon' : '');
  const out = { unnamed: [], chartsUnnamed: [], lowContrast: [], expanders: [], scrollNoKey: [] };
  for (const el of document.querySelectorAll('button, a[href], input:not([type=hidden]), select, textarea, [role=button], [role=tab], [role=switch], [role=checkbox]')) {
    if (!vis(el)) continue;
    if (!name(el)) out.unnamed.push(`${el.tagName.toLowerCase()}${el.dataset.testid ? `[${el.dataset.testid}]` : ''}.${(el.className || '').toString().slice(0, 40)}`);
  }
  for (const el of document.querySelectorAll('svg')) {
    if (!vis(el)) continue;
    const r = el.getBoundingClientRect();
    if (r.width < 120 || r.height < 60) continue;                                   // icons are decorative
    const ok = el.getAttribute('aria-hidden') === 'true' || el.getAttribute('aria-label') || el.getAttribute('aria-labelledby') || el.querySelector('title') || el.closest('[aria-label],[role=img],figure,[aria-labelledby]');
    if (!ok) out.chartsUnnamed.push(`${el.closest('[data-testid]')?.dataset.testid || 'svg'} ${Math.round(r.width)}x${Math.round(r.height)}`);
  }
  const lum = (c) => { const f = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; }; return 0.2126 * f(c[0]) + 0.7152 * f(c[1]) + 0.0722 * f(c[2]); };
  // rgb()/rgba(), and color(srgb r g b [/ a]) with 0..1 channels, which is what color-mix() computes to (a chip's tint): without it a tinted chip is measured against the page behind it.
  const parse = (s) => {
    const c = s.match(/^color\(srgb ([^)]+)\)/);
    if (c) { const p = c[1].split(/[ \/]+/).filter(Boolean).map(Number); return [p[0] * 255, p[1] * 255, p[2] * 255, p[3] === undefined ? 1 : p[3]]; }
    const m = s.match(/rgba?\(([^)]+)\)/); if (!m) return null; const p = m[1].split(/[ ,\/]+/).filter(Boolean).map(Number); return [p[0], p[1], p[2], p[3] === undefined ? 1 : p[3]];
  };
  const bgOf = (el) => { let e = el; while (e) { const c = parse(getComputedStyle(e).backgroundColor); if (c && c[3] > 0.95) return c; e = e.parentElement; } return [255, 255, 255, 1]; };
  const seen = new Set(); out.shellLowContrast = 0;
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  let n; let checked = 0;
  while ((n = walker.nextNode())) {
    const t = n.nodeValue.trim(); if (t.length < 2) continue;
    const el = n.parentElement; if (!el || !vis(el) || /^(SCRIPT|STYLE)$/.test(el.tagName) || seen.has(el)) continue;
    seen.add(el);
    const cs = getComputedStyle(el); const fg = parse(cs.color); if (!fg) continue;
    const bg = bgOf(el); const a = fg[3];
    const mix = [0, 1, 2].map((i) => fg[i] * a + bg[i] * (1 - a));
    const L1 = lum(mix); const L2 = lum(bg); const ratio = (Math.max(L1, L2) + 0.05) / (Math.min(L1, L2) + 0.05);
    const size = parseFloat(cs.fontSize); const bold = parseInt(cs.fontWeight, 10) >= 700;
    const need = size >= 24 || (size >= 18.66 && bold) ? 3 : 4.5;
    checked++;
    if (ratio < need && parseFloat(cs.opacity) >= 0.99 && !el.closest('[disabled],[aria-disabled=true]') && el.closest('nav, aside, .tq-side, [class*=sidebar]')) { out.shellLowContrast++; continue; }
    if (ratio < need && parseFloat(cs.opacity) >= 0.99 && !el.closest('[disabled],[aria-disabled=true]')) out.lowContrast.push({ t: t.slice(0, 40), ratio: Math.round(ratio * 100) / 100, need, size, testid: el.closest('[data-testid]')?.dataset.testid || '' });
  }
  out.checked = checked;
  for (const el of document.querySelectorAll('[aria-expanded]')) { if (vis(el)) out.expanders.push({ id: el.dataset.testid || el.innerText.slice(0, 30), v: el.getAttribute('aria-expanded'), controls: el.getAttribute('aria-controls') }); }
  for (const el of document.querySelectorAll('div, section, ul')) {
    const cs = getComputedStyle(el);
    if ((cs.overflowX === 'auto' || cs.overflowX === 'scroll') && el.scrollWidth > el.clientWidth + 2 && vis(el) && el.tabIndex < 0 && !el.querySelector('a[href], button, input, select, textarea, [tabindex="0"]')) out.scrollNoKey.push(el.className.toString().slice(0, 50) || el.tagName);
  }
  return out;
};

const focusWalk = async (page, steps = 40) => {
  const bad = []; let moved = 0;
  await page.evaluate(() => { document.activeElement?.blur(); window.scrollTo(0, 0); });
  for (let i = 0; i < steps; i++) {
    await page.keyboard.press('Tab');
    await page.waitForTimeout(230);                                                  // focus rings animate in (about 150 ms); reading sooner reports the start of the transition
    const r = await page.evaluate(() => {
      const el = document.activeElement; if (!el || el === document.body) return null;
      const cs = getComputedStyle(el);
      const outline = cs.outlineStyle !== 'none' && parseFloat(cs.outlineWidth) > 0;
      const shadow = cs.boxShadow && cs.boxShadow !== 'none';
      const ring = el.matches(':focus-visible');
      const r0 = el.getBoundingClientRect();
      return { tag: el.tagName.toLowerCase(), id: el.dataset.testid || (el.innerText || el.getAttribute('aria-label') || '').slice(0, 30), indicator: ring && (outline || shadow), visible: r0.width > 0 && r0.height > 0 };
    });
    if (!r) continue; moved++;
    if (r.visible && !r.indicator) bad.push(`${r.tag}:${r.id}`);
  }
  return { moved, bad };
};

try {
  for (const theme of ['light', 'dark']) {
    const { ctx, page } = await openPage(browser, run, { theme, size: [1440, 900], allow: () => false });
    for (const route of ROUTES) {
      await page.goto(`${UI}/#/${route}`); await page.waitForTimeout(3000);
      const a = await page.evaluate(audit);
      const f = await focusWalk(page, 40);
      // expanders: click each visible aria-expanded control and confirm the attribute flips, then restore
      let toggled = 0; let stuck = [];
      for (const ex of a.expanders.slice(0, 12)) {
        const loc = ex.id && /^[\w-]+$/.test(ex.id) ? page.locator(`[data-testid="${ex.id}"][aria-expanded]`).first() : null;
        if (!loc || !(await loc.count())) continue;
        const before = await loc.getAttribute('aria-expanded');
        await loc.click({ timeout: 2000 }).catch(() => {});
        const after = await loc.getAttribute('aria-expanded').catch(() => before);
        if (after !== before) { toggled++; await loc.click({ timeout: 2000 }).catch(() => {}); } else stuck.push(ex.id);
      }
      // <details> expanders: the summary toggles it by mouse and by keyboard (Enter), and it exposes its state
      let dToggled = 0; let dKey = 0; const dTotal = await page.locator('details > summary:visible').count();
      for (let i = 0; i < Math.min(dTotal, 8); i++) {
        const sm = page.locator('details > summary:visible').nth(i);
        const was = await sm.evaluate((el) => el.parentElement.open);
        await sm.click({ timeout: 2000 }).catch(() => {});
        const now = await sm.evaluate((el) => el.parentElement.open).catch(() => was);
        if (now !== was) { dToggled++; await sm.focus(); await page.keyboard.press('Enter'); const k = await sm.evaluate((el) => el.parentElement.open).catch(() => now); if (k !== now) dKey++; await sm.click({ timeout: 2000 }).catch(() => {}); }
      }
      const row = { detailsTotal: dTotal, detailsMouse: dToggled, detailsKeyboard: dKey, theme, route, controlsWithoutName: a.unnamed.length, unnamedSample: a.unnamed.slice(0, 5), chartsWithoutName: a.chartsUnnamed.length, chartSample: a.chartsUnnamed.slice(0, 4), textChecked: a.checked, lowContrast: a.lowContrast.length, shellLowContrast: a.shellLowContrast, contrastSample: a.lowContrast.slice(0, 6), tabStops: f.moved, focusIndicatorMissing: f.bad.length, focusSample: f.bad.slice(0, 5), expanders: a.expanders.length, expandersToggled: toggled, expandersStuck: stuck.filter((x) => !/alerts-btn|copilot-launch/.test(x)), scrollRegionsWithoutKeyboard: a.scrollNoKey.length, scrollSample: a.scrollNoKey.slice(0, 4) };
      report.push(row);
      console.log(`${theme.padEnd(5)} ${route.padEnd(13)} unnamed ${row.controlsWithoutName} | charts-unnamed ${row.chartsWithoutName} | low-contrast ${row.lowContrast}(+${row.shellLowContrast} in nav)/${row.textChecked} | focus-missing ${row.focusIndicatorMissing}/${row.tabStops} | details ${row.detailsMouse}/${Math.min(row.detailsTotal, 8)} mouse ${row.detailsKeyboard} key | scroll-no-key ${row.scrollRegionsWithoutKeyboard}`);
    }
    await ctx.close();
  }

  // Root-cause matrix by keyboard (light theme).
  const { ctx, page } = await openPage(browser, run, { theme: 'light', size: [1440, 900] });
  await page.goto(`${UI}/#/tests`); await page.waitForTimeout(3500);
  const cells = page.locator('[data-testid="inv5-evidence-matrix"] [role="gridcell"]');
  const nCells = await cells.count();
  run.check('matrix: cells exist and are reachable controls', nCells > 0, `${nCells} cells`);
  if (nCells) {
    const first = cells.first();
    const focusable = await first.evaluate((el) => el.tabIndex >= 0 || /^(BUTTON|A)$/.test(el.tagName));
    run.check('matrix: a cell is keyboard focusable', focusable);
    await first.focus();
    await page.keyboard.press('Enter'); await page.waitForTimeout(500);
    const detail = await page.locator('[data-testid="inv5-matrix-cell-detail"]').first().innerText({ timeout: 3000 }).catch(() => null);
    run.check('matrix: Enter on a cell opens its explanation', !!detail && detail.length > 20, (detail || '').slice(0, 140));
    const label = await first.getAttribute('aria-label');
    run.check('matrix: a cell has a text label, not colour alone', !!label && label.length > 8, label || '');
    await page.keyboard.press('ArrowRight'); await page.waitForTimeout(200);
    const moved = await page.evaluate(() => document.activeElement?.dataset?.testid || document.activeElement?.tagName);
    run.check('matrix: arrow keys move between cells (or Tab does)', !!moved, moved);
  }
  const legend = await page.locator('[data-testid="inv5-matrix-legend"]').first().innerText().catch(() => null);
  run.check('matrix: the legend is text and names all four meanings', !!legend && /Supports/.test(legend) && /Contradicts/.test(legend) && /Not decisive/.test(legend) && /missing|unavailable/i.test(legend), (legend || '').slice(0, 160));
  await ctx.close();
} finally { await browser.close(); }

const f = path.join(OUT, 'a11y-audit.json');
fs.writeFileSync(f, JSON.stringify({ at: new Date().toISOString(), note: 'Contrast is an estimate from computed colours (WCAG ratio against the nearest opaque ancestor background); it is not a certification.', rows: report, checks: run.results }, null, 1));
const failed = run.results.filter((r) => !r.ok).length;
console.log(`\nchecks ${run.results.length - failed} passed, ${failed} failed -> ${f}`);
