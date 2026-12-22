// Copilot UX: answer modes, Judge mode, Model Manager, reports, conversation history, table rendering. The backend is a labelled test double.
import React from 'react';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { CopilotProvider, CopilotPanel, CopilotLauncher, Answer } from '../shared/copilot/Copilot.jsx';
import { setToken } from '../access/token.js';

let calls;
const MODELS = {
  ollama: { connected: true, ollama_version: '0.40.19', reason: null },
  models: [{ name: 'llama3.2:3b', size_mb: 1926, loaded: true, vram_mb: 2276 }, { name: 'qwen3:8b', size_mb: 4968, loaded: false, vram_mb: null }],
  resources: { cpu_pct: 12, ram_used_mb: 9000, ram_total_mb: 16000, ram_available_mb: 7000, gpu_name: 'RTX 3050 Laptop', gpu_util_pct: 4, vram_used_mb: 2400, vram_total_mb: 4096, notes: [] },
  recent_runs: [], last_run: { model: 'llama3.2:3b', mode: 'balanced', first_token_s: 0.21, total_s: 1.9, tokens_per_s: 61.2, load_s: 0.05, prompt_eval_s: 0.12, prompt_tokens: 900 },
  benchmark: [{ model: 'llama3.2:3b', think: 'na', pass: 12, n: 14, hallucinations: 1, warm_total_s: { median: 1.97 }, tokens_per_s_median: 60.1 }],
  selection: { model: null, mode: 'balanced', auto: true }, config: { assignment: { fast: 'llama3.2:3b', balanced: 'llama3.2:3b', deep: 'llama3.2:3b' }, source: 'test config', notes: {} },
};
const ok = (j) => ({ ok: true, status: 200, json: async () => j, text: async () => JSON.stringify(j), body: null });

function server({ chat, refuse } = {}) {
  calls = [];
  vi.stubGlobal('fetch', vi.fn(async (url, opts = {}) => {
    const path = String(url).replace('/api/torqva', '').split('?')[0];
    calls.push({ method: opts.method || 'GET', path, body: opts.body ? JSON.parse(opts.body) : undefined });
    if (path === '/copilot/status') return ok({ available: true, model: 'llama3.2:3b' });
    if (path === '/copilot/models') return ok(MODELS);
    if (path === '/copilot/models/select') {
      const b = opts.body ? JSON.parse(opts.body) : {};
      if (refuse && b.model === refuse && !b.force) return { ok: false, status: 409, json: async () => ({ detail: { code: 'MODEL_TOO_LARGE', message: `${refuse} needs about 6.8 GB; only 3.8 GB is free, so the system would page. Suggested instead: llama3.2:3b.`, fallback: 'llama3.2:3b' } }), text: async () => '' };
      return ok({ model: b.model ?? null, mode: b.speed || 'balanced', auto: !b.model, warning: null });
    }
    if (path === '/copilot/models/action') return ok({ accepted: true });
    if (path === '/copilot/report') return ok({ title: 'Anomaly detection report', markdown: '# Anomaly detection report\n## 8. Limitations\n- Advisory only.\n| Signal | A | B |\n|---|---|---|\n| rpm | 1 | 2 |', meta: {} });
    if (path === '/copilot/chat') {
      const lines = chat || [{ type: 'meta', context: [{ key: 'page', label: 'diagnostics · simulation' }], sources: [], model: 'llama3.2:3b', route: { route: 'DIAG', routes: ['DIAG'] }, speed: 'balanced' },
        { type: 'final', text: '**Answer**\nVibration contributes most.', fallback: false, validation: { ok: true, unsupported: [], checked: 1 }, elapsed_s: 1.9 }];
      return { ok: true, status: 200, body: null, text: async () => lines.map((l) => JSON.stringify(l)).join('\n'), json: async () => ({}) };
    }
    return ok([]);
  }));
}
const open = async (page = 'diagnostics', mode = 'SIMULATION') => {
  render(<CopilotProvider mode={mode} device="simulator" page={page}><CopilotLauncher /><CopilotPanel /></CopilotProvider>);
  fireEvent.click(screen.getByTestId('copilot-launch'));
  return screen.findByTestId('copilot-panel');
};
beforeEach(() => { setToken('t'); window.sessionStorage.clear(); });
afterEach(() => { vi.unstubAllGlobals(); setToken(''); });

