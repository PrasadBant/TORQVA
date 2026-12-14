import { describe, it, expect, vi, afterEach } from 'vitest';
import { downloadSessionReport } from '../pages/workflow/coordinator.jsx';

// The session report must be saved as an .html file, never opened as a raw page in a new tab.
describe('downloadSessionReport', () => {
  afterEach(() => { vi.restoreAllMocks(); });
  it('saves the HTML as a named file and does not open a window', async () => {
    sessionStorage.setItem('torqva.token', 't');
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, status: 200, text: async () => '<html>report</html>' })));
    URL.createObjectURL = vi.fn(() => 'blob:x'); URL.revokeObjectURL = vi.fn();
    const open = vi.spyOn(window, 'open').mockImplementation(() => null);
    const names = []; vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function () { names.push(this.download); });
    await downloadSessionReport('S 1');
    expect(names).toEqual(['torqva-session-report-S 1.html']);
    expect(open).not.toHaveBeenCalled();
  });
  it('raises an honest error when the report is unavailable', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: false, status: 500 })));
    await expect(downloadSessionReport('S1')).rejects.toThrow(/not available \(HTTP 500\)/);
  });
});
