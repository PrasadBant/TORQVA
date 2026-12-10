// Pure helpers of the Firmware Manager page. Every state, percentage and result shown comes from a backend job record; nothing here advances a stage by itself.

export const TERMINAL_JOB = new Set(['DONE', 'FAILED', 'CANCELLED', 'INTERRUPTED', 'EXPIRED', 'ROLLED_BACK', 'VERIFICATION_PENDING', 'BUILT']);
export const isTerminal = (job) => !!job && TERMINAL_JOB.has(job.state);
const FAIL_STATES = new Set(['FAILED', 'CANCELLED', 'INTERRUPTED', 'EXPIRED', 'ROLLED_BACK']);

// The operator-facing stages of each operation and the backend stage names that belong to each one.
const OTA_STEPS = [
  ['verify', 'Verifying', ['QUEUED', 'WAITING', 'VERIFYING']], ['transfer', 'Transferring', ['TRANSFERRING']], ['install', 'Installing', ['INSTALLING']],
  ['restart', 'Restarting', ['RESTARTING']], ['validate', 'Validating', ['VALIDATING']],
];
const STEPS = {
  flash: OTA_STEPS,
  build_flash: [
    ['save', 'Saving', ['QUEUED', 'SAVING']], ['compile', 'Compiling', ['COMPILING']], ['sign', 'Signing', ['SIGNING']], ['verify', 'Verifying', ['VERIFYING', 'WAITING']],
    ['transfer', 'Transferring', ['TRANSFERRING', 'INSTALLING']], ['restart', 'Restarting', ['RESTARTING']], ['validate', 'Validating', ['VALIDATING']],
  ],
  build: [
    ['save', 'Saving', ['QUEUED', 'SAVING']], ['compile', 'Compiling', ['COMPILING']], ['sign', 'Signing', ['SIGNING']], ['verify', 'Verifying', ['VERIFYING']],
  ],
  restore: [
    ['prepare', 'Preparing', ['QUEUED', 'WAITING', 'VERIFYING']], ['restore', 'Restoring', ['RESTORING', 'TRANSFERRING', 'INSTALLING']],
    ['restart', 'Restarting', ['RESTARTING']], ['validate', 'Validating', ['VALIDATING']],
  ],
};

export const stepDefs = (kind) => STEPS[kind] || OTA_STEPS;

/**
 * Step states of a job, from its recorded stage timeline. A step is "done" only when the job reported it; a step the job went past without reporting is
 * "skipped" (never drawn as done). The step the job stopped in is failed / waiting / active according to the job's own state.
 */
export function jobSteps(job) {
  const defs = stepDefs(job?.kind);
  if (!job) return defs.map(([key, label]) => ({ key, label, state: 'pending' }));
  const idxOf = (name) => defs.findIndex(([, , names]) => names.includes(name));
  const seen = new Set();
  let cur = -1;
  for (const s of job.stages || []) {
    if (TERMINAL_JOB.has(s.state)) continue;
    const i = idxOf(s.state);
    if (i >= 0) { seen.add(i); cur = i; }
  }
  const st = job.state;
  const onTerminal = TERMINAL_JOB.has(st);
  if (cur < 0 && !onTerminal) cur = Math.max(0, idxOf(st));
  const last = defs.length - 1;
  if (st === 'DONE' || (st === 'BUILT' && job.kind === 'build')) {
    return defs.map(([key, label], i) => ({ key, label, state: seen.has(i) || i >= cur ? 'done' : 'skipped', sub: i === last && st === 'DONE' ? 'verified' : undefined }));
  }
  return defs.map(([key, label], i) => {
    let state = 'pending';
    let sub;
    if (i < cur) state = seen.has(i) ? 'done' : 'skipped';
    else if (i === cur) {
      if (FAIL_STATES.has(st)) state = 'failed';
      else if (st === 'VERIFICATION_PENDING' || st === 'WAITING') state = 'waiting';
      else state = 'active';
      if (job.progress != null && state === 'active' && label === 'Transferring') sub = `${Math.round(job.progress)}%`;
    }
    if (i === cur && st === 'WAITING') sub = 'waiting for the board';
    if (i === cur && st === 'VERIFICATION_PENDING') sub = 'not yet reported';
    return { key, label, state, sub };
  });
}

export const JOB_TITLE = { flash: 'Firmware update', build_flash: 'Build & Flash', restore: 'Restore', build: 'Build' };

