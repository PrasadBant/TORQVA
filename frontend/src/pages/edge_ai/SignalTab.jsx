// Edge AI, Acoustic signal. Simulation: 14-band spectrum, synthesised waveform and FFT. Physical: on-device summary measurements only (raw samples never leave the device).
import React, { useMemo } from 'react';
import { AlertPanel, Card, Empty, MetricList } from '../../components/components.jsx';
import { api } from '../../shared/api.js';
import { ChartGuide, TermHelp, WorkspaceSection } from '../../shared/IntelligenceWorkspace.jsx';
import { BandChart, LineChart, ShareBar } from './charts.jsx';
import { useLoad, usePoll } from './hooks.js';
import { f, hz, num } from './vocab.js';

function SimSignal({ sig, reading, modelData, modelLoading, activeVersion }) {
  const step = sig.waveform_step || 1;
  const sr = sig.sample_rate_hz || 16000;
  const wave = useMemo(() => [{ id: 'wave', label: 'Amplitude (synthesised)', color: 'var(--tq-chart-1)', width: 1.4, points: (sig.waveform || []).map((v, i) => [(i * step / sr) * 1000, v]) }], [sig.waveform, step, sr]);
  const spec = useMemo(() => [{ id: 'spec', label: 'Spectrum', color: 'var(--tq-chart-3)', width: 1.4, points: (sig.spectrum_db || []).map((v, i) => [i * sig.bin_hz, v]) }], [sig.spectrum_db, sig.bin_hz]);
  const peak = useMemo(() => {
    let bi = -1; let bv = -Infinity;
    (sig.spectrum_db || []).forEach((v, i) => { if (i > 0 && v > bv) { bv = v; bi = i; } });
    return bi > 0 ? bi * sig.bin_hz : null;
  }, [sig.spectrum_db, sig.bin_hz]);

  const model = reading?.edge_model_version;
  const regime = reading?.edge_speed_bin;
  const matchesParent = Boolean(model && activeVersion && model === activeVersion);
  const fallbackModel = useLoad(model && !matchesParent ? () => api.edgeModel(model) : null, [model, matchesParent]);
  const resolvedModel = matchesParent ? modelData : fallbackModel.data;
  const isModelLoading = matchesParent ? modelLoading : fallbackModel.loading;

  const healthy = useMemo(() => {
    const hs = resolvedModel?.healthy_signature;
    if (!hs) return null;
    if (hs[String(regime)]) return hs[String(regime)];
    const rpm = reading?.edge_rpm;
    return Object.values(hs).find((b) => num(rpm) && rpm >= b.rpm_range[0] && rpm < b.rpm_range[1]) || null;
  }, [resolvedModel, regime, reading?.edge_rpm]);

  const feats = sig.features || {};
  const items = [
    { label: 'RMS level (relative)', value: f(feats.dbfs, 1), unit: 'dBFS, not dB SPL' },
    { label: 'Crest factor', value: f(feats.crest, 2) },
    { label: 'Dominant frequency (peak bin)', value: hz(peak) },
    { label: 'Spectral centroid', value: hz(feats.centroid_hz) },
    { label: 'Flatness', value: f(feats.flatness, 2) },
    { label: 'Roll-off', value: hz(feats.rolloff_hz) },
    { label: 'Clipping', value: sig.clipping ? 'Clipped: window rejected' : 'Not clipped' },
  ];

  return (
    <div className="eai-sig" data-testid="eai-signal-sim">
      <AlertPanel tone="info" title="SYNTHESISED, NOT MEASURED" role="note" testid="eai-waveform-label">
        <span data-testid="eai-waveform-label-text">{sig.waveform_label}</span>
      </AlertPanel>
      <WorkspaceSection
        stepLabel="Acoustic Input"
        title="14-band spectrum, synthesised waveform & FFT"
        helpTerm="signal_health"
        summary="Inspects window quality (clipping, level) and 14-band frequency distribution before neural scoring."
        compact
      >
        <div className="eai-sig-grid">
          <div>
            <BandChart
              title="14 band energies"
              description="Current window against the healthy reference for this speed"
              values={sig.band_db || []}
              edges={sig.band_edges_hz || []}
              healthy={healthy}
              height={220}
              testid="eai-bands"
              source={healthy ? `Healthy reference from model ${model}` : (isModelLoading ? 'Loading the healthy reference…' : 'Healthy reference not available')}
            />
            <ChartGuide
              title="How to read 14 Band Energies"
              shows="Window energy across 14 frequency bands (bars) overlaid with the healthy reference mean ± 1 standard deviation (whiskers)."
              howToRead="Bands standing above the whisker caps drive higher reconstruction error in the neural autoencoder."
              reading={healthy ? `Comparing against ${healthy.windows} healthy reference windows (${healthy.rpm_range?.[0]}–${healthy.rpm_range?.[1]} RPM).` : 'Healthy speed reference unavailable for this bin.'}
              limitations="Reference whiskers are derived from synthetic training sessions, not physical motor audio."
            />
          </div>
          <Card title={<>Measurements <TermHelp term="signal_health" /></>} testid="eai-sig-metrics">
            <MetricList items={items} label="Acoustic measurements" />
          </Card>
        </div>
        <div>
          <div className="eai-sig-grid">
            <LineChart title="Waveform" description={`${sr / 1000} kHz sample rate, every ${step === 1 ? 'sample' : `${step}nd sample`} shown`} series={wave} xLabel="ms" yLabel="amplitude (full scale)" yFormat={(v) => `${+v.toFixed(3)}`} xFormat={(v) => `${+v.toFixed(1)}`} height={205} testid="eai-waveform" />
            <LineChart title="Spectrum (FFT)" description={`bin width ${sig.bin_hz} Hz`} series={spec} xLabel="Hz" yLabel="dB" yFormat={(v) => `${Math.round(v)}`} height={205} testid="eai-spectrum" />
          </div>
          <ChartGuide
            title="How to read Waveform & FFT Spectrum"
            shows="Synthesised 1024-sample acoustic window (left) and its frequency-domain FFT magnitude (right)."
            howToRead="Look for clipped flat-tops in the waveform and sharp tonal spikes or raised broadband floors in the FFT."
            reading={`${peak ? `Peak bin near ${hz(peak)} · ` : ''}RMS ${f(feats.dbfs, 1)} dBFS (${sig.clipping ? 'clipped' : 'not clipped'}).`}
            limitations="Synthesised from the simulator's acoustic summary for host inference; never a physical microphone recording."
          />
        </div>
      </WorkspaceSection>
    </div>
  );
}

