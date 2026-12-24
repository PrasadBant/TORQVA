import React, { useEffect, useState, useCallback } from 'react';
import { Sliders, RotateCcw, ShieldCheck, Check, AlertTriangle, History, RefreshCw } from 'lucide-react';
import { api } from '../shared/api.js';

export function LimitsPanel({ role = 'operator', onUpdated }) {
  const [data, setData] = useState({ limits: {}, change_log: [] });
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState({});
  const [error, setError] = useState(null);
  const [successMsg, setSuccessMsg] = useState(null);
  const [rejected, setRejected] = useState(0);      // bumps the inputs' key so a refused value does not stay on screen as if saved

  const fetchLimits = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await api.getLimits();
      if (res) setData(res);
    } catch (e) {
      setError(e.message || 'Failed to load operational limits');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    fetchLimits();
  }, [fetchLimits]);

  const handleToggle = async (key, currentEnabled, currentValue) => {
    setSaving((s) => ({ ...s, [key]: true }));
    setError(null);
    try {
      const res = await api.updateLimit(key, currentValue, !currentEnabled);
      if (res?.limit) {
        setData((prev) => ({
          ...prev,
          limits: { ...prev.limits, [key]: res.limit },
        }));
      }
      fetchLimits(); // refresh change log
      if (onUpdated) onUpdated();
    } catch (e) {
      setError(e.message || `Failed to update limit ${key}`);
    } finally {
      setSaving((s) => ({ ...s, [key]: false }));
    }
  };

  const handleValueChange = async (key, val, enabled) => {
    const num = parseFloat(val);
    if (isNaN(num) || num === Number(data.limits?.[key]?.value)) return;      // leaving a field unchanged is not a change
    setSaving((s) => ({ ...s, [key]: true }));
    setError(null);
    try {
      const res = await api.updateLimit(key, num, enabled);
      if (res?.limit) {
        setData((prev) => ({
          ...prev,
          limits: { ...prev.limits, [key]: res.limit },
        }));
      }
      fetchLimits(); // refresh change log
      if (onUpdated) onUpdated();
    } catch (e) {
      setError(e.message || `Failed to update value for ${key}`);
      setRejected((n) => n + 1);
    } finally {
      setSaving((s) => ({ ...s, [key]: false }));
    }
  };

  const handleResetDefaults = async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await api.resetLimits();
      if (res) setData(res);
      setSuccessMsg('Limits reset to torqva_limits.h defaults');
      setTimeout(() => setSuccessMsg(null), 3000);
      if (onUpdated) onUpdated();
    } catch (e) {
      setError(e.message || 'Failed to reset limits');
    } finally {
      setLoading(false);
    }
  };

  const isOperator = role === 'operator' || role === 'admin';
  const limitsList = Object.entries(data.limits || {});

  return (
    <div className="tq-card tq-limits" data-testid="limits-panel">
      <header>
        <div className="tq-row">
          <Sliders size={18} aria-hidden="true" />
          <h3>Operational Limits</h3>
          <span className="tq-small tq-muted">(Source: torqva_limits.h)</span>
        </div>

        <div className="tq-row">
          <button type="button" className="tq-btn tq-ghost tq-sm" onClick={fetchLimits} disabled={loading}>
            <RefreshCw size={13} aria-hidden="true" className={loading ? 'tq-spin' : ''} /> Refresh
          </button>
          <button
            type="button"
            className="tq-btn tq-sm"
            onClick={handleResetDefaults}
            disabled={!isOperator || loading}
            data-testid="limits-reset-defaults-btn"
            title="Reset all limits to hardware defaults defined in torqva_limits.h"
          >
            <RotateCcw size={13} aria-hidden="true" /> Reset Defaults
          </button>
        </div>
      </header>

      <div className="tq-callout warn" data-testid="limits-not-protections">
        <strong>Configured values, not protections.</strong> The current firmware evaluates no protective trip, so no limit here stops the motor, whether it is ON or OFF.
      </div>

      {error && (
        <div className="tq-error" role="alert">
          <AlertTriangle size={14} aria-hidden="true" /> <span>{error}</span>
        </div>
      )}

      {successMsg && (
        <div className="tq-callout ok" role="status">
          <Check size={14} aria-hidden="true" /> <span>{successMsg}</span>
        </div>
      )}

      {data.operating_range && (
        <div className="tq-callout" data-testid="limits-operating-policy">
          <div>
            <strong>Operating Envelope:</strong>{' '}
            Regular {data.operating_range.regular_min_rpm ?? 0}–{data.operating_range.regular_max_rpm ?? 2400} RPM ·{' '}
            Extended {data.operating_range.extended_min_rpm ?? 2400}–{data.operating_range.extended_max_rpm ?? 3000} RPM ·{' '}
            Effective PWM Limit {data.operating_range.effective_pwm_limit_pct ?? 70}%{' '}
            ({data.operating_range.extended_pwm_candidate_min_pct ?? 80}–{data.operating_range.extended_pwm_candidate_max_pct ?? 100}% candidate{' '}
            {data.operating_range.extended_pwm_qualified ? 'qualified' : 'pending hardware qualification'})
          </div>
          {data.operating_range.physical_findings?.why_pwm_does_not_guarantee_rpm && (
            <p className="tq-muted">
              {data.operating_range.physical_findings.why_pwm_does_not_guarantee_rpm}
            </p>
          )}
        </div>
      )}

      {/* Limits Table */}
      <div className="tq-table-wrap tq-mb">
        {loading && !limitsList.length ? <p className="tq-muted" role="status">Loading limits…</p> : (
        <table className="tq-table">
          <thead>
            <tr>
              <th scope="col">Limit Parameter</th>
              <th scope="col">State (ON/OFF)</th>
              <th scope="col">Value</th>
              <th scope="col">Range</th>
              <th scope="col">Default</th>
            </tr>
          </thead>
          <tbody>
            {limitsList.map(([k, p]) => (
              <tr key={k}>
                <td>
                  <strong style={{ display: 'block' }}>{p.name}</strong>
                  <span className="tq-small tq-muted">{p.description}</span>
                </td>
                <td>
                  <button
                    type="button"
                    className="tq-btn tq-limit-toggle"
                    aria-pressed={!!p.enabled}
                    aria-label={`${p.name}: ${p.enabled ? 'ON' : 'OFF'}`}
                    onClick={() => handleToggle(k, p.enabled, p.value)}
                    disabled={!isOperator || saving[k]}
                    data-testid={`limit-toggle-${k}`}
                  >
                    {p.enabled ? 'ON' : 'OFF'}
                  </button>
                </td>
                <td>
                  <div className="tq-limit-value">
                    <input
                      type="number"
                      step={p.unit === 'A' || p.unit === 'V' ? '0.1' : '1'}
                      min={p.min}
                      max={p.max}
                      defaultValue={p.value}
                      key={`${k}-${p.value}-${rejected}`}
                      onBlur={(e) => handleValueChange(k, e.target.value, p.enabled)}
                      onKeyDown={(e) => { if (e.key === 'Enter') e.currentTarget.blur(); }}
                      disabled={!isOperator || saving[k] || !p.enabled}
                      aria-label={`${p.name} value${p.unit ? ` (${p.unit})` : ''}`}
                      data-testid={`limit-input-${k}`}
                    />
                    <span className="tq-small tq-muted">{p.unit}</span>
                  </div>
                </td>
                <td className="tq-num tq-muted">
                  {p.min} – {p.max} {p.unit}
                </td>
                <td className="tq-num tq-muted">
                  {p.default} {p.unit}
                </td>
              </tr>
            ))}
          </tbody>
        </table>)}
      </div>

      {/* Change Log */}
      <div>
        <h4>
          <History size={15} aria-hidden="true" />
          Limits Audit Change Log
        </h4>

        <div data-testid="limits-change-log" className="tq-limit-log">
          {(!data.change_log || data.change_log.length === 0) ? (
            <p className="tq-small tq-muted">No limit changes recorded in this session.</p>
          ) : (
            <table className="tq-table">
              <thead>
                <tr>
                  <th scope="col">Time</th>
                  <th scope="col">User</th>
                  <th scope="col">Parameter</th>
                  <th scope="col">Value Change</th>
                  <th scope="col">Enabled State</th>
                </tr>
              </thead>
              <tbody>
                {data.change_log.slice().reverse().map((entry, idx) => (
                  <tr key={idx}>
                    <td>{entry.timestamp_iso ? new Date(entry.timestamp_iso).toLocaleTimeString() : '—'}</td>
                    <td>{entry.user}</td>
                    <td>{entry.param_name || entry.param}</td>
                    <td className="tq-num">{entry.old_value != null ? `${entry.old_value} → ${entry.new_value} ${entry.unit}` : 'Reset'}</td>
                    <td>{entry.old_enabled != null ? `${entry.old_enabled ? 'ON' : 'OFF'} → ${entry.new_enabled ? 'ON' : 'OFF'}` : 'Default'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </div>
    </div>
  );
}
