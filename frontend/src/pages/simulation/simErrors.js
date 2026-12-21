// Plain-language text for a refused simulation request. The backend decides every request; this only says why, in words an operator can act on.
//   409  there is no simulation loaded (or the clock cannot do that now)
//   422  validation: FastAPI sends a list of {loc, msg}; each field is listed
//   403  the signed-in role may not do this
//   401  handled by the shell (it ends the sign-in)

const fieldName = (loc) => (Array.isArray(loc) ? loc.filter((x) => x !== 'body' && x !== 'query').join('.') : String(loc || ''));

/** The 422 detail as readable lines ("faults.0.severity: must be at most 1"). Accepts the structured detail or its JSON text. */
export function validationLines(detail) {
  let d = detail;
  if (typeof d === 'string') { try { d = JSON.parse(d); } catch { return [d]; } }
  if (Array.isArray(d)) return d.map((x) => (x && typeof x === 'object' ? `${fieldName(x.loc) ? `${fieldName(x.loc)}: ` : ''}${x.msg || x.message || JSON.stringify(x)}` : String(x)));
  if (d && typeof d === 'object') {
    if (Array.isArray(d.errors)) return validationLines(d.errors);
    if (typeof d.message === 'string') return [d.message];
  }
  return d == null ? [] : [String(d)];
}

/** One message for any error a simulation call can throw. */
export function simErrorText(e, { what = 'This action' } = {}) {
  if (!e) return '';
  const status = e.status;
  if (status === 409) return `No simulation is running, or it cannot do this now. Load a scenario into the live run first.${e.message && !/^HTTP/.test(e.message) ? ` (${e.message})` : ''}`;
  if (status === 403) return `${what} needs the operator role. Your role can view the simulation and press STOP, but not change it.`;
  if (status === 422) {
    const lines = validationLines(e.detail !== undefined ? e.detail : e.message);
    return lines.length ? `The backend rejected the values: ${lines.join('; ')}.` : 'The backend rejected the values.';
  }
  if (status === 404) return `Not found: ${e.message || 'the item no longer exists'}.`;
  return e.message || String(e);
}
