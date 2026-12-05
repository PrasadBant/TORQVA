// Output guard for the review scripts: evidence that was already captured is never overwritten by a re-run.
//
//   const out = evidenceDir(path.resolve('..', 'docs', 'reports', 'x', 'screenshots', phase));   // a directory (created)
//   await page.screenshot({ path: evidenceFile(path.join(out, name)) });                          // each file written
//
// evidenceDir creates the folder. evidenceFile is the guard: it is applied to every file a script writes, and a path that already exists stops the script (exit 2) instead of
// overwriting it, so a re-run with different parameters adds files and a repeat of the same run is refused. To regenerate on purpose use a new folder or phase name or, only
// for throw-away output, set EVIDENCE_OVERWRITE=1.
import fs from 'node:fs';
import path from 'node:path';

const allowed = () => process.env.EVIDENCE_OVERWRITE === '1';

export function evidenceDir(dir) {
  fs.mkdirSync(dir, { recursive: true });                       // a folder may be filled by several runs (one per theme, size or mode); the guard is per file
  return dir;
}

export function evidenceFile(file) {
  if (fs.existsSync(file) && !allowed()) {
    console.error(`REFUSED: ${file} already exists and would be overwritten.\nUse a new file name, or set EVIDENCE_OVERWRITE=1 for a deliberate regeneration.`);
    process.exit(2);
  }
  fs.mkdirSync(path.dirname(file), { recursive: true });
  return file;
}