function PhysSignal({ sig }) {
  const s = sig.summary || {};
  const items = [
    { label: 'RMS', value: f(s.rms, 4) },
    { label: 'Level (relative)', value: f(s.dbfs, 1), unit: 'dBFS' },
    { label: 'Peak', value: f(s.peak, 3) },
    { label: 'Crest factor', value: f(s.crest_factor, 2) },
    { label: 'Dominant frequency', value: hz(s.dominant_hz) },
    { label: 'Spectral centroid', value: hz(s.spectral_centroid_hz) },
    { label: 'Clipping', value: s.clipping ? 'Clipped' : 'Not clipped' },
  ];
  const sh = (v) => (num(v) ? v / 100 : null);
  return (
    <WorkspaceSection
      stepLabel="Device Summary"
      title="On-device acoustic summary (no raw audio)"
      helpTerm="signal_health"
      summary="Summary measurements reported by the device while keeping raw microphone samples strictly on-board."
      compact
    >
      <div className="eai-sig-grid" data-testid="eai-signal-phys">
        <Card title={<>Microphone summary <TermHelp term="signal_health" /></>} sub="Measured on the device, about once a second" testid="eai-sig-metrics">
          <MetricList items={items} label="Microphone summary measurements" />
          <p className="eai-fine" data-testid="eai-level-note">{sig.relative_level_note}</p>
        </Card>
        <Card title="Energy by band" sub="Share of the signal energy" testid="eai-shares">
          <ul className="eai-shares">
            <ShareBar label="Low" value={sh(s.band_low_pct)} />
            <ShareBar label="Mid" value={sh(s.band_mid_pct)} />
            <ShareBar label="High" value={sh(s.band_high_pct)} />
          </ul>
          <ChartGuide
            title="How to read Energy by band"
            shows="Proportion of total acoustic signal energy falling into low, mid, and high frequency bands on the device."
            howToRead="Shifts toward mid or high bands at constant RPM can reflect bearing, gear, or rubbing changes."
            reading={`Low ${num(s.band_low_pct) ? `${Math.round(s.band_low_pct)}%` : '—'} · Mid ${num(s.band_mid_pct) ? `${Math.round(s.band_mid_pct)}%` : '—'} · High ${num(s.band_high_pct) ? `${Math.round(s.band_high_pct)}%` : '—'}.`}
            limitations="Raw audio samples stay on the ESP32-S3; dBFS is relative to digital full scale, not dB SPL."
          />
          <AlertPanel tone="info" title="No waveform or spectrum in Physical mode" role="note" testid="eai-no-waveform">
            Raw audio samples do not leave the device. Only these summary measurements are sent, so no waveform, spectrogram or FFT can be drawn without inventing data.
          </AlertPanel>
        </Card>
      </div>
    </WorkspaceSection>
  );
}

export function SignalTab({ mode, reading, modelData = null, modelLoading = false, activeVersion = '' }) {
  const { data: sig, error } = usePoll(() => api.edgeSignal(mode), { ms: 2000, deps: [mode] });
  if (!sig) return <Empty loading={!error}>{error ? 'The acoustic signal could not be loaded.' : 'Loading the acoustic signal…'}</Empty>;
  if (!sig.available) {
    return (
      <>
        <AlertPanel tone="warn" title="No acoustic signal available" role="note" testid="eai-signal-unavailable">
          {sig.reason || 'The signal is not available.'} Nothing is drawn in its place.
        </AlertPanel>
        {mode === 'PHYSICAL' && (
          <p className="eai-fine" data-testid="eai-no-waveform-note">
            In Physical mode only summary measurements are ever shown: raw samples do not leave the device.
          </p>
        )}
      </>
    );
  }
  return sig.waveform === null || mode === 'PHYSICAL'
    ? <PhysSignal sig={sig} />
    : <SimSignal sig={sig} reading={reading} modelData={modelData} modelLoading={modelLoading} activeVersion={activeVersion} />;
}
