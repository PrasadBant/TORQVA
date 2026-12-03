// Edge AI, Live summary strip: availability, execution provenance, normalised score against the 1.0 threshold, RPM, input quality and latency.
import React from 'react';
import { AlertTriangle, Gauge } from 'lucide-react';
import { AlertPanel, Pill } from '../../components/components.jsx';
import { TermHelp } from '../../shared/IntelligenceWorkspace.jsx';
import { SourceBadge } from './parts.jsx';
import { f, int, ms, num, qualityOf, severityOf, stageOf, stateOf } from './vocab.js';

function when(reading) {
  const t = reading?.edge_window_timestamp;
  if (typeof t !== 'number') return null;
  if (t > 1e9) {
    const age = Math.max(0, Math.round(Date.now() / 1000 - t));
    return `${new Date(t * 1000).toLocaleTimeString()} (${age} s ago)`;
  }
  return `simulated time ${f(t, 0)} s`;
}

function maxTotalTiming(val, execSource) {
  if (val === undefined || val === null) return null;
  if (execSource === 'esp32s3') return { label: 'Worst total', value: ms(val), unit: 'MCU ESP32-S3' };
  if (execSource === 'host_firmware_c') return { label: 'Worst total', value: ms(val), unit: 'host firmware (host_c)' };
  const formatted = num(val) ? (val < 1 ? val.toFixed(3) : val.toFixed(2)) : '—';
  return { label: 'Worst total', value: formatted, unit: 'ms' };
}

export function OverviewTab({ ov, err, models, mode }) {
  const reading = ov?.reading;
  const available = !!(ov?.available && reading);
  const st = available ? stateOf(reading.edge_anomaly_state, reading.edge_state_code) : null;
  const score = reading?.edge_anomaly_score;
  const q = qualityOf(reading?.edge_input_quality);
  const physical = mode === 'PHYSICAL';
  const execSource = available ? (reading.edge_execution_source || ov.execution_source) : 'unavailable';
  const host = available && reading.edge_execution_source !== 'esp32s3';
  const latencyScope = reading?.edge_execution_source === 'esp32s3' ? 'ESP32-S3' : 'host timing, not ESP32-S3';

  const maxTotalItem = available ? maxTotalTiming(reading.edge_max_total_ms, execSource) : null;
  const modelStage = available
    ? stageOf(reading.stage || (models?.models || []).find((m) => m.version === reading.edge_model_version)?.stage)
    : null;

  return (
    <div className="eai-ov" data-testid="eai-overview">
      {err && <AlertPanel tone="warn" title="Backend not reachable" testid="eai-poll-error">The values below are the last ones received and may be out of date.</AlertPanel>}
      {!available ? (
        <div className="eai-live-empty">
          <AlertPanel tone="warn" icon={AlertTriangle} title="Neural inference is not reporting" testid="eai-unavailable" role="note">
            {ov ? <>{(ov.reason || 'No reason was reported').replace(/[.\s]*$/, '')}. No neural score is drawn or estimated while the model is not reporting; the acoustic levels above are independent of it.</> : 'Waiting for the first answer from the backend.'}
          </AlertPanel>
          <div className="eai-live-empty-meta" data-testid="eai-reading-empty">
            <SourceBadge source="unavailable" />
            <span className="eai-fine">
              {ov
                ? (physical
                  ? (ov.device_connected && ov.reading?.edge_state_code === 1
                    ? 'Edge inference starts when the motor is running (about 150 RPM or more). Until then no neural score exists; this is not a healthy result.'
                    : 'Connect a device whose firmware reports Edge AI, or switch to Simulation mode.')
                  : 'Start a simulation to see host inference on simulated acoustic windows.')
                : 'Loading…'}
            </span>
          </div>
        </div>
      ) : (
        <section className="tq-card eai-live-strip" aria-label="Live acoustic analysis summary" data-testid="eai-reading">
          <header className="eai-live-head">
            <div className="tq-card-title">
              <span className="tq-card-icon" aria-hidden="true"><Gauge size={16} /></span>
              <div>
                <h3>Live acoustic summary <TermHelp term="reconstruction_error" /></h3>
                <p className="tq-card-sub">Normalised unfamiliarity against the 1.0 healthy ceiling with execution provenance</p>
              </div>
            </div>
            <span className="eai-card-right">
              {reading.stale && <Pill tone="warn">Stale</Pill>}
              <Pill tone={st.tone}>{st.label}</Pill>
              <SourceBadge source={execSource} />
            </span>
          </header>

          <div className="eai-kpi-strip" data-testid="eai-kpi-strip">
            <div className="eai-kpi">
              <span>Normalised score <TermHelp term="reconstruction_error" /></span>
              <strong className="tq-num eai-kpi-score" data-testid="eai-score">{st.abstain ? '—' : f(score, 2)}</strong>
              <small>{st.abstain ? 'no score for this window' : 'times healthy reference (threshold 1.0)'}</small>
              <small>{st.abstain ? 'Severity: not applicable' : `Severity: ${severityOf(reading.edge_severity)}`}</small>
            </div>
            <div className="eai-kpi">
              <span>Speed &amp; gate <TermHelp term="abstention" /></span>
              <strong className="tq-num">{int(reading.edge_rpm)} RPM</strong>
              <small>Input quality: {q.label}</small>
              <small>Dropped windows: {int(reading.edge_dropped_windows)}</small>
            </div>
            <div className="eai-kpi">
              <span>Model &amp; window</span>
              <strong className="tq-num">{reading.edge_model_version || '—'}</strong>
              <small>{modelStage}</small>
              <small>Last window: {when(reading) || '—'}</small>
            </div>
            <div className="eai-kpi">
              <span>Latency ({latencyScope})</span>
              <strong className="tq-num">{ms(reading.edge_inference_ms)}</strong>
              <small>
                Inference{reading.edge_feature_ms !== undefined && reading.edge_feature_ms !== null ? ` · Feature: ${ms(reading.edge_feature_ms)}` : ''}
              </small>
              {maxTotalItem && <small>{maxTotalItem.label}: {maxTotalItem.value} {maxTotalItem.unit}</small>}
            </div>
          </div>

          <div className="eai-live-foot">
            <p className="eai-note" data-testid="eai-state-note">{st.note}</p>
            <p className="eai-fine">
              {host
                ? (reading.edge_execution_source === 'host_firmware_c'
                  ? 'Firmware C code ran on the host, so timing is not ESP32-S3 timing. '
                  : 'Produced on the host, not on the ESP32-S3; timing is host timing. ')
                : ''}
              Advisory unfamiliarity score only — never a fault probability and never confirms or locates a fault.
            </p>
          </div>
        </section>
      )}
    </div>
  );
}
