/** @vitest-environment jsdom */
import { act, renderHook } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { useChangelog } from '../components/changelog/hooks/useChangelog';
import { webAPI } from '../lib/api-adapter';
import { generateChangelog, useChangelogStore } from '../stores/changelog-store';
import { useProjectStore } from '../stores/project-store';

// #2505: not every refused POST sends a WebSocket event, so the answer must clear the spinner.
afterEach(() => vi.unstubAllGlobals());

const commits = [{ hash: 'a', subject: 's' }] as never;

function start(status: number, body: unknown, state = {}, beforeAnswer = () => {}) {
  const fetchMock = vi.fn(async () => {
    beforeAnswer();
    return new Response(JSON.stringify(body), { status });
  });
  vi.stubGlobal('fetch', fetchMock);
  Object.assign(window, { API: webAPI });
  useProjectStore.setState({ selectedProjectId: 'p1' });
  useChangelogStore.setState({ sourceMode: 'tasks', selectedTaskIds: ['001-x'], error: null, ...state });
  generateChangelog('p1');
  return fetchMock;
}

// Lets the answer reach the store when there is no state change to wait for.
const settle = () => new Promise((resolve) => setTimeout(resolve, 20));

describe('generateChangelog answers', () => {
  it.each([
    ['tasks', 409, { success: false, error: 'Generation already in progress' }, 'Generation already in progress', {}],
    ['git-history', 403, { detail: 'Member role required' }, 'Member role required',
      { previewCommits: commits }],
    ['branch-diff', 403, { detail: 'Member role required' }, 'Member role required',
      { previewCommits: commits, baseBranch: 'main', compareBranch: 'dev' }],
  ])('%s: a refusal (%i) stops the spinner and shows the reason', async (sourceMode, status, body, text, extra) => {
    start(status, body, { sourceMode, ...extra });

    await vi.waitFor(() => expect(useChangelogStore.getState().isGenerating).toBe(false));
    expect(useChangelogStore.getState().error).toBe(text);
    expect(useChangelogStore.getState().generationProgress).toBeNull();
  });

  it('keeps the reason a changelog:error event already showed', async () => {
    // What the useChangelog error handler does when the event beats the answer.
    const fetchMock = start(409, { success: false, error: 'Failed to start generation' }, {}, () =>
      useChangelogStore.setState({ isGenerating: false, error: 'Changelog runner not found' }));

    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalled());
    await settle();
    expect(useChangelogStore.getState().error).toBe('Changelog runner not found');
  });

  it('does not show the reason on another project', async () => {
    start(403, { detail: 'Member role required' }, {}, () =>
      useProjectStore.setState({ selectedProjectId: 'p2' }));

    await vi.waitFor(() => expect(useChangelogStore.getState().isGenerating).toBe(false));
    expect(useChangelogStore.getState().error).toBeNull();
  });

  it('a late refusal does not stop a newer run', async () => {
    let refuse: (answer: Response) => void = () => {};
    vi.stubGlobal('fetch', vi.fn()
      .mockImplementationOnce(() => new Promise<Response>((resolve) => { refuse = resolve; }))
      .mockImplementation(async () => new Response('{"success":true}')));
    Object.assign(window, { API: webAPI });
    useProjectStore.setState({ selectedProjectId: 'p1' });
    useChangelogStore.setState({ sourceMode: 'tasks', selectedTaskIds: ['001-x'], error: null });
    generateChangelog('p1');

    // The changelog:error event stops the first run before its answer arrives.
    useChangelogStore.setState({ isGenerating: false });
    useProjectStore.setState({ selectedProjectId: 'p2' });
    generateChangelog('p2');
    refuse(new Response('{"detail":"Member role required"}', { status: 403 }));
    await settle();

    expect(useChangelogStore.getState().isGenerating).toBe(true);
    expect(useChangelogStore.getState().generationProgress).not.toBeNull();
    expect(useChangelogStore.getState().error).toBeNull();
  });

  it('keeps generating when the request is accepted', async () => {
    const fetchMock = start(200, { success: true });

    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalled());
    await settle();
    expect(useChangelogStore.getState().isGenerating).toBe(true);
    expect(useChangelogStore.getState().error).toBeNull();
  });
});

it('clears an earlier error when a result arrives', () => {
  let complete: (projectId: string, result: unknown) => void = () => {};
  // Every other API call fails; event subscriptions return a no-op cleanup.
  const api = new Proxy({}, {
    get: (_, name: string) =>
      name === 'onChangelogGenerationComplete'
        ? (callback: typeof complete) => { complete = callback; return () => {}; }
        : name.startsWith('on') ? () => () => {} : async () => ({ success: false }),
  });
  Object.assign(window, { API: api });
  useProjectStore.setState({ selectedProjectId: 'p1' });
  const { unmount } = renderHook(() => useChangelog());
  // Set after mount: loading the project's data clears the error itself.
  useChangelogStore.setState({ error: 'Generation already in progress' });

  act(() => complete('p1', { success: true, changelog: '# 1.0.0' }));

  expect(useChangelogStore.getState().error).toBeNull();
  unmount();
});