describe('Copilot answer modes and Judge mode', () => {
  it('sends the chosen speed and model with the question, and the page-specific suggestions are offered', async () => {
    server(); const panel = await open('predictions');
    expect(within(panel).getByRole('button', { name: 'Explain this forecast and how uncertain it is' })).toBeInTheDocument();
    fireEvent.click(within(panel).getByRole('radio', { name: 'Fast' }));
    fireEvent.change(within(panel).getByTestId('copilot-input'), { target: { value: 'Why is calibration pending?' } });
    fireEvent.click(within(panel).getByTestId('copilot-send'));
    await waitFor(() => expect(calls.some((c) => c.path === '/copilot/chat')).toBe(true));
    expect(calls.find((c) => c.path === '/copilot/chat').body).toMatchObject({ speed: 'fast', model: null, judge: false, page: 'predictions', mode: 'SIMULATION' });
  });

  it('Explain for a judge asks with judge=true and shows the path and timing badges', async () => {
    server(); const panel = await open('diagnostics');
    fireEvent.click(within(panel).getByTestId('copilot-judge'));
    await waitFor(() => expect(calls.some((c) => c.path === '/copilot/chat')).toBe(true));
    expect(calls.find((c) => c.path === '/copilot/chat').body).toMatchObject({ judge: true, question: 'Explain this page for a judge' });
    expect(await within(panel).findByTestId('copilot-answer')).toHaveTextContent('Vibration contributes most');
    expect(within(panel).getByTitle('Time to produce this answer')).toHaveTextContent('1.9 s');
  });

  it('shows a deterministic answer path (command advisory) and offers regenerate on the last answer only', async () => {
    server({ chat: [{ type: 'meta', context: [], sources: [], model: null, route: { route: 'COMMAND', routes: ['COMMAND'] } },
      { type: 'final', text: 'I cannot operate the motor.', fallback: false, fast_path: 'command_advisory', timing_ms: { total: 3.2 }, validation: { ok: true, unsupported: [], checked: 0 } }] });
    const panel = await open();
    fireEvent.change(within(panel).getByTestId('copilot-input'), { target: { value: 'Stop the motor' } });
    fireEvent.click(within(panel).getByTestId('copilot-send'));
    expect(await within(panel).findByText('advisory only')).toBeInTheDocument();
    expect(within(panel).getByText('3 ms')).toBeInTheDocument();
    expect(within(panel).getByRole('button', { name: 'Regenerate response' })).toBeInTheDocument();
  });
});

describe('Model Manager', () => {
  it('lists installed models with real status and readings, and unavailable values are labelled unavailable', async () => {
    server(); const panel = await open();
    fireEvent.click(within(panel).getByTestId('copilot-models-toggle'));
    const mm = await within(panel).findByTestId('copilot-models');
    expect(await within(mm).findByText(/Ollama connected · v0.40.19/)).toBeInTheDocument();
    expect(within(mm).getByText('Loaded')).toBeInTheDocument();
    expect(within(mm).getByText('Unloaded')).toBeInTheDocument();
    expect(mm).toHaveTextContent('RTX 3050 Laptop');
    expect(mm).toHaveTextContent('61.2 tokens/s');
    expect(mm).toHaveTextContent('12/14 · 1 ungrounded');
    expect(mm).toHaveTextContent('never depend on them');
  });

  it('choosing a mode and a model persists through the API; warm-up calls the action endpoint', async () => {
    server(); const panel = await open();
    fireEvent.click(within(panel).getByTestId('copilot-models-toggle'));
    const mm = await within(panel).findByTestId('copilot-models');
    await within(mm).findByText('Loaded');
    fireEvent.click(within(mm).getByRole('radio', { name: /Deep Analysis/ }));
    fireEvent.change(within(mm).getByLabelText('Model selection'), { target: { value: 'qwen3:8b' } });
    fireEvent.click(within(mm).getByRole('button', { name: 'Warm up qwen3:8b' }));
    await waitFor(() => expect(calls.some((c) => c.path === '/copilot/models/action')).toBe(true));
    expect(calls.filter((c) => c.path === '/copilot/models/select').map((c) => c.body)).toEqual(expect.arrayContaining([{ speed: 'deep' }, { model: 'qwen3:8b', force: false }]));
    expect(calls.find((c) => c.path === '/copilot/models/action').body).toEqual({ model: 'qwen3:8b', action: 'warm' });
  });
});

