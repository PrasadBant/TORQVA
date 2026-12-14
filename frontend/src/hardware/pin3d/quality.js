// Graphics quality presets of the 3D wiring studio (pure, no Three.js). Four presets: Auto, Performance, Balanced, Ultra. A preset changes only how the scene is drawn
// (resolution cap, shadow map size and softness); it never changes what is drawn: every wire, label and part is present in every preset.
//
// Auto starts at Balanced and moves between Performance and Balanced from frame intervals measured while the scene is drawn continuously (orbit, zoom, a camera move).
// It is deliberately slow to change and has hysteresis: it steps down only after a sustained slow run, steps up only after a sustained fast run AND a cool-down since the
// last change, so it cannot flip back and forth. Auto never selects Ultra (Ultra is an explicit choice for capable graphics hardware).
// Within a preset the shared adaptive-resolution governor (shared/twin3d/quality.js, used unchanged) still lowers the resolution during a slow interaction and restores it
// when the scene is idle, so a still frame is always drawn at the preset's full quality.

export const QUALITY_KEYS = ['auto', 'performance', 'balanced', 'ultra'];
export const QUALITY_STORAGE_KEY = 'torqva.pin3d.quality';

/** What each concrete preset sets. `ratioCap`: the highest device-pixel ratio drawn; `shadowMap`: shadow map size (px); `shadowRadius`: PCF blur. */
export const QUALITY_PRESETS = {
  performance: { key: 'performance', label: 'Performance', hint: 'Fastest: lower resolution and simple shadows, for integrated graphics', ratioCap: 1, shadowMap: 1024, shadowRadius: 2 },
  balanced: { key: 'balanced', label: 'Balanced', hint: 'Full resolution up to 1.5× and soft shadows', ratioCap: 1.5, shadowMap: 2048, shadowRadius: 3 },
  ultra: { key: 'ultra', label: 'Ultra', hint: 'Highest resolution and the sharpest shadows, for capable graphics hardware', ratioCap: 2, shadowMap: 4096, shadowRadius: 4 },
};
export const QUALITY_OPTIONS = [
  { key: 'auto', label: 'Auto', hint: 'Adapts between Performance and Balanced from measured frame times' },
  ...['performance', 'balanced', 'ultra'].map((k) => ({ key: k, label: QUALITY_PRESETS[k].label, hint: QUALITY_PRESETS[k].hint })),
];

/** Auto's thresholds (ms between continuously drawn frames, exponentially averaged). */
export const AUTO = { slowMs: 26, fastMs: 11, downFrames: 90, upFrames: 300, coolMs: 20000 };

export function readQuality(storage) {
  try { const v = storage?.getItem?.(QUALITY_STORAGE_KEY); return QUALITY_KEYS.includes(v) ? v : 'auto'; } catch { return 'auto'; }
}
export function writeQuality(storage, key) {
  try { if (QUALITY_KEYS.includes(key)) storage?.setItem?.(QUALITY_STORAGE_KEY, key); } catch { /* private mode: the choice lasts for this page only */ }
}

/**
 * The Auto controller. `frame(dtMs, nowMs)` is called for each continuously drawn frame; it returns the concrete preset to use ('performance' | 'balanced').
 * `idle()` is called when continuous drawing stops (the run's samples are discarded, so a pause is never mistaken for speed).
 */
export class AutoQuality {
  constructor(opts = {}) {
    this.o = { ...AUTO, ...opts };
    this.level = 'balanced'; this.ema = null; this.slow = 0; this.fast = 0; this.changedAt = -Infinity; this.changes = 0;
  }

  frame(dtMs, nowMs) {
    if (!(dtMs > 0) || dtMs > 250) return this.level;
    this.ema = this.ema == null ? dtMs : this.ema * 0.92 + dtMs * 0.08;
    this.slow = this.ema > this.o.slowMs ? this.slow + 1 : 0;
    this.fast = this.ema < this.o.fastMs ? this.fast + 1 : 0;
    const cool = nowMs - this.changedAt >= this.o.coolMs;
    if (this.level === 'balanced' && this.slow >= this.o.downFrames) this.set('performance', nowMs);
    else if (this.level === 'performance' && this.fast >= this.o.upFrames && cool) this.set('balanced', nowMs);
    return this.level;
  }

  set(level, nowMs) { this.level = level; this.changedAt = nowMs; this.changes += 1; this.ema = null; this.slow = 0; this.fast = 0; }

  idle() { this.ema = null; this.slow = 0; this.fast = 0; }
}

/** The concrete preset of a choice ('auto' resolves to what its controller says now). */
export function resolvePreset(choice, auto) {
  if (choice === 'auto') return QUALITY_PRESETS[auto?.level || 'balanced'];
  return QUALITY_PRESETS[choice] || QUALITY_PRESETS.balanced;
}
