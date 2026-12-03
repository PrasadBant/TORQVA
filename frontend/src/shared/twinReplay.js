// Digital Twin historical replay: turns the rows of ONE recorded session (GET /recording/sessions/{sid}/rows, read-only) at one replay time into the same
// snapshot shape the live device stream has, so the twin maps recorded values exactly like live ones, and then labels the result HISTORICAL REPLAY.
// A column the recording does not have (an older schema, or a sensor that was not fitted yet) is simply missing from the snapshot, so its parts show UNAVAILABLE;
// nothing is filled in, interpolated or estimated, and nothing here can send a command.

const strip = (h) => h.replace(/\[.*?\]$/, '');
const finite = (v) => typeof v === 'number' && Number.isFinite(v);

/** Index of the last row at or before time `t` (rows are in recording order; time_s is column 0). */
export function rowAt(rows, t) {
  if (!rows.length) return -1;
  let lo = 0, hi = rows.length - 1;
  if (t <= rows[0][0]) return 0;
  while (lo < hi) { const mid = (lo + hi + 1) >> 1; if (rows[mid][0] <= t) lo = mid; else hi = mid - 1; }
  return lo;
}

/** Recorded RFID actions from the session's events (serial_bridge writes RFID_LOCAL_ACTION: "TAP act=START rsn=... tag=..."). */
export function rfidEvents(events) {
  return (events || []).filter((e) => e.type === 'RFID_LOCAL_ACTION').map((e) => {
    const m = String(e.details || '');
    const g = (k) => (new RegExp(`${k}=(\\S*)`).exec(m) || [])[1] || '';
    const act = g('act');
    return { time_s: e.time_s, event: (m.split(' ')[0] || 'EVENT'), action: act, authorized: act === 'START' || act === 'STOP', reason: g('rsn'), tag_hash: g('tag'), target_rpm: act === 'START' ? 1500 : null };
  });
}

/** Snapshot (the device-stream shape) for replay time `t` of `data`, or null when the session has no row. */
export function replaySnap(data, t, nowUnix = Date.now() / 1000) {
  const rows = data?.rows || [];
  const i = rowAt(rows, t);
  if (i < 0) return null;
  const row = rows[i];
  const col = {};
  (data.columns || []).forEach((h, k) => { col[strip(h)] = k; });
  const has = (name) => name in col;
  const get = (name) => (has(name) ? row[col[name]] : undefined);
  const vflag = (name) => { const v = get(name); return v === undefined ? undefined : v === 1; };
  const rec = (value, valid) => ({ value: finite(value) ? value : null, valid: valid !== undefined ? !!valid && finite(value) : finite(value), stale: false, origin: 'device_measurement', received_unix: nowUnix, note: null });
  const values = {};
  const put = (key, name, validName) => { if (has(name)) values[key] = rec(get(name), validName ? vflag(validName) : undefined); };
  put('rpm', 'rpm', 'rpm_valid'); put('current', 'current', 'current_valid'); put('voltage', 'voltage', 'voltage_valid'); put('power', 'power', 'power_valid');
  put('housing', 'housing_temp', 'housing_temp_valid'); put('duty', 'duty', 'duty_valid');
  if (has('vib_rms')) { put('vibration', 'vib_rms', 'vib_rms_valid'); put('vib_rms', 'vib_rms', 'vib_rms_valid'); }
  for (const k of ['vib_peak', 'vib_crest', 'vib_dom_freq', 'vib_o1', 'vib_o2', 'vib_o3']) put(k, k);
  put('dynamic_acceleration', 'dyn_accel');
  if (has('accel_mag')) {
    const ok = vflag('accel_valid');
    values.acceleration = { ...rec(get('accel_mag'), ok), x_g: get('accel_x'), y_g: get('accel_y'), z_g: get('accel_z') };
    put('accel_x', 'accel_x', 'accel_valid'); put('accel_y', 'accel_y', 'accel_valid'); put('accel_z', 'accel_z', 'accel_valid');
  }
  if (has('sound_dbfs')) {
    const ok = vflag('sound_valid');
    put('sound_dbfs', 'sound_dbfs', 'sound_valid'); put('sound_rms', 'sound_rms', 'sound_valid'); put('sound_dom_freq', 'sound_dom_freq', 'sound_valid'); put('sound_centroid', 'sound_centroid', 'sound_valid');
    put('sound_peak', 'sound_peak', 'sound_valid'); put('sound_crest', 'sound_crest', 'sound_valid');
    values.__audio_ok = ok;
  }
  const qCode = get('sound_quality');
  const qMap = { 0: 'NONE', 1: 'OK', 2: 'WEAK', 3: 'CLIPPED', 4: 'STALE' };
  const soundQual = finite(qCode) ? (qMap[qCode] ?? String(qCode)) : null;
  const audio = has('sound_dbfs') ? { valid: !!values.sound_dbfs?.valid, dbfs: values.sound_dbfs?.value ?? null, rms: values.sound_rms?.value ?? null,
    peak: values.sound_peak?.value ?? (finite(get('sound_peak')) ? get('sound_peak') : null),
    crest_factor: values.sound_crest?.value ?? (finite(get('sound_crest')) ? get('sound_crest') : null),
    dominant_hz: values.sound_dom_freq?.value ?? null, spectral_centroid_hz: values.sound_centroid?.value ?? null,
    band_low_pct: finite(get('sound_band_low')) ? get('sound_band_low') : null,
    band_mid_pct: finite(get('sound_band_mid')) ? get('sound_band_mid') : null,
    band_high_pct: finite(get('sound_band_high')) ? get('sound_band_high') : null,
    clipping: finite(get('sound_clipping')) ? get('sound_clipping') !== 0 : false,
    quality: soundQual, stale: false, received_unix: nowUnix } : null;
  delete values.__audio_ok;
  const vib = has('vib_rms') ? { valid: !!values.vibration?.valid, rms_g: values.vibration?.value ?? null, peak_g: values.vib_peak?.value ?? null, crest: values.vib_crest?.value ?? null, dominant_hz: values.vib_dom_freq?.value ?? null,
    fs_hz: get('vib_fs') ?? null, samples: null, overruns: null, stale: false, spectrum: null, orders: { o1: values.vib_o1?.value ?? null, o2: values.vib_o2?.value ?? null, o3: values.vib_o3?.value ?? null } } : null;
  // RFID events up to this time, re-timed so "N s ago" is relative to the replay position (the key is drawn at the reader for a few seconds after an event)
  const ev = rfidEvents(data.events).filter((e) => finite(e.time_s) && e.time_s <= t).map((e) => ({ ...e, received_unix: nowUnix - (t - e.time_s) }));
  const physical = /^(PHYSICAL|HW)$/i.test(String(data.mode || ''));
  return {
    connection: 'CONNECTED', handshake: true, origin: physical ? 'physical_device' : 'device_firmware_simulation', telemetry_fresh: true, last_rx_unix: nowUnix, device_id: null, firmware: null, port: null,
    drive: null, values, audio, vib, rfid: { health: null, events: ev.slice(-10), keys: null }, sensor_health_leds: null, hw_state: null, analysis: null,
    _replay: { t: rows[i][0], index: i, columns: data.columns, physical },
  };
}