describe('Model fit', () => {
  it('refuses a model that would not fit in memory, explains why and applies it only after Use anyway', async () => {
    server({ refuse: 'qwen3:8b' }); const panel = await open();
    fireEvent.click(within(panel).getByTestId('copilot-models-toggle'));
    const mm = await within(panel).findByTestId('copilot-models');
    await within(mm).findByText('Loaded');
    fireEvent.change(within(mm).getByLabelText('Model selection'), { target: { value: 'qwen3:8b' } });
    const refused = await within(mm).findByTestId('copilot-model-refused');
    expect(refused).toHaveTextContent('only 3.8 GB is free');
    expect(within(mm).getByLabelText('Model selection')).toHaveValue('auto');              // not applied
    fireEvent.click(within(refused).getByRole('button', { name: 'Use anyway' }));
    await waitFor(() => expect(within(mm).getByLabelText('Model selection')).toHaveValue('qwen3:8b'));
    expect(calls.filter((c) => c.path === '/copilot/models/select').map((c) => c.body)).toEqual(expect.arrayContaining([{ model: 'qwen3:8b', force: true }]));
  });
});

describe('Reports, history and tables', () => {
  it('generates a report for the chosen kind in the current mode and renders its table', async () => {
    server(); const panel = await open('diagnostics', 'SIMULATION');
    fireEvent.click(within(panel).getByTestId('copilot-reports-toggle'));
    const rp = await within(panel).findByTestId('copilot-reports');
    expect(within(rp).getByLabelText('Report type')).toHaveValue('anomaly');          // the page's own report is preselected
    fireEvent.click(within(rp).getByTestId('copilot-report-generate'));
    const rep = await within(rp).findByTestId('copilot-report');
    expect(rep).toHaveTextContent('Advisory only.');
    expect(within(rep).getByRole('table')).toHaveTextContent('rpm');
    expect(calls.find((c) => c.path === '/copilot/report').body).toMatchObject({ mode: 'SIMULATION', kind: 'anomaly', format: 'markdown' });
  });

  it('a new conversation archives the current one, and history restores it', async () => {
    server(); const panel = await open();
    fireEvent.change(within(panel).getByTestId('copilot-input'), { target: { value: 'first question' } });
    fireEvent.click(within(panel).getByTestId('copilot-send'));
    await within(panel).findByTestId('copilot-answer');
    await waitFor(() => expect(within(panel).queryByTestId('copilot-stop')).toBeNull());
    fireEvent.click(within(panel).getByRole('button', { name: 'New conversation' }));
    expect(within(panel).queryByText('first question')).toBeNull();
    fireEvent.click(within(panel).getByRole('button', { name: 'Conversation history' }));
    fireEvent.click(await within(panel).findByText('first question'));
    expect(await within(panel).findByText('first question')).toBeInTheDocument();
    expect(within(panel).getByTestId('copilot-answer')).toHaveTextContent('Vibration contributes most');
  });

  it('Answer renders markdown tables as real tables and never injects HTML', () => {
    render(<Answer text={'| a | b |\n|---|---|\n| 1 | <b>x</b> |'} />);
    const t = screen.getByRole('table');
    expect(within(t).getAllByRole('columnheader')).toHaveLength(2);
    expect(t.querySelector('b')).toBeNull();
    expect(t).toHaveTextContent('<b>x</b>');
  });
});

describe('Copilot stream that ends without an answer', () => {
  it('shows an honest error with Retry instead of a blank answer', async () => {
    server({ chat: [{ type: 'meta', model: 'llama3.2:3b', context: [], sources: [] }] });
    const panel = await open('edgeai');
    fireEvent.change(within(panel).getByTestId('copilot-input'), { target: { value: 'hello' } });
    fireEvent.click(within(panel).getByTestId('copilot-send'));
    expect(await within(panel).findByText(/ended without an answer/)).toBeInTheDocument();
    expect(within(panel).getByRole('button', { name: 'Retry' })).toBeInTheDocument();
  });

  it('never shows a partial answer without a final event as a finished answer', async () => {
    server({ chat: [{ type: 'meta', model: 'llama3.2:3b', context: [], sources: [] }, { type: 'token', text: 'The motor is heal' }] });
    const panel = await open('edgeai');
    fireEvent.change(within(panel).getByTestId('copilot-input'), { target: { value: 'hello' } });
    fireEvent.click(within(panel).getByTestId('copilot-send'));
    expect(await within(panel).findByText(/cut off before it was complete/)).toBeInTheDocument();
    expect(within(panel).queryByText('The motor is heal')).toBeNull();
    expect(within(panel).getByRole('button', { name: 'Retry' })).toBeInTheDocument();
  });
});
