/** @vitest-environment jsdom */
// AIFactory#2198: the first message names the shown session; a refused one leaves no history row.
import { beforeEach, expect, it, vi } from 'vitest';
import { useProjectStore } from './project-store';
import { sendMessage, updateModelConfig, useInsightsStore } from './insights-store';

const id = '11111111-1111-4111-8111-111111111111';
const draft = { id, projectId: 'p', messages: [], createdAt: new Date(), updatedAt: new Date() };
const api = { sendInsightsMessage: vi.fn(), updateInsightsModelConfig: vi.fn() };

beforeEach(() => {
  vi.clearAllMocks();
  (window as unknown as { API: unknown }).API = api;
  useProjectStore.setState({ selectedProjectId: 'p' });
  useInsightsStore.setState({ session: draft, sessions: [], localSummaries: {} });
});

it('sends the shown session id and the model picked before the first message', async () => {
  const picked = { profileId: 'custom', provider: 'claude', model: 'opus', thinkingLevel: 'high' } as const;
  await updateModelConfig('p', id, picked);
  expect(api.updateInsightsModelConfig).not.toHaveBeenCalled();
  api.sendInsightsMessage.mockResolvedValue({ success: true });

  await sendMessage('p', 'hi', useInsightsStore.getState().session?.modelConfig);

  expect(api.sendInsightsMessage).toHaveBeenCalledWith('p', 'hi', expect.objectContaining(picked), id);
});

it('takes the row and the message back when the first send is refused', async () => {
  api.sendInsightsMessage.mockResolvedValue({ success: false, error: 'no' });

  await expect(sendMessage('p', 'hi')).resolves.toBe(false);

  const state = useInsightsStore.getState();
  expect(state.sessions).toEqual([]);
  expect(state.localSummaries).toEqual({});
  expect(state.session?.messages).toEqual([]);
});
