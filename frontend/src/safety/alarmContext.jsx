import React, { createContext, useContext, useEffect, useRef, useState, useCallback } from 'react';
import { AlertTriangle, Bell, BellOff, Volume2, VolumeX, ShieldAlert } from 'lucide-react';

export const AlarmContext = createContext(null);

export function useAlarmContext() {
  const ctx = useContext(AlarmContext);
  if (!ctx) {
    // Return safe fallback if not wrapped
    return {
      threshold: 3150,
      critThreshold: 3600,
      clearThreshold: 3050,
      active: false,
      hallInvalid: false,
      muted: false,
      muteRemaining: 0,
      mute: () => {},
      unmute: () => {},
      setThreshold: () => {},
      evaluate: () => {},
    };
  }
  return ctx;
}

export function AlarmProvider({ children }) {
  const [threshold, setThresholdState] = useState(3150);
  const critThreshold = 3600;
  const [active, setActive] = useState(false);
  const [hallInvalid, setHallInvalid] = useState(false);
  const [muted, setMuted] = useState(false);
  const [muteRemaining, setMuteRemaining] = useState(0);

  const muteTimerRef = useRef(null);
  const muteIntervalRef = useRef(null);

  const clearThreshold = Math.max(0, threshold - 100);

  const mute = useCallback((seconds = 10) => {
    setMuted(true);
    setMuteRemaining(seconds);

    if (muteTimerRef.current) clearTimeout(muteTimerRef.current);
    if (muteIntervalRef.current) clearInterval(muteIntervalRef.current);

    muteIntervalRef.current = setInterval(() => {
      setMuteRemaining((r) => {
        if (r <= 1) {
          clearInterval(muteIntervalRef.current);
          muteIntervalRef.current = null;
          return 0;
        }
        return r - 1;
      });
    }, 1000);

    muteTimerRef.current = setTimeout(() => {
      setMuted(false);
      setMuteRemaining(0);
      if (muteIntervalRef.current) {
        clearInterval(muteIntervalRef.current);
        muteIntervalRef.current = null;
      }
    }, seconds * 1000);
  }, []);

  const unmute = useCallback(() => {
    setMuted(false);
    setMuteRemaining(0);
    if (muteTimerRef.current) {
      clearTimeout(muteTimerRef.current);
      muteTimerRef.current = null;
    }
    if (muteIntervalRef.current) {
      clearInterval(muteIntervalRef.current);
      muteIntervalRef.current = null;
    }
  }, []);

  useEffect(() => {
    return () => {
      if (muteTimerRef.current) clearTimeout(muteTimerRef.current);
      if (muteIntervalRef.current) clearInterval(muteIntervalRef.current);
    };
  }, []);

  const evaluate = useCallback((params) => {
    const { rpm, isRunning, valid } = params || {};

    if (!isRunning) {
      setActive(false);
      setHallInvalid(false);
      return;
    }

    // Hall Invalid check: running but sensor sample is missing, null or explicitly invalid
    const isRpmValid = valid !== false && rpm !== null && rpm !== undefined && Number.isFinite(Number(rpm));
    if (!isRpmValid) {
      setHallInvalid(true);
      setActive(false);
      return;
    }

    setHallInvalid(false);
    const speed = Number(rpm);

    setActive((prevActive) => {
      if (speed >= threshold) {
        return true;
      }
      if (speed < clearThreshold) {
        return false;
      }
      return prevActive; // Hysteresis zone (between clearThreshold and threshold)
    });
  }, [threshold, clearThreshold]);

  const setThreshold = (val) => {
    const num = Math.max(100, Math.min(20000, Number(val) || 3150));
    setThresholdState(num);
  };

  const value = {
    threshold,
    critThreshold,
    clearThreshold,
    active,
    hallInvalid,
    muted,
    muteRemaining,
    mute,
    unmute,
    setThreshold,
    evaluate,
  };

  return <AlarmContext.Provider value={value}>{children}</AlarmContext.Provider>;
}

/** Shared advisory overspeed banner (warning from 3150 rpm, critical wording from 3600 rpm). It warns; it stops nothing. */
export function RpmAlarmBanner({ rpm, className = '' }) {
  const { active, hallInvalid, threshold, critThreshold = 3600, clearThreshold, muted, muteRemaining, mute, unmute, setThreshold } = useAlarmContext();
  // What is being typed, until it is a complete threshold: committing every keystroke would clamp "3" of "3500" to the minimum.
  const [draft, setDraft] = useState(null);

  if (!active && !hallInvalid) return null;

  if (hallInvalid) {
    return (
      <div className={`tq-callout warn tq-alarm ${className}`.trim()} role="alert" data-testid="hall-invalid-warning">
        <div className="tq-alarm-main">
          <AlertTriangle size={18} aria-hidden="true" />
          <div>
            <strong>SPEED UNAVAILABLE: </strong>
            <span>The drive is active but the Hall speed reading is invalid or missing. Speed is unknown, never zero.</span>
          </div>
        </div>
      </div>
    );
  }

  const isCrit = rpm != null && Number.isFinite(Number(rpm)) && Number(rpm) >= critThreshold;

  return (
    <div className={`tq-callout ${isCrit ? 'crit' : 'warn'} tq-alarm ${className}`.trim()} role="alert" data-testid="rpm-alarm-banner">
      <div className="tq-alarm-main">
        {isCrit ? <ShieldAlert size={18} aria-hidden="true" /> : <AlertTriangle size={18} aria-hidden="true" />}
        <div>
          <strong>{isCrit ? 'CRITICAL OVERSPEED WARNING: ' : 'SPEED ADVISORY WARNING: '}</strong>
          <span>
            Measured speed {rpm != null ? `${Math.round(rpm)} rpm` : ''} {isCrit ? `reached the critical level (${critThreshold} rpm)` : `exceeded advisory threshold (${threshold} rpm)`}. Clears &lt; {clearThreshold} rpm (hysteresis).
          </span>
          <span className="tq-small tq-muted" style={{ display: 'block' }}>
            {isCrit ? 'Warning only: nothing stops the motor automatically. Use STOP.' : 'Advisory warning only: it does not cut motor power.'}
          </span>
        </div>
      </div>

      <div className="tq-alarm-controls">
        <button
          type="button"
          className="tq-btn tq-sm"
          onClick={() => (muted ? unmute() : mute(10))}
          data-testid="alarm-mute-btn"
          aria-pressed={muted}
          title={muted ? 'Alarm muted (expires automatically)' : 'Mute alarm for 10 seconds'}
        >
          {muted ? <BellOff size={14} aria-hidden="true" /> : <Bell size={14} aria-hidden="true" />}
          <span>{muted ? `Muted (${muteRemaining}s)` : 'Mute (10s)'}</span>
        </button>

        <label>
          Warn at
          <input
            type="number"
            min="1000"
            max="20000"
            step="100"
            value={draft ?? threshold}
            onChange={(e) => {
              const v = e.target.value;
              setDraft(v);
              if (Number(v) >= 1000 && Number(v) <= 20000) setThreshold(v);
            }}
            onBlur={() => setDraft(null)}
            data-testid="alarm-threshold-input"
          />
          rpm
        </label>
      </div>
    </div>
  );
}