/** The one-line outcome of a job, only from its terminal state: [tone, title, text]. */
export function jobOutcome(job) {
  if (!job || !isTerminal(job)) return null;
  const v = job.version ? ` ${job.version}` : '';
  const res = job.result || {};
  switch (job.state) {
    case 'DONE': return ['ok', `Version${v} installed and verified`, res.identity ? `The board reconnected, proved its identity and an authenticated session, and reports version${v}.${res.previous ? ` Previous: ${res.previous}.` : ''}` : job.detail];
    case 'BUILT': return job.kind === 'build' ? ['ok', `Build finished${v}`, job.detail] : null;
    case 'ROLLED_BACK': return ['warn', 'Rolled back', job.detail || 'The new image did not pass its first-boot checks; the previous firmware is running again.'];
    case 'VERIFICATION_PENDING': return ['warn', 'Verification pending', job.detail];
    case 'EXPIRED': return ['warn', 'Request expired: nothing was changed', job.detail];
    case 'CANCELLED': return ['warn', 'Cancelled', job.detail];
    case 'INTERRUPTED': return ['warn', 'Interrupted', job.detail || 'The backend stopped while this was running; its state was not recorded as finished.'];
    default: return ['crit', `${JOB_TITLE[job.kind] || 'Operation'} failed`, job.error || job.detail];
  }
}

export const kb = (n) => (n == null ? '—' : n >= 1048576 ? `${(n / 1048576).toFixed(2)} MB` : `${(n / 1024).toFixed(1)} KB`);
export const when = (s) => (s ? new Date(s * 1000).toLocaleString() : '—');
export const short = (h, n = 12) => (h ? String(h).slice(0, n) : '—');
export const dur = (s) => (s == null ? '—' : s >= 60 ? `${Math.floor(s / 60)} min ${Math.round(s % 60)} s` : `${Math.round(s)} s`);

/** Release status (History tab) -> [tone, label]. */
export const RELEASE_STATUS = {
  INSTALLED: ['ok', 'Installed'], PREVIOUS: ['info', 'Previous'], FAILED: ['crit', 'Failed'], ROLLED_BACK: ['warn', 'Rolled back'], VERIFICATION_PENDING: ['warn', 'Verification pending'],
  BUILT: ['info', 'Compiled, not deployed'], BUILT_NOT_DEPLOYABLE: ['off', 'Compiled, not deployable'], UPLOADED: ['info', 'Uploaded, not deployed'], UPLOADED_NOT_DEPLOYABLE: ['off', 'Uploaded, not deployable'],
};
export const RESULT_LABEL = {
  INSTALLED_VERIFIED: 'Installed and verified', FAILED: 'Failed', REFUSED: 'Refused', EXPIRED: 'Expired', CANCELLED: 'Cancelled', INTERRUPTED: 'Interrupted', ROLLED_BACK: 'Rolled back',
  VERIFICATION_PENDING: 'Verification pending',
};
/** The backend folds several different outcomes into the release status FAILED; the attempt's own result says which one it really was. */
const ATTEMPT_STATUS = {
  INTERRUPTED: ['warn', 'Interrupted', 'The backend stopped while this was running, so its outcome was never recorded. It is settled automatically if the board later reports this version.'],
  EXPIRED: ['warn', 'Expired', 'The request expired before it started; nothing was changed on the board.'],
  CANCELLED: ['off', 'Cancelled', 'The request was cancelled; nothing was changed on the board.'],
  REFUSED: ['crit', 'Refused', 'The deployment was refused before anything was sent to the board.'],
};
/** [tone, label, explanation] of a History row: the truthful state, not the backend's FAILED bucket. */
export function releaseStatus(row) {
  if (row?.status === 'FAILED' && ATTEMPT_STATUS[row.last_result]) return ATTEMPT_STATUS[row.last_result];
  const [tone, label] = RELEASE_STATUS[row?.status] || ['off', row?.status || 'Unknown'];
  return [tone, label, ''];
}

