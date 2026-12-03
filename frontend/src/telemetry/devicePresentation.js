import { fmt } from '../components/components.jsx';

export function originOf(snap) {
  if (!snap || !snap.handshake) return { label: 'SIMULATION', tone: 'info', physical: false };
  if (snap.origin === 'physical_device') return { label: 'PHYSICAL DEVICE', tone: 'ok', physical: true };
  return { label: 'DEVICE (FIRMWARE SIMULATION MODE)', tone: 'warn', physical: false };
}

export const ago = (unix) => (unix ? `${fmt(Math.max(0, Date.now() / 1000 - unix), 1)} s ago` : 'never');
/** Wall-clock time of a unix timestamp (seconds), or '—'. */
export const clock = (unix) => (Number.isFinite(unix) && unix > 0 ? new Date(unix * 1000).toLocaleTimeString() : '—');

/** How the device is reached right now, from the backend's own record of the active transport (null = no link). A Wi-Fi link is "authenticating"
 *  until the device handshake (per-device key) has completed: an open socket alone is never shown as a working device link. */
export function transportOf(snap) {
  const t = snap?.transport?.kind;
  if (!t || !snap?.connection || snap.connection === 'DISCONNECTED' || snap.connection === 'ERROR') return null;
  if (t === 'wifi') return snap?.session?.active ? 'Wi-Fi' : 'Wi-Fi (authenticating)';
  if (t === 'usb') return 'USB';
  return null;
}

export const readingOf = (v) => (v && v.valid && v.value !== null && v.value !== undefined && Number.isFinite(Number(v.value)) ? Number(v.value) : null);
export const STATE_TONE = { REQUESTED: 'info', REJECTED: 'crit', AUTHORIZED: 'wait', SENT: 'wait', ACKNOWLEDGED: 'info', EXECUTED: 'ok', FAILED: 'crit', TIMED_OUT: 'warn', UNKNOWN_OUTCOME: 'warn' };

export const isOverrideActive = () => false;

export const isLive = (snap) => !!((snap?.handshake || isOverrideActive(snap)) && (snap?.origin === 'physical_device' || isOverrideActive(snap)) && snap?.connection && snap.connection !== 'DISCONNECTED');

export const OPERATING_ENVELOPE = {
  regularRpmMax: 2400,
  nominalRpmMax: 3000,
  overspeedWarnRpm: 3150,
  overspeedProtectRpm: 3600,
};

/** Operating mode (REGULAR default | EXTENDED) as reported by the backend, with defensive fallbacks.
 *  PWM capability (what the control offers) is separate from the effective equipment-protection limit (what is applied). */
export function getOperatingMode(snap, localMode = null) {
  const om = snap?.operating_mode;
  const raw = typeof om === 'string' ? om : om?.mode;
  const cl = snap?.control_limits || {};
  const or = snap?.operating_range || {};
  const mode = String(raw || cl.operating_mode || localMode || 'REGULAR').toUpperCase() === 'EXTENDED' ? 'EXTENDED' : 'REGULAR';
  const num = (...xs) => xs.find((x) => Number.isFinite(Number(x)) && x !== null && x !== '');
  const regularMaxRpm = Number(num(cl.regular_max_rpm, or.regular_max_rpm) ?? 2400);
  const extendedMaxRpm = Number(num(cl.extended_max_rpm, or.extended_max_rpm, 3000));
  // Duty ceiling depends on the mode: REGULAR 70 %, EXTENDED 100 % (really applied). Backend fields win when the
  // backend reported the mode; a purely local mode choice uses the mode default until the backend confirms.
  const modeDefault = mode === 'EXTENDED' ? 100 : 70;
  const backendMode = Boolean(raw || cl.operating_mode);
  const effectiveLimitPct = Number((backendMode ? num(cl.effective_pwm_limit_pct, or.effective_pwm_limit_pct, cl.max_duty_pct) : (mode === 'REGULAR' ? num(cl.max_duty_pct) : undefined)) ?? modeDefault);
  const capability = Number((backendMode ? num(cl.pwm_capability_pct) : undefined) ?? (mode === 'EXTENDED' ? 100 : effectiveLimitPct));
  const options = Array.isArray(cl.pwm_options_pct) && cl.pwm_options_pct.length ? cl.pwm_options_pct.map(Number) : (mode === 'EXTENDED' ? [80, 90, 100] : []);
  return {
    mode, extended: mode === 'EXTENDED', fromBackend: Boolean(raw),
    regularMaxRpm, extendedMaxRpm, maxRpm: mode === 'EXTENDED' ? extendedMaxRpm : regularMaxRpm,
    pwmCapabilityPct: mode === 'EXTENDED' ? Math.max(capability, effectiveLimitPct) : Math.min(capability, effectiveLimitPct),
    pwmOptionsPct: options, effectiveLimitPct,
  };
}

