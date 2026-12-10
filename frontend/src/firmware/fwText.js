// What "the same source text" means in the Code Editor. It mirrors the backend (source_integrity.py): the identity of a text is (bytes, lines, sha256) of its
// LF-normalised UTF-8 form, a leading byte order mark is not part of the text, and lines = number of LF characters + 1.
import { digestHex, sha256Hex } from './fwHash.js';

export const MAX_FILE_BYTES = 512 * 1024;
export const SOURCE_EXTS = ['.c', '.cpp', '.h', '.hpp'];
export const EDIT_ROOTS = ['src', 'include', 'lib'];
const BOM = '﻿';

/** CRLF and a lone CR become LF; idempotent. */
export const normalizeEol = (text) => String(text).replace(/\r\n?/g, '\n');
export const stripBom = (text) => (text.startsWith(BOM) ? text.slice(1) : text);
/** The stored form of a text (what Monaco shows and what the backend keeps). */
export const canonical = (text) => normalizeEol(stripBom(String(text ?? '')));

const encoder = new TextEncoder();
export const byteLength = (text) => encoder.encode(text).length;
export const lineCount = (text) => { let n = 1; for (let i = text.indexOf('\n'); i >= 0; i = text.indexOf('\n', i + 1)) n += 1; return n; };

/** { bytes, lines } of the canonical text (cheap: no hash). */
export const sizeOf = (text) => { const t = canonical(text); return { bytes: byteLength(t), lines: lineCount(t) }; };
/** { bytes, lines, sha256 } of the canonical text, synchronous (pure-JS SHA-256). */
export const identityOf = (text) => { const t = canonical(text); return { bytes: byteLength(t), lines: lineCount(t), sha256: sha256Hex(t) }; };
/** The same tuple, hashed with crypto.subtle when the page has it. */
export async function identityOfAsync(text) { const t = canonical(text); return { bytes: byteLength(t), lines: lineCount(t), sha256: await digestHex(t) }; }

/**
 * Compare what the editor sent with the backend's `stored` echo. `sent` = { path: { bytes, lines, sha256 } }. Returns the problems in plain words ([] when every file was
 * stored exactly as sent). A file the reply neither echoes nor lists as changed was not written (the backend found it identical), so there is nothing to compare.
 */
export function checkEcho(sent, out) {
  const problems = [];
  const changed = Array.isArray(out?.changed) ? new Set(out.changed) : null;
  for (const [p, want] of Object.entries(sent)) {
    const got = out?.stored?.[p];
    if (!got) { if (!changed || changed.has(p)) problems.push(`The backend did not confirm what it stored for ${p}. The drafts were kept: save again.`); continue; }
    if (got.bytes !== want.bytes) problems.push(`The backend stored ${p} with ${got.bytes} bytes, not the ${want.bytes} the editor holds. The drafts were kept: save again.`);
    else if (got.lines != null && got.lines !== want.lines) problems.push(`The backend stored ${p} with ${got.lines} lines, not the ${want.lines} the editor holds. The drafts were kept: save again.`);
    else if (got.sha256 && got.sha256 !== want.sha256) problems.push(`The backend stored ${p} with a different content hash (${String(got.sha256).slice(0, 12)}) than the editor holds (${want.sha256.slice(0, 12)}). The drafts were kept: save again.`);
  }
  return problems;
}

export const extOf =(path) => { const i = path.lastIndexOf('.'); return i < 0 ? '' : path.slice(i).toLowerCase(); };

/** Why a path cannot be created or imported into, in the backend's words; '' when it can. */
export function pathProblem(raw) {
  const p = String(raw || '').trim();
  if (!p) return 'enter a file path such as src/new_file.cpp';
  if (p.startsWith('/') || p.includes('\\') || p.split('/').some((s) => s === '..' || s === '.' || s === '')) return `${p} is not a valid project path (a relative path with forward slashes, no '..')`;
  if (!EDIT_ROOTS.includes(p.split('/')[0]) || !p.includes('/')) return `${p} is not editable (only src/, include/ and lib/ are part of the device build)`;
  if (!SOURCE_EXTS.includes(extOf(p))) return `${p}: only .c, .cpp, .h and .hpp source files can be edited`;
  return '';
}

/** Check text that is about to be imported. Returns { text } (BOM removed, LF line ends) or { error } in plain words. */
export function checkImportText(name, rawText, byteSize) {
  if (!SOURCE_EXTS.includes(extOf(name))) return { error: `${name}: only .c, .cpp, .h and .hpp source files can be imported` };
  if (byteSize > MAX_FILE_BYTES) return { error: `${name} is ${Math.round(byteSize / 1024)} KiB; the largest source file the workspace accepts is ${MAX_FILE_BYTES / 1024} KiB` };
  if (rawText.includes('\u0000')) return { error: `${name} contains NUL bytes: it is a binary file, not source text` };
  if (rawText.includes('�')) return { error: `${name} is not valid UTF-8 text (it contains bytes that are not characters); save it as UTF-8 and import again` };
  const text = canonical(rawText);
  if (byteLength(text) > MAX_FILE_BYTES) return { error: `${name} is larger than ${MAX_FILE_BYTES / 1024} KiB` };
  return { text };
}