/** Backend error codes in plain words: [title, what it means and what to do]. */
export const ERROR_WORDS = {
  INCOMPLETE_TRANSFER: ['The text did not arrive complete', 'The size, line count or checksum of what the backend received differs from what the editor sent, so nothing was saved. Your draft is untouched in the editor: press Save again.'],
  LARGE_SHRINK: ['This save would remove most of a file', 'The new text is much smaller than the stored file. If the deletion is intended, confirm it; otherwise use Undo or reload the file.'],
  STALE_REVISION: ['The workspace changed since you opened it', 'Another save (perhaps in another browser tab) came first. Reload the workspace and review your draft before saving again.'],
  READ_ONLY: ['This file is read-only', 'Only files under src/, include/ and lib/ are part of the device build and can be edited. Build files and generated files cannot be changed here.'],
  BINARY_CONTENT: ['This is not a source text file', 'The content contains binary data (a NUL byte). Only C and C++ source text can be saved or imported.'],
  DUPLICATE_VERSION: ['That firmware version already exists', 'Released versions are immutable. Change the source or the version, then build again.'],
  BUSY: ['Another firmware operation is running', 'Only one build, flash or restore runs at a time. Wait for it to finish, or cancel it, then try again.'],
  WORKSPACE_MISMATCH: ['The build workspace did not match your saved source', 'The files written for the compiler differ from the text that was saved, so the build stopped before compiling anything. Save again and rebuild.'],
  RELEASE_MISMATCH: ['The release does not match its recorded build', 'The image differs from what was recorded for this release, so it was not deployed. Build again, or pick another release.'],
  NOT_DEPLOYABLE: ['This image cannot be deployed', 'At least one validation check of the image failed (signature, size, format or compatibility). The release details list which one. Nothing was sent to the board.'],
};
const CODE_PREFIX = /^([A-Z][A-Z_]{3,}):/;
/** { code, title, text, detail } for an error object, an API error with `.code`, or a text that begins "CODE: ..."; null when the code is not one we translate. */
export function explainError(e) {
  if (!e) return null;
  const msg = String(e.message ?? e);
  const code = typeof e.code === 'string' && ERROR_WORDS[e.code] ? e.code : ERROR_WORDS[(CODE_PREFIX.exec(msg) || [])[1]] ? CODE_PREFIX.exec(msg)[1] : null;
  if (!code) return null;
  return { code, title: ERROR_WORDS[code][0], text: ERROR_WORDS[code][1], detail: msg.replace(CODE_PREFIX, '').trim() };
}

/** Build diagnostics in reading order: errors, then warnings in the operator's own code, then notes, then third-party library warnings (shown dimmed); stable within each group. */
export const diagRank = (d) => (/error/.test(d.severity) ? 0 : d.severity === 'warning' ? (d.origin === 'library' ? 3 : 1) : 2);
export const sortDiagnostics = (list = []) => list.map((d, i) => [d, i]).sort((a, b) => diagRank(a[0]) - diagRank(b[0]) || a[1] - b[1]).map(([d]) => d);

/** Open-file tabs and the explorer group files by their top-level folder. */
export function groupFiles(files) {
  const groups = new Map();
  for (const f of files) {
    const slash = f.path.indexOf('/');
    const dir = slash < 0 ? '' : f.path.slice(0, f.path.lastIndexOf('/'));
    if (!groups.has(dir)) groups.set(dir, []);
    groups.get(dir).push(f);
  }
  return [...groups.entries()].sort(([a], [b]) => (a === '' ? -1 : b === '' ? 1 : a.localeCompare(b)));
}

export const languageOf = (path) => {
  const e = (path.split('.').pop() || '').toLowerCase();
  return e === 'ini' ? 'ini' : ['c', 'h'].includes(e) ? 'c' : ['cpp', 'hpp', 'cc', 'ino'].includes(e) ? 'cpp' : 'plaintext';
};

/** Every match of `query` in `text` as { line, col, text } (1-based line and column). */
export function findAll(text, query, matchCase = false) {
  if (!query) return [];
  const out = [];
  const hay = matchCase ? text : text.toLowerCase();
  const needle = matchCase ? query : query.toLowerCase();
  const lines = hay.split('\n');
  const raw = text.split('\n');
  lines.forEach((ln, i) => {
    let at = ln.indexOf(needle);
    while (at >= 0) {
      out.push({ line: i + 1, col: at + 1, text: raw[i].trim().slice(0, 160) });
      at = ln.indexOf(needle, at + needle.length);
    }
  });
  return out;
}

export function replaceAll(text, query, replacement, matchCase = false) {
  if (!query) return { text, count: 0 };
  const esc = query.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  let count = 0;
  const out = text.replace(new RegExp(esc, matchCase ? 'g' : 'gi'), () => { count += 1; return replacement; });
  return { text: out, count };
}

/** Dependency spec as the backend accepts it: owner/name or owner/name@version. */
export const DEP_RE = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\/[A-Za-z0-9][A-Za-z0-9_.-]{0,63}(@[^\s]{1,40})?$/;
export const FLAG_RE = /^-D[A-Za-z_][A-Za-z0-9_]*(=[^\s]*)?$/;
