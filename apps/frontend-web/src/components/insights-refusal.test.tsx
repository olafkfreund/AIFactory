/** @vitest-environment jsdom */
// AIFactory#2198: what the user sees when a message is refused, and which chat Create Task reads.
import { beforeEach, expect, it, vi } from 'vitest';
import '@testing-library/jest-dom/vitest';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { Insights } from './Insights';
import { useInsightsStore } from '../stores/insights-store';
import { useProjectStore } from '../stores/project-store';
import type { InsightsChatMessage } from '../shared/types';

vi.mock('react-i18next', () => ({
  useTranslation: () => ({ t: (key: string) => key, i18n: { language: 'en' } }),
  Trans: ({ i18nKey }: { i18nKey: string }) => i18nKey,
  initReactI18next: { type: '3rdParty', init: () => {} },
}));

const chat = (n: number, messages: InsightsChatMessage[] = []) => ({
  id: `${n}1111111-1111-4111-8111-111111111111`,
  projectId: 'p',
  messages,
  createdAt: new Date(),
  updatedAt: new Date(),
});
const send = vi.fn();
const generate = vi.fn();

beforeEach(async () => {
  cleanup();
  vi.clearAllMocks();
  const other: Record<string, unknown> = {
    getInsightsSession: vi.fn().mockResolvedValue({ success: true, data: chat(1) }),
    sendInsightsMessage: send,
    generateTaskFromChat: generate,
  };
  (window as unknown as { API: unknown }).API = new Proxy(other, {
    get: (target, key: string) =>
      target[key] ?? (key.startsWith('on') ? () => () => {} : vi.fn().mockResolvedValue({ success: false })),
  });
  Element.prototype.scrollIntoView = vi.fn();
  useProjectStore.setState({ selectedProjectId: 'p' });
  useInsightsStore.setState({ session: null, sessions: [], localSummaries: {}, status: { phase: 'idle', message: '' } });
});

async function type(text: string) {
  render(<Insights projectId="p" />);
  await waitFor(() => expect(useInsightsStore.getState().session).not.toBeNull());
  const box = screen.getByRole('textbox', { name: '' });
  fireEvent.change(box, { target: { value: text } });
  fireEvent.keyDown(box, { key: 'Enter' });
  return box;
}

it('shows why the first message was refused, with the text back', async () => {
  send.mockResolvedValue({ success: false, error: 'agents are disabled here' });

  const box = await type('hi');

  expect(await screen.findByText('agents are disabled here')).toBeVisible();
  expect(box).toHaveValue('hi');
});

it('does not put refused text into the conversation switched to meanwhile', async () => {
  let answer: (result: unknown) => void = () => {};
  send.mockReturnValue(new Promise((resolve) => (answer = resolve)));
  const box = await type('for the first chat');

  act(() => {
    useInsightsStore.getState().setSession(chat(2));
    useInsightsStore.getState().setStatus({ phase: 'idle', message: '' });
  });
  await act(async () => answer({ success: false, error: 'no' }));

  expect(box).toHaveValue('');
});

it('makes the task from the conversation on screen', async () => {
  generate.mockResolvedValue({ success: true, data: { title: 't', description: 'd' } });
  render(<Insights projectId="p" />);
  await waitFor(() => expect(useInsightsStore.getState().session).not.toBeNull());
  act(() => useInsightsStore.getState().setSession(chat(2, [{ id: 'm', role: 'user', content: 'x', timestamp: new Date() }])));

  fireEvent.click(screen.getByRole('button', { name: 'common:insights.createTask.button' }));

  await waitFor(() => expect(generate).toHaveBeenCalledWith('p', undefined, chat(2).id));
});
