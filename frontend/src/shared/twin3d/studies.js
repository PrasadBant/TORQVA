// Colour scale of the thermal study: dark blue (20 degC) through teal, yellow and orange to red (80 degC). Even steps in lightness, so it also reads in grey.
import { Color, SRGBColorSpace } from 'three';
import { THERMAL_RANGE, THERMAL_STOPS } from './viewModes.js';

/** Colour of a temperature; values outside the scale take the colour of its end (the legend marks them as outside). */
export function studyColor(c, out = new Color()) {
  const t = Math.min(1, Math.max(0, (c - THERMAL_RANGE[0]) / (THERMAL_RANGE[1] - THERMAL_RANGE[0])));
  const i = Math.max(1, THERMAL_STOPS.findIndex(([k]) => k >= t)), [k0, c0] = THERMAL_STOPS[i - 1], [k1, c1] = THERMAL_STOPS[i];
  return out.setStyle(c0, SRGBColorSpace).lerp(new Color(c1), (t - k0) / (k1 - k0 || 1));
}
