// Small shared pieces of the Simulation Engine V2 panels: the error line and the "can this page call the backend" guard.
import React from 'react';
import { AlertCircle } from 'lucide-react';
import { getToken } from '../../access/token.js';
import { simErrorText } from './simErrors.js';
import './simEngine.css';

/** True when a request can be made: a signed-in session and a fetch implementation (the panels load their own data and never block a page). */
export const canCall = () => typeof fetch === 'function' && !!getToken();

/** One error line for any simulation call (409 no simulation, 422 validation fields, 403 role). */
export function SimError({ error, what }) {
  if (!error) return null;
  return <p className="tq-error" role="alert" data-testid="sim-error"><AlertCircle size={16} aria-hidden="true" />{typeof error === 'string' ? error : simErrorText(error, { what })}</p>;
}

export const finite = (v) => typeof v === 'number' && Number.isFinite(v);