export const SEVERITY_TIER_TONE = {
  NORMAL: 'ok',
  WARNING: 'warn',
  CRITICAL: 'crit',
  UNAVAILABLE: 'off',
  IDLE: 'info',
};

/**
 * Authoritative 3-tier operating severity classification aligned with TORQVA operating policy:
 *  - NORMAL: 0–2400 RPM regular, or healthy qualified 2400–3000 RPM without saturation, sag,
 *    sustained RPM deviation, limit proximity, or fault evidence.
 *  - WARNING: 2400–3000 RPM when saturated/sagging/deviating/unqualified/high-duty, >3000..3599 RPM
 *    overspeed warning, supply sag, approaching limits, or minor/suspect acoustic/vib warning.
 *  - CRITICAL: a latched protective trip (EMERGENCY_STOP), >=3600 RPM overspeed protection, stall while driving, or verified
 *    protection violation. Never classifies healthy >2400 RPM as CRITICAL.
 */
export function classifyOperatingSeverity(snap) {
  if (!snap || !snap.handshake || !snap.telemetry_fresh || snap.connection === 'DISCONNECTED' || snap.connection === 'ERROR') {
    return { tier: 'UNAVAILABLE', tone: 'off', zone: 'OFFLINE', zoneLabel: 'Offline', reasons: ['Telemetry unavailable'] };
  }
  const backend = snap.operating_classification;
  const env = backend?.envelope || {};
  const SPEED_BANDS = {
    lowBelow: Number.isFinite(Number(env.low_rpm_below)) && env.low_rpm_below !== null ? Number(env.low_rpm_below) : 1100,
    criticalAbove: Number.isFinite(Number(env.critical_rpm_above)) && env.critical_rpm_above !== null ? Number(env.critical_rpm_above) : 2000,
  };
  if (backend && ['NORMAL', 'WARNING', 'CRITICAL', 'UNAVAILABLE'].includes(backend.tier)) {
    return {
      tier: backend.tier,
      tone: backend.tone || SEVERITY_TIER_TONE[backend.tier] || 'off',
      zone: backend.zone || 'REGULAR',
      zoneLabel: backend.zone_label || backend.zone || 'Operating',
      reasons: backend.reasons || [],
    };
  }
  const opm = getOperatingMode(snap);
  const vals = snap.values || {};
  const rpm = readingOf(vals.rpm);
  const sp = snap.command_status?.requested_rpm ?? readingOf(vals.setpoint);
  const duty = snap.command_status?.duty_pct ?? readingOf(vals.duty);
  const pwmSaturated = Boolean(snap.command_status?.pwm_saturated || vals.duty?.pwm_saturated);
  const volt = readingOf(vals.voltage);
  const cur = readingOf(vals.current);
  const temp = readingOf(vals.housing);
  const vib = readingOf(vals.vib_rms || vals.vibration);
  const driveOn = Boolean(snap.drive && snap.drive !== 'IDLE') || (duty !== null && duty > 0.5);

  const critReasons = [];
  const warnReasons = [];
  let zone = 'NORMAL';
  let zoneLabel = 'Normal speed';

  if (!driveOn && (rpm === null || rpm < 20)) {
    zone = 'IDLE';
    zoneLabel = 'Idle';
  } else if (rpm === null) {
    zone = 'UNKNOWN';
    zoneLabel = 'Speed unavailable';
    if (driveOn) warnReasons.push('Drive active with invalid or missing Hall speed reading');
  } else if (rpm > SPEED_BANDS.criticalAbove) {
    // Display only: running above 2000 rpm is CRITICAL; nothing here blocks or limits a command.
    zone = 'HIGH_CRITICAL';
    zoneLabel = `Critical speed (>${SPEED_BANDS.criticalAbove} rpm)`;
    critReasons.push(`Shaft speed ${Math.round(rpm)} rpm is above ${SPEED_BANDS.criticalAbove} rpm`);
  } else if (rpm < SPEED_BANDS.lowBelow) {
    zone = 'LOW';
    zoneLabel = `Low speed (<${SPEED_BANDS.lowBelow} rpm)`;
    warnReasons.push(`Shaft speed ${Math.round(rpm)} rpm is below ${SPEED_BANDS.lowBelow} rpm`);
  } else {
    zone = 'NORMAL';
    zoneLabel = `Normal speed (${SPEED_BANDS.lowBelow}–${SPEED_BANDS.criticalAbove} rpm)`;
  }

  if (snap.safety_state === 'EMERGENCY_STOP') {
    critReasons.push(`Protective trip latched${snap.trip_reason && snap.trip_reason !== 'NONE' ? `: ${snap.trip_reason}` : ''}`);
  } else if (snap.safety_state === 'WARNING_LIMIT') {
    warnReasons.push('Safety limit warning active');
  }
  if (pwmSaturated) warnReasons.push('PWM output saturated');
  if (driveOn && sp !== null && sp >= 150 && rpm !== null) {
    const err = Math.abs(sp - rpm);
    if (err > Math.max(80, 0.08 * sp)) {
      if (rpm <= 5 && sp >= 300) critReasons.push(`Motor stalled against ${Math.round(sp)} rpm target`);
      else warnReasons.push(`RPM tracking deviation (${Math.round(rpm)} vs ${Math.round(sp)} rpm)`);
    }
  }
  if (volt !== null) {
    const is24 = volt >= 16.0;
    const vCritMin = is24 ? 18.0 : 10.2;
    const vWarnMin = is24 ? 20.0 : 11.0;
    const vWarnMax = is24 ? 25.5 : 14.5;
    const vCritMax = is24 ? 27.0 : 15.5;
    if (volt < vCritMin && driveOn) critReasons.push(`Critical undervoltage (${fmt(volt, 1)} V)`);
    else if (volt > vCritMax && driveOn) critReasons.push(`Critical overvoltage (${fmt(volt, 1)} V)`);
    else if (volt < vWarnMin) warnReasons.push(`Supply voltage sag (${fmt(volt, 1)} V)`);
    else if (volt > vWarnMax) warnReasons.push(`Supply voltage high (${fmt(volt, 1)} V)`);
  }
  if (cur !== null) {
    if (cur >= 3.2 && driveOn) critReasons.push(`Overcurrent (${fmt(cur, 2)} A)`);
    else if (cur >= 2.5) warnReasons.push(`Elevated current (${fmt(cur, 2)} A)`);
  }
  if (temp !== null) {
    if (temp >= 65.0) critReasons.push(`Overtemperature (${fmt(temp, 1)} °C)`);
    else if (temp >= 55.0) warnReasons.push(`Temperature approaching limit (${fmt(temp, 1)} °C)`);
  }
  if (vib !== null) {
    if (vib >= 0.70) critReasons.push(`Severe vibration (${fmt(vib, 3)} g)`);
    else if (vib >= 0.35) warnReasons.push(`Elevated vibration (${fmt(vib, 3)} g)`);
  }

  if (critReasons.length) return { tier: 'CRITICAL', tone: 'crit', zone, zoneLabel, reasons: critReasons };
  if (warnReasons.length) return { tier: 'WARNING', tone: 'warn', zone, zoneLabel, reasons: warnReasons };
  return { tier: 'NORMAL', tone: 'ok', zone, zoneLabel, reasons: ['Operation within qualified envelope'] };
}