/** Relabel a model built by the live mapping as a historical replay (the values are the recording's, the speed is the recorded one, the scene says so). */
export function replayModel(model, data, snap, duration) {
  const t = snap._replay.t;
  const word = (r) => (r.observed ? `recorded at t = ${t.toFixed(1)} s` : r.observed);
  const parts = model.parts.map((p) => ({ ...p, readings: p.readings.map((r) => ({ ...r, observed: r.status === 'unavailable' ? (r.observed === '—' ? '—' : 'not in this recording') : word(r),
    note: r.status === 'unavailable' ? 'This recording has no valid value for this measurement. Nothing is filled in.' : r.note && /stale|live/i.test(r.note) ? null : r.note })) }));
  const rpm = snap.values.rpm;
  const known = !!(rpm && rpm.valid && finite(rpm.value));
  const spinning = known && rpm.value > 50;
  const meta = [`Recording ${data.session}`, `${data.mode || 'unknown mode'}`, data.schema || 'unknown schema'].join(' · ');
  return {
    ...model, parts, replay: true, sourceTag: 'HISTORICAL', freshness: 'live',
    state: { tone: 'info', label: 'HISTORICAL REPLAY', detail: `${meta}. t = ${t.toFixed(1)} s of ${duration.toFixed(1)} s. Recorded values, not live. Nothing is sent to the device.` },
    connection: { tone: 'info', label: 'replaying a recording' }, updated: `recorded t = ${t.toFixed(1)} s`, clock: null,
    motion: { spinning, rpm: spinning ? rpm.value : null, known, state: spinning ? 'turning' : known ? 'stopped' : 'unknown', requested: null,
      note: known ? `The shaft follows the recorded measured speed (${rpm.value.toFixed(0)} rpm at t = ${t.toFixed(1)} s).` : 'This recording has no valid measured speed at this time: shaft motion is unknown (drawn frozen).' },
    facts: [['Origin', 'Historical recording (read-only replay)'], ['Session', data.session], ['Mode recorded', String(data.mode || 'unknown')], ['Schema', String(data.schema || 'unknown')],
      ['Samples', `${data.samples_total} (every ${data.thinned_every} shown)`], ['Provenance', data.provenance?.class || data.provenance?.source || 'see session record']],
    findings: [{ tone: 'info', label: 'Historical replay', detail: 'Recorded values only. A measurement the recording lacks is shown UNAVAILABLE, never filled in.' }],
    alerts: (model.alerts || []).filter((a) => a.kind === 'observation'), hypotheses: [], links: model.links,
  };
}
