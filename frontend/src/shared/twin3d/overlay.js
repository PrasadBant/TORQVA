// Layout of the measurement callouts around the 3D viewport (pure, no DOM). Cards are stacked in a left and a right column, ordered by the screen
// height of the part they describe, so leader lines do not cross and cards never overlap.

/**
 * points: [{ id, x, y }] for the anchors currently in view. Returns [{ id, side: 'left' | 'right', x, y, ax, ay }] where (x, y) is the card's top-left
 * corner and (ax, ay) the anchor its leader line ends at. Points that do not fit in either column are left out.
 * top / bottom: room kept free for banners and settings; hug: put the columns this far outside the outermost anchors instead of at the edges (small part
 * labels then get short leader lines); split: 'median' divides the columns at the middle anchor, not the middle of the view.
 */
export function layoutCallouts(points, { w, h, cardW = 170, cardH = 48, gap = 8, margin = 10, top = 0, bottom = 0, hug, split } = {}) {
  const lo = margin + top, hi = h - margin - bottom;
  if (!points.length || w < cardW * 2 + margin * 4 || hi - lo < cardH) return [];
  const cap = Math.max(0, Math.floor((hi - lo + gap) / (cardH + gap)));
  const xs = points.map((p) => p.x).sort((a, b) => a - b);
  const mid = split === 'median' ? xs[Math.floor(xs.length / 2)] : w / 2;
  const xl = hug === undefined ? margin : Math.min(Math.max(margin, xs[0] - hug - cardW), w - 2 * (margin + cardW));
  const xr = hug === undefined ? w - margin - cardW : Math.max(Math.min(w - margin - cardW, xs[xs.length - 1] + hug), xl + cardW + margin);
  let left = points.filter((p) => p.x < mid), right = points.filter((p) => p.x >= mid);
  // balance: move the anchors nearest the centre line to the other column when one column is over capacity
  const byCentre = (a, b) => Math.abs(b.x - mid) - Math.abs(a.x - mid);
  while (left.length > cap && right.length < cap) { left.sort(byCentre); right.push(left.pop()); }
  while (right.length > cap && left.length < cap) { right.sort(byCentre); left.push(right.pop()); }
  const out = [];
  for (const [side, list] of [['left', left], ['right', right]]) {
    const col = list.slice().sort((a, b) => a.y - b.y).slice(0, cap);
    const tops = col.map((p) => Math.min(Math.max(p.y - cardH / 2, lo), hi - cardH));
    for (let i = 1; i < tops.length; i++) tops[i] = Math.max(tops[i], tops[i - 1] + cardH + gap);                 // push down
    if (tops.length) tops[tops.length - 1] = Math.min(tops[tops.length - 1], hi - cardH);
    for (let i = tops.length - 2; i >= 0; i--) tops[i] = Math.min(tops[i], tops[i + 1] - cardH - gap);            // then pull up
    col.forEach((p, i) => out.push({ id: p.id, side, x: side === 'left' ? xl : xr, y: Math.max(lo, tops[i]), ax: p.x, ay: p.y }));
  }
  return out;
}
