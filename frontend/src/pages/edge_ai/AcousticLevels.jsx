// Edge AI, progressive availability. Each level (live acoustic monitoring, classical acoustic intelligence, neural candidate training,
// validated neural intelligence, physical embedded inference) has its own status and reason, so the page is never wholly unavailable
// just because no physically trained model exists. Everything here comes from /edge-ai/acoustic; nothing is synthesised in the browser:
// no spectrum is drawn from band percentages and no waveform is drawn from summary measurements.
import React, { useMemo } from 'react';
import { Layers, Mic, Waves } from 'lucide-react';
import { AlertPanel, Card, MetricList, Pill } from '../../components/components.jsx';
import { ChartGuide, WorkspaceSection } from '../../shared/IntelligenceWorkspace.jsx';
import { LineChart, ShareBar } from './charts.jsx';
import { Facts } from './parts.jsx';
import { f, hz, int, num } from './vocab.js';

export const LEVEL_STATUS = {
  AVAILABLE: { label: 'Available', tone: 'ok' },
  PARTIAL: { label: 'Partly available', tone: 'info' },
  NOT_READY: { label: 'Not ready', tone: 'warn' },
  NOT_AVAILABLE: { label: 'Not available', tone: 'off' },
};
export const levelStatusOf = (s) => LEVEL_STATUS[s] || LEVEL_STATUS.NOT_AVAILABLE;

const STAGE_STATUS = {
  WORKING: { label: 'Working', tone: 'ok' },
  PARTIAL: { label: 'Partial', tone: 'info' },
  NOT_DEPLOYED: { label: 'Not deployed', tone: 'warn' },
  MISSING: { label: 'Missing', tone: 'off' },
  UNKNOWN: { label: 'Unknown', tone: 'off' },
};

const ORIGIN_TEXT = {
  PHYSICAL_DEVICE: 'Measured by the microphone on the physical device',
  DEVICE_FIRMWARE_SIMULATION: 'Device firmware in its simulation mode (not a physical measurement)',
  SIMULATED: 'SIMULATED acoustic summary (not a physical measurement)',
  none: 'No acoustic source',
};

function evidenceRows(ev) {
  if (!ev || typeof ev !== 'object') return [];
  return Object.entries(ev)
    .filter(([, v]) => v !== null && v !== undefined && typeof v !== 'object')
    .slice(0, 8)
    .map(([k, v]) => [k.replaceAll('_', ' '), typeof v === 'number' ? (Number.isInteger(v) ? int(v) : f(v, 2)) : String(v)]);
}

/** The five-level ladder. Each level stands alone: a missing neural model never hides live microphone measurements. */
export function LevelsPanel({ acoustic, err }) {
  const levels = acoustic?.levels || [];
  return (
    <section className="tq-card eai-levels" aria-label="Edge AI availability by level" data-testid="eai-levels">
      <header className="eai-live-head">
        <div className="tq-card-title">
          <span className="tq-card-icon" aria-hidden="true"><Layers size={16} /></span>
          <div>
            <h3>What is available now</h3>
            <p className="tq-card-sub">Five independent levels, from live microphone measurements to neural inference on the device. Each has its own status and reason.</p>
          </div>
        </div>
      </header>
      {err && (
        <AlertPanel tone="warn" title={acoustic ? 'Levels may be out of date' : 'Levels not available from this backend'} testid="eai-levels-error">
          {acoustic ? 'The last poll failed; the levels below are the last ones received.' : `The /edge-ai/acoustic request failed (${err?.status || err?.message || 'error'}). No level is shown rather than guessed.`}
        </AlertPanel>
      )}
      {!acoustic && !err && <p className="eai-fine">Loading the availability of each level…</p>}
      {acoustic && levels.length === 0 && <p className="eai-fine" data-testid="eai-levels-none">{acoustic.reason || 'The backend did not report any level.'}</p>}
      <ol className="eai-level-list">
        {levels.map((lv) => {
          const st = levelStatusOf(lv.status);
          const rows = evidenceRows(lv.evidence);
          return (
            <li key={lv.id} className={`eai-level is-${st.tone}`} data-testid={`eai-level-${lv.id}`} data-status={lv.status}>
              <div className="eai-level-head">
                <span className="eai-level-id tq-num">{lv.id}</span>
                <strong>{lv.title}</strong>
                <Pill tone={st.tone}>{st.label}</Pill>
              </div>
              <p className="eai-level-reason" data-testid={`eai-level-${lv.id}-reason`}>{lv.reason}</p>
              {Array.isArray(lv.missing) && lv.missing.length > 0 && (
                <ul className="eai-level-missing" data-testid={`eai-level-${lv.id}-missing`}>
                  {lv.missing.map((m) => <li key={m}>{m}</li>)}
                </ul>
              )}
              {rows.length > 0 && <Facts rows={rows} label={`${lv.title} evidence`} />}
            </li>
          );
        })}
      </ol>
    </section>
  );
}

