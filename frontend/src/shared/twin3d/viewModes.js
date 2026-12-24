// View modes and studies of the Digital Twin (pure, no DOM, no three.js). One function decides what a study says and what the engine is given, so the
// legend and the model cannot disagree. A study only restates a reading the page already shows; it never derives, fills in or estimates one.

/** Colour scale of the thermal study (degrees Celsius). The marker is held inside it; the printed number is never changed. */
export const THERMAL_RANGE = [20, 80];
/** Its colours, dark blue through teal, yellow and orange to red: the engine paints the casing with them and the legend draws the same ones. */
export const THERMAL_STOPS = [[0, '#2b4a9b'], [0.25, '#2f8fa8'], [0.5, '#7fb96a'], [0.72, '#e6b23c'], [0.88, '#e0702c'], [1, '#c2281f']];
const PROV = { SIMULATED: 'simulated', MEASURED: 'measured', DERIVED: 'derived', COMMAND: 'commanded', DEVICE: 'reported by the device' };
const usable = (r) => !!r && (r.status === 'ok' || r.status === 'stale') && typeof r.value === 'number' && Number.isFinite(r.value);
const origin = (r, replay) => (replay ? 'recorded' : r.status === 'stale' ? 'last received' : PROV[r.prov] || 'reported');

/**
 * kind: 'thermal' | 'vibration' | 'flow' | null. housing / vib / current: the page's own Reading of the housing temperature, the vibration RMS and the supply current (or undefined).
 * engine: the arguments of TwinEngine.setStudy, sent whatever the kind so that switching a study on needs no new data.
 */
export function studyView(kind, { housing, vib, current, spinning = false, reduced = false, replay = false, wires = true } = {}) {
  const t = usable(housing), v = usable(vib), i = usable(current);
  const engine = { housingC: t ? housing.value : null, housingState: housing?.status || 'unavailable', vibG: v ? vib.value : null, vibState: vib?.status || 'unavailable', amps: i ? current.value : null, ampsState: current?.status || 'unavailable' };
  if (kind === 'thermal') {
    const [lo, hi] = THERMAL_RANGE;
    return { engine, title: 'Thermal study', stale: t && housing.status === 'stale',
      value: t ? `Housing sensor: ${housing.value.toFixed(1)} °C (${origin(housing, replay)})` : 'No housing temperature: nothing is coloured',
      marker: t ? Math.min(1, Math.max(0, (housing.value - lo) / (hi - lo))) : null,
      statement: 'One sensor on the casing. The colour shows that single value on the casing; it is not a temperature field and internal parts are not measured.' };
  }
  if (kind === 'vibration') {
    const why = !v ? 'No vibration reading: the model does not shake.'
      : vib.status === 'stale' ? 'The value is not current: the model does not shake.'
        : !spinning ? 'The shaft is not reported as turning: the model does not shake.'
          : reduced ? 'No shake: your system asks for reduced motion.' : null;
    return { engine, title: 'Vibration study', stale: v && vib.status === 'stale', animate: !why, note: why,
      value: v ? `Vibration RMS ${vib.value.toFixed(vib.digits ?? 3)} g (${origin(vib, replay)})` : 'No vibration RMS value',
      statement: 'Shake is exaggerated and illustrative: its size follows the RMS value, not a measured displacement.' };
  }
  if (kind === 'flow') {
    const why = !i ? 'No current reading: no flow is drawn.' : !wires ? 'Shown on the assembled rig with its wiring visible.'
      : current.status === 'stale' ? 'The value is not current: the beads stand still.' : Math.abs(current.value) < 0.02 ? 'Next to no current: the beads stand still.'
        : reduced ? 'The beads stand still: your system asks for reduced motion.' : null;
    return { engine, title: 'Electrical flow', stale: i && current.status === 'stale', animate: !why, note: why, legend: i && wires,
      value: i ? `Supply current ${current.value.toFixed(current.digits ?? 3)} A (${origin(current, replay)})` : 'No supply current reading',
      statement: 'The INA219 measures the current between the supply and the driver. Faster beads mean more current; their speed is not to scale.' };
  }
  return { engine };
}

/** What presentation mode changes on top of the chosen options; it is never written back into them, so leaving it restores everything. */
export const PRESENT_OPTIONS = { markers: false, labels: false, overlays: false, layer: false, edges: false, grid: false, study: null, isolate: false, quality: 'cinematic' };
