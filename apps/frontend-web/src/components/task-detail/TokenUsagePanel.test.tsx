/** @vitest-environment jsdom */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import en from '../../shared/i18n/locales/en/tasks.json';
import { get } from '../../lib/api-client';
import { TokenUsagePanel } from './TokenUsagePanel';

vi.mock('react-i18next', () => {
  const t = (key: string, values?: Record<string, string | number>) => {
    const message = (en.tokenUsage as Record<string, string>)[key.replace(/^tasks:tokenUsage\./, '')];
    if (!message) return `UNKNOWN:${key}`;
    return message.replace(/{{(\w+)}}/g, (_, name: string) => String(values?.[name] ?? ''));
  };
  return { useTranslation: () => ({ t }) };
});

vi.mock('../../lib/api-client', () => ({ get: vi.fn() }));

// The #2234 incident: 1.98M cumulative tokens, 150k in the latest model call.
const measured = {
  totalTokens: 1_977_080,
  maxTokens: 200_000,
  contextTokens: 150_000,
  contextWindow: 200_000,
  pctOfWindow: 75,
  totalCostUsd: 1.13,
  categories: [
    { key: 'system_instructions', label: 'System / CLAUDE.md / AGENTS.md', color: '#6366f1', tokens: 60_000, pctOfTotal: 3.03, costUsd: 0.2 },
    { key: 'cache_reads', label: 'Cache reads (context re-read)', color: '#64748b', tokens: 1_916_000, pctOfTotal: 96.91, costUsd: 0.9 },
    { key: 'thinking_and_output', label: 'Thinking + assistant output', color: '#a855f7', tokens: 1_000, pctOfTotal: 0.05, costUsd: 0.03 },
  ],
};

async function renderPanel(data: object) {
  vi.mocked(get).mockResolvedValue({ success: true, data });
  const view = render(<TokenUsagePanel taskId="t1" />);
  await screen.findByText('1.98M');
  return view;
}

beforeEach(() => { vi.mocked(get).mockReset(); });

describe('TokenUsagePanel', () => {
  it('shows the latest model call against its window, never the cumulative total', async () => {
    const { container } = await renderPanel(measured);
    expect(screen.getByTestId('context-line')).toHaveTextContent('Context: 150.0k / 200.0k (75%)');
    const bar = screen.getByTestId('context-bar');
    expect((bar.firstElementChild as HTMLElement).style.width).toBe('75%');
    expect(screen.getByText('Cache reads (context re-read)')).toBeInTheDocument();
    expect(container.textContent).not.toContain('988');
    expect(container.textContent).not.toContain('100%');
  });

  it('hides the context line and bar when the share was not measured', async () => {
    await renderPanel({ ...measured, pctOfWindow: null, contextTokens: null });
    expect(screen.queryByTestId('context-line')).not.toBeInTheDocument();
    expect(screen.queryByTestId('context-bar')).not.toBeInTheDocument();
    expect(screen.getByText('1.98M')).toBeInTheDocument();
    expect(screen.getByText('$1.13')).toBeInTheDocument();
  });

  it('does not show a cumulative pctOfWindow from a backend before #2234', async () => {
    const { contextTokens: _tokens, contextWindow: _window, ...legacy } = measured;
    await renderPanel({ ...legacy, pctOfWindow: 988.05 });
    expect(screen.queryByTestId('context-line')).not.toBeInTheDocument();
    expect(screen.queryByTestId('context-bar')).not.toBeInTheDocument();
  });
});