const pts = (rows, key) => rows.map((r) => [r.t, num(r[key]) ? r[key] : null]);

/** Spectrum and spectrogram: drawn only from a real spectrum array reported by the device, never from the three band percentages. */
function SpectrumBlock({ acoustic }) {
  const sp = acoustic.spectrum;
  const series = useMemo(() => (sp && Array.isArray(sp.db)
    ? [{ id: 'aspec', label: `Spectrum (${sp.unit || 'dB'})`, color: 'var(--tq-chart-3)', width: 1.4, points: sp.db.map((v, i) => [sp.f1 + i * sp.df, v]) }]
    : []), [sp]);
  const sg = acoustic.spectrogram;
  if (!sp) {
    return (
      <AlertPanel tone="info" title="No acoustic spectrum, spectrogram or FFT" role="note" testid="eai-spectrum-reason">
        {acoustic.spectrum_reason || 'The device does not report an acoustic spectrum.'} Nothing is drawn in its place: a spectrum is never reconstructed from band percentages.
      </AlertPanel>
    );
  }
  return (
    <div className="eai-sig-grid" data-testid="eai-acoustic-spectrum">
      <LineChart title="Acoustic spectrum (device)" description={`${sp.db.length} bins of ${f(sp.df, 1)} Hz from ${hz(sp.f1)}; computed on the device`} series={series}
        xLabel="Hz" yLabel={sp.unit || 'dB'} yFormat={(v) => `${Math.round(v)}`} height={205} testid="eai-acoustic-spectrum-chart" />
      {sg && Array.isArray(sg.rows) && sg.rows.length > 1 ? <Spectrogram sg={sg} /> : (
        <p className="eai-fine" data-testid="eai-spectrogram-wait">A spectrogram appears once at least two spectra have been received.</p>
      )}
    </div>
  );
}

function Spectrogram({ sg }) {
  const rows = sg.rows.slice(-60);
  const bins = Math.min(64, rows[0]?.length || 0);
  let lo = Infinity; let hi = -Infinity;
  rows.forEach((r) => r.slice(0, bins).forEach((v) => { if (num(v)) { lo = Math.min(lo, v); hi = Math.max(hi, v); } }));
  const span = hi - lo || 1;
  return (
    <figure className="eai-spectrogram" data-testid="eai-spectrogram">
      <figcaption className="eai-fine">Spectrogram: {rows.length} device spectra, oldest at the top (relative level, {sg.unit || 'dB'})</figcaption>
      <svg viewBox={`0 0 ${bins} ${rows.length}`} preserveAspectRatio="none" role="img" aria-label="Acoustic spectrogram from device spectra" width="100%" height="220">
        {rows.map((r, y) => r.slice(0, bins).map((v, x) => (num(v)
          ? <rect key={`${y}-${x}`} x={x} y={y} width="1" height="1" fill="var(--tq-chart-1)" fillOpacity={0.08 + 0.92 * ((v - lo) / span)} />
          : null)))}
      </svg>
    </figure>
  );
}

