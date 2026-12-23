// @vitest-environment jsdom
import { describe, it, expect, vi, afterEach } from 'vitest';
import { visibleInterval } from '../shared/visiblePoll.js';

afterEach(() => { vi.useRealTimers(); vi.restoreAllMocks(); });

describe('polling that pauses while the tab is hidden', () => {
  it('does not read while hidden, reads once when shown again, and stops on cleanup', () => {
    vi.useFakeTimers();
    const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(false);
    const fn = vi.fn();
    const stop = visibleInterval(fn, 1000);
    vi.advanceTimersByTime(2000);
    expect(fn).toHaveBeenCalledTimes(2);
    hidden.mockReturnValue(true);
    document.dispatchEvent(new Event('visibilitychange'));
    vi.advanceTimersByTime(5000);
    expect(fn).toHaveBeenCalledTimes(2);
    hidden.mockReturnValue(false);
    document.dispatchEvent(new Event('visibilitychange'));
    expect(fn).toHaveBeenCalledTimes(3);
    stop();
    document.dispatchEvent(new Event('visibilitychange'));
    vi.advanceTimersByTime(5000);
    expect(fn).toHaveBeenCalledTimes(3);
  });
});