function StatsBlock({ stats }) {
  if (!stats) return null;
  if (!stats.available) {
    return <AlertPanel tone="info" title="Statistical change detection is abstaining" role="note" testid="eai-stats-abstain">{stats.reason}</AlertPanel>;
  }
  const tone = stats.state === 'CHANGED' ? 'warn' : 'info';
  return (
    <Card title="Statistical change detection" sub={stats.label} testid="eai-stats">
      <p className="eai-note" data-testid="eai-stats-state"><Pill tone={tone}>{stats.state === 'CHANGED' ? 'Changed against recent baseline' : 'Within recent baseline'}</Pill></p>
      <MetricList
        label="Robust z-scores against this speed regime"
        items={(stats.features || []).map((x) => ({ label: x.label, value: num(x.z) ? f(x.z, 1) : '—', unit: `z (latest ${f(x.latest, 1)} ${x.unit || ''}, median ${f(x.median, 1)})` }))}
      />
      <p className="eai-fine">Baseline: {int(stats.baseline_rows)} recent readings in speed regime {stats.speed_regime ?? '—'}. A change is not a fault and the baseline is not a verified reference.</p>
    </Card>
  );
}

/** L1 + L2: live microphone measurements with bounded trends, classical frequency features and statistical change detection. */
export function AcousticLive({ acoustic }) {
  const a = acoustic || {};
  const l = a.latest || {};
  const rows = a.history?.rows || [];
  const detail = a.detail?.rows || [];
  const level = useMemo(() => [
    { id: 'dbfs', label: 'Level (dBFS)', color: 'var(--tq-chart-1)', width: 1.6, points: pts(rows, 'dbfs') },
  ], [rows]);
  const freq = useMemo(() => [
    { id: 'dom', label: 'Dominant frequency', color: 'var(--tq-chart-2)', width: 1.4, points: pts(rows, 'dominant_hz') },
    { id: 'cen', label: 'Spectral centroid', color: 'var(--tq-chart-3)', width: 1.4, points: pts(rows, 'centroid_hz') },
  ], [rows]);
  const bands = useMemo(() => [
    { id: 'bl', label: 'Low band %', color: 'var(--tq-chart-1)', width: 1.4, points: pts(detail, 'band_low_pct') },
    { id: 'bm', label: 'Mid band %', color: 'var(--tq-chart-2)', width: 1.4, points: pts(detail, 'band_mid_pct') },
    { id: 'bh', label: 'High band %', color: 'var(--tq-chart-3)', width: 1.4, points: pts(detail, 'band_high_pct') },
  ], [detail]);
  const crest = useMemo(() => [
    { id: 'crest', label: 'Crest factor', color: 'var(--tq-chart-4)', width: 1.4, points: pts(detail, 'crest_factor') },
  ], [detail]);
  const tfmt = (v) => (num(v) && v > 1e9 ? new Date(v * 1000).toLocaleTimeString([], { minute: '2-digit', second: '2-digit' }) : `${Math.round(v)}`);
  const sh = (v) => (num(v) ? v / 100 : null);

  // Why a trend can be empty: the simulator keeps no acoustic history; a device only has one once summaries arrive.
  const noTrend = a.origin === 'SIMULATED'
    ? 'No trend in Simulation mode: the simulator supplies only its latest acoustic summary and keeps no history.'
    : 'No readings yet. The trend starts when acoustic summaries arrive.';

  if (!a.available) {
    return (
      <AlertPanel tone="warn" icon={Mic} title="No live microphone measurement" role="note" testid="eai-acoustic-unavailable">
        {(a.reason || 'The backend has not reported an acoustic measurement').replace(/[.\s]*$/, '')}. No acoustic value is shown or estimated.
      </AlertPanel>
    );
  }
  const items = [
    { label: 'Level (relative)', value: f(l.dbfs, 1), unit: 'dBFS, not dB SPL' },
    { label: 'RMS', value: f(l.rms, 4) },
    { label: 'Peak', value: f(l.peak, 3) },
    { label: 'Crest factor', value: f(l.crest_factor, 2) },
    { label: 'Clipping', value: l.clipping ? 'Clipped' : 'Not clipped' },
    { label: 'Input quality', value: l.quality || '—' },
    { label: 'Dominant frequency', value: hz(l.dominant_hz) },
    { label: 'Spectral centroid', value: hz(l.spectral_centroid_hz) },
    { label: 'Speed at reading', value: num(l.rpm) ? `${int(l.rpm)} RPM` : '—' },
  ];
  return (
    <div className="eai-stack" data-testid="eai-acoustic-live" data-origin={a.origin}>
      <WorkspaceSection stepLabel="Level 1" title="Live acoustic monitoring" helpTerm="signal_health"
        summary={`${ORIGIN_TEXT[a.origin] || a.origin}. ${a.provenance || ''}`} compact>
        <div className="eai-sig-grid">
          <Card icon={Mic} title="Latest microphone reading" sub={l.stale ? 'Stale: no fresh reading' : num(l.age_s) ? `Received ${f(l.age_s, 1)} s ago` : 'Latest summary; its age is not reported'} testid="eai-acoustic-latest">
            {l.stale && <Pill tone="warn">Stale</Pill>}
            <MetricList items={items} label="Latest acoustic measurements" />
          </Card>
          <div>
            <LineChart title="Amplitude trend" description={`${rows.length} readings, bounded history (${a.history?.source || 'device model'})`} series={level}
              xLabel="time" yLabel="dBFS" xFormat={tfmt} height={240} testid="eai-acoustic-amplitude" emptyText={noTrend} />
            <ChartGuide title="How to read the amplitude trend" shows="Relative sound level of each microphone summary over time."
              howToRead="Steps up or down usually follow speed or load changes; compare with the speed reported at the same time."
              reading={`Latest ${f(l.dbfs, 1)} dBFS${l.clipping ? ' (clipped)' : ''}.`}
              limitations="dBFS is relative to digital full scale and uncalibrated: it is not dB SPL." />
          </div>
        </div>
      </WorkspaceSection>
      <WorkspaceSection stepLabel="Level 2" title="Classical acoustic intelligence" helpTerm="signal_health"
        summary="Frequency features computed on the device, trended and compared with this session's recent readings on the host." compact>
        <div className="eai-sig-grid">
          <LineChart title="Frequency trend" description="Dominant frequency and spectral centroid" series={freq} xLabel="time" yLabel="Hz" xFormat={tfmt} height={190} testid="eai-acoustic-freq" emptyText={noTrend} />
          <Card icon={Waves} title="Energy by band" sub="Share of the signal energy, latest reading" testid="eai-acoustic-bands">
            <ul className="eai-shares">
              <ShareBar label="Low" value={sh(l.band_low_pct)} />
              <ShareBar label="Mid" value={sh(l.band_mid_pct)} />
              <ShareBar label="High" value={sh(l.band_high_pct)} />
            </ul>
          </Card>
        </div>
        <div className="eai-sig-grid">
          <LineChart title="Band split trend" description={a.detail?.note || 'Band shares over time'} series={bands} xLabel="time" yLabel="%" xFormat={tfmt} height={190} testid="eai-acoustic-band-trend" emptyText={noTrend} />
          <LineChart title="Crest factor trend" description="Impulsiveness of the sound" series={crest} xLabel="time" yLabel="crest" xFormat={tfmt} height={190} testid="eai-acoustic-crest-trend" emptyText={noTrend} />
        </div>
        <StatsBlock stats={a.stats} />
        <SpectrumBlock acoustic={a} />
      </WorkspaceSection>
    </div>
  );
}

/** INMP441 to page, stage by stage, with the evidence the backend used for each status. */
export function PipelinePanel({ acoustic }) {
  const stages = acoustic?.pipeline || [];
  if (!stages.length) return null;
  return (
    <Card title="Acoustic pipeline, microphone to page" sub="Status of each stage from live evidence" testid="eai-pipeline">
      <table className="eai-pipeline">
        <thead><tr><th scope="col">Stage</th><th scope="col">Status</th><th scope="col">Evidence</th></tr></thead>
        <tbody>
          {stages.map((s) => {
            const st = STAGE_STATUS[s.status] || STAGE_STATUS.UNKNOWN;
            return (
              <tr key={s.stage} data-testid="eai-pipeline-stage" data-status={s.status}>
                <th scope="row">{s.stage}</th>
                <td><Pill tone={st.tone}>{st.label}</Pill></td>
                <td className="eai-fine">{s.evidence}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </Card>
  );
}
