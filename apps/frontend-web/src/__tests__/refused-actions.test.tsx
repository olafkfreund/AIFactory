/** @vitest-environment jsdom */
import { useState } from 'react';
import { act, fireEvent, render, renderHook, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { AutoFixButton } from '../components/github-issues/components/AutoFixButton';
import { GitHubIntegration } from '../components/settings/integrations/GitHubIntegration';
import { OpenAICompatSetupStep } from '../components/onboarding/OpenAICompatSetupStep';
import { useProjectSettings } from '../components/project-settings/hooks/useProjectSettings';
import { toast } from '../hooks/use-toast';
import { webAPI } from '../lib/api-adapter';
import { startFollowupReview, startPRReview, usePRReviewStore } from '../stores/github/pr-review-store';
import { sendMessage, stopMessage, useInsightsStore } from '../stores/insights-store';
import { updateProjectSettings, useProjectStore } from '../stores/project-store';
import { saveSettings, useSettingsStore } from '../stores/settings-store';
import type { ProjectSettings } from '../shared/types';

vi.mock('../hooks/use-toast', () => ({ toast: vi.fn(), useToast: () => ({ toast: vi.fn() }) }));

// #2512: the API client answers { success: false } instead of throwing.
const REASON = 'Member role required';
let refuse = true;

beforeEach(() => {
  refuse = true;
  vi.mocked(toast).mockClear();
  vi.stubGlobal('fetch', vi.fn((url: string) => {
    if (refuse) return Promise.resolve(new Response(JSON.stringify({ detail: REASON }), { status: 403 }));
    const data = url.includes('/env') ? { githubEnabled: false } : {};
    return Promise.resolve(new Response(JSON.stringify({ success: true, data }), { status: 200 }));
  }));
  Object.assign(window, { API: webAPI });
});
afterEach(() => vi.unstubAllGlobals());

const settle = () => act(() => new Promise<void>((resolve) => setTimeout(resolve, 20)));
const shown = () => expect(toast).toHaveBeenCalledWith(expect.objectContaining({ description: REASON }));
const project = { id: 'p1', name: 'p', path: '/p', autoBuildPath: '', settings: { mainBranch: 'main', gitToken: 'old' } };

function Host() {
  const env = useProjectSettings(project as never, false);
  const [value, setValue] = useState({ gitProvider: 'github' } as unknown as ProjectSettings);
  const { envConfig, setEnvConfig } = env;
  if (!envConfig) setEnvConfig({ githubEnabled: true, githubTokenSet: true } as never);
  return (
    <GitHubIntegration settings={value} setSettings={setValue} envConfig={envConfig}
      updateEnvConfig={(u) => { void env.updateEnvConfig(u); }} showGitHubToken={false} setShowGitHubToken={() => {}}
      gitHubConnectionStatus={null} isCheckingGitHub={false} projectId="p1" />
  );
}

describe('a refused action a person started', () => {
  it('settings save: shows the reason, store unchanged', async () => {
    useSettingsStore.setState((s) => ({ settings: { ...s.settings, theme: 'light' } }));
    expect(await saveSettings({ theme: 'dark' })).toBe(false);
    expect(useSettingsStore.getState().settings.theme).toBe('light');
    shown();
  });

  it('project settings save: shows the reason', async () => {
    useProjectStore.setState({ projects: [project] as never });
    expect(await updateProjectSettings('p1', { mainBranch: 'dev' })).toBe(false);
    shown();
  });

  it('env auto-save: shows the reason and keeps the server value', async () => {
    const { result } = renderHook(() => useProjectSettings(project as never, false));
    act(() => result.current.setEnvConfig({ githubEnabled: false } as never));
    await act(() => result.current.updateEnvConfig({ githubEnabled: true }));
    expect(result.current.envConfig?.githubEnabled).toBe(false);
    shown();
  });

  it('env token field: keeps what is typed and saves the whole token', async () => {
    const sent: string[] = [];
    vi.mocked(fetch).mockImplementation((_url, init) => {
      const token = JSON.parse((init?.body ?? '{}') as string).githubToken ?? '';
      sent.push(token);
      return Promise.resolve(new Response(JSON.stringify(token.length < 10 ? { success: false, error: REASON } : { success: true })));
    });
    const { result } = renderHook(() => useProjectSettings(project as never, false));
    act(() => result.current.setEnvConfig({ gitToken: 'short' } as never));
    for (const key of 'ghp_123456') {
      await act(() => result.current.updateEnvConfig({ githubToken: (result.current.envConfig?.githubToken ?? '') + key }));
    }
    expect(result.current.envConfig?.githubToken).toBe('ghp_123456');
    expect(sent.filter(Boolean)).toEqual(['ghp_123456']);
    expect(toast).not.toHaveBeenCalled();
  });

  it('env text field: a refused value stays in the field, with the reason', async () => {
    const { result } = renderHook(() => useProjectSettings(project as never, false));
    act(() => result.current.setEnvConfig({} as never));
    await act(() => result.current.updateEnvConfig({ githubRepo: 'o/r' }));
    expect(result.current.envConfig?.githubRepo).toBe('o/r');
    shown();
  });

  it('env object or cleared field: a refused value stays in the field', async () => {
    const { result } = renderHook(() => useProjectSettings(project as never, false));
    act(() => result.current.setEnvConfig({ openaiApiKey: 'k' } as never));
    await act(() => result.current.updateEnvConfig({ openaiApiKey: undefined, graphitiProviderConfig: { llmProvider: 'openai' } as never }));
    expect(result.current.envConfig?.openaiApiKey).toBeUndefined();
    expect(result.current.envConfig?.graphitiProviderConfig).toEqual({ llmProvider: 'openai' });
    shown();
  });

  it('GitHub token field: a token still being typed does not replace the stored one', async () => {
    useProjectStore.setState({ projects: [project] as never });
    const bodies: string[] = [];
    vi.mocked(fetch).mockImplementation((_url, init) => {
      bodies.push((init?.body ?? '') as string);
      return Promise.resolve(new Response(JSON.stringify({ success: true, data: {} })));
    });
    render(<Host />);
    const field = () => screen.getByPlaceholderText<HTMLInputElement>('ghp_xxxxxxxx or github_pat_xxxxxxxx');
    for (const key of 'ghp_12345') {
      fireEvent.change(field(), { target: { value: field().value + key } });
      await settle();
    }
    expect(bodies.filter((body) => body.includes('ghp_') || body.includes('Token'))).toEqual([]);
    fireEvent.change(field(), { target: { value: 'ghp_123456' } });
    await settle();
    expect(field().value).toBe('ghp_123456');
    expect(bodies.filter((body) => body.includes('ghp_123456'))).toHaveLength(2);
  });

  it.each([true, false])('GitHub repo field, save accepted %s: typing faster than the save loses nothing', async (ok) => {
    useProjectStore.setState({ projects: [project] as never });
    const sent: string[] = [];
    vi.mocked(fetch).mockImplementation(async (url, init) => {
      const body = JSON.parse((init?.body ?? '{}') as string);
      if ((url as string).includes('/env')) {
        if (typeof body.githubRepo === 'string') sent.push(body.githubRepo);
      } else {
        await new Promise((resolve) => setTimeout(resolve, 60));
      }
      return new Response(JSON.stringify(ok ? { success: true, data: {} } : { success: false, error: REASON }));
    });
    render(<Host />);
    const field = () => screen.getByPlaceholderText<HTMLInputElement>('owner/repository');
    for (const key of 'owner/repository') {
      fireEvent.change(field(), { target: { value: field().value + key } });
      await settle();
    }
    await act(() => new Promise<void>((resolve) => setTimeout(resolve, 100)));
    expect(field().value).toBe('owner/repository');
    expect(sent.at(-1)).toBe('owner/repository');
    if (!ok) shown();
  });

  it('default branch: goes back to the saved one and skips the env write', async () => {
    useProjectStore.setState({ projects: [project] as never });
    const updateEnvConfig = vi.fn();
    Object.assign(window, { API: { ...webAPI,
      getGitBranches: () => Promise.resolve({ success: true, data: ['main', 'dev'] }),
      autoDetectGitHub: () => Promise.resolve({ success: false }),
    } });
    let settings = {} as ProjectSettings;
    function Host() {
      const [value, setValue] = useState(project.settings as unknown as ProjectSettings);
      settings = value;
      return (
        <GitHubIntegration settings={value} setSettings={setValue} envConfig={{ githubEnabled: true, githubTokenSet: true } as never}
          updateEnvConfig={updateEnvConfig} showGitHubToken={false} setShowGitHubToken={() => {}}
          gitHubConnectionStatus={null} isCheckingGitHub={false} projectId="p1" projectPath="/p" />
      );
    }
    render(<Host />);
    await settle();
    fireEvent.click(screen.getByRole('button', { name: 'main' }));
    fireEvent.click(screen.getByRole('button', { name: 'dev' }));
    await settle();
    expect(settings.mainBranch).toBe('main');
    expect(updateEnvConfig).not.toHaveBeenCalled();
    shown();
  });

  it('Auto Fix button: stops processing and shows the reason', async () => {
    render(<AutoFixButton projectId="p1" issue={{ number: 3, labels: [{ name: 'auto-fix' }] } as never}
      config={{ enabled: true, labels: ['auto-fix'] } as never} queueItem={null} />);
    fireEvent.click(screen.getByRole('button', { name: /auto fix/i }));
    await settle();
    expect(screen.getByText(REASON)).toBeTruthy();
  });

  it('git repo field: a refused save writes nothing to the env', async () => {
    useProjectStore.setState({ projects: [project] as never });
    const updateEnvConfig = vi.fn();
    function Host() {
      const [value, setValue] = useState({ gitProvider: 'gitlab' } as unknown as ProjectSettings);
      return (
        <GitHubIntegration settings={value} setSettings={setValue} envConfig={{ githubEnabled: true } as never}
          updateEnvConfig={updateEnvConfig} showGitHubToken={false} setShowGitHubToken={() => {}}
          gitHubConnectionStatus={null} isCheckingGitHub={false} projectId="p1" />
      );
    }
    render(<Host />);
    fireEvent.change(screen.getAllByRole('textbox').at(-1)!, { target: { value: 'g/r' } });
    await settle();
    expect(updateEnvConfig).not.toHaveBeenCalled();
    shown();
  });

  it('git token field: goes back to the saved value', async () => {
    useProjectStore.setState({ projects: [project] as never });
    let settings = {} as ProjectSettings;
    function Host() {
      const [value, setValue] = useState({ ...project.settings, gitProvider: 'gitlab' } as unknown as ProjectSettings);
      settings = value;
      return (
        <GitHubIntegration settings={value} setSettings={setValue} envConfig={{ githubEnabled: true } as never}
          updateEnvConfig={() => {}} showGitHubToken={false} setShowGitHubToken={() => {}}
          gitHubConnectionStatus={null} isCheckingGitHub={false} projectId="p1" />
      );
    }
    render(<Host />);
    fireEvent.change(screen.getByPlaceholderText(/token|PAT/i), { target: { value: 'new-token-1' } });
    await settle();
    expect(settings.gitToken).toBe('old');
    shown();
  });

  it('onboarding LLM endpoint: stays on the step and shows the reason', async () => {
    const onNext = vi.fn();
    render(<OpenAICompatSetupStep onNext={onNext} onBack={() => {}} />);
    fireEvent.change(screen.getAllByRole('textbox')[0], { target: { value: 'http://x/v1' } });
    refuse = false; // the connection test passes, then the save is refused
    vi.mocked(fetch).mockResolvedValueOnce(new Response(JSON.stringify({ success: true, data: { success: true } })));
    fireEvent.click(screen.getByRole('button', { name: /test/i }));
    await settle();
    refuse = true;
    fireEvent.click(screen.getByRole('button', { name: /continue/i }));
    await settle();
    expect(onNext).not.toHaveBeenCalled();
    shown();
    // The connection test passed, so Continue stays usable.
    expect(screen.getByRole('button', { name: /continue/i }).hasAttribute('disabled')).toBe(false);
  });

  it.each([['review', startPRReview], ['follow-up', startFollowupReview]])(
    'PR %s: no spinner, earlier result kept', async (_name, start) => {
      const before = { prNumber: 7, projectId: 'p1', isReviewing: false, result: { summary: 'old' } } as never;
      usePRReviewStore.setState({ prReviews: { 'p1:7': before } });
      start('p1', 7);
      await settle();
      expect(usePRReviewStore.getState().prReviews['p1:7']).toBe(before);
      shown();
    });

  it('PR already running: keeps the progress that arrived', async () => {
    usePRReviewStore.setState({ prReviews: {} });
    startPRReview('p1', 9);
    usePRReviewStore.getState().setPRReviewProgress('p1', { prNumber: 9, phase: 'analyzing', progress: 5 } as never);
    await settle();
    expect(usePRReviewStore.getState().prReviews['p1:9'].isReviewing).toBe(true);
  });

  it('PR review never reviewed: leaves no entry', async () => {
    usePRReviewStore.setState({ prReviews: {} });
    startPRReview('p1', 8);
    await settle();
    expect(usePRReviewStore.getState().prReviews).toEqual({});
  });

  it('Insights message after a project change: no error on the other page', async () => {
    useProjectStore.setState({ selectedProjectId: 'p1' });
    sendMessage('p1', 'hi');
    useProjectStore.setState({ selectedProjectId: 'p2' });
    await settle();
    expect(useInsightsStore.getState().status.phase).toBe('idle');
    shown();
  });

  it('Insights message: shows the reason instead of thinking', async () => {
    useProjectStore.setState({ selectedProjectId: 'p1' });
    sendMessage('p1', 'hi');
    await settle();
    expect(useInsightsStore.getState().status).toEqual({ phase: 'error', error: REASON });
  });

  it('Insights stop: the reply stays running', async () => {
    useInsightsStore.setState({ status: { phase: 'streaming', message: '' } });
    await stopMessage('p1');
    expect(useInsightsStore.getState().status.phase).toBe('streaming');
    shown();
  });

  it('Insights stop accepted: goes idle', async () => {
    refuse = false;
    await stopMessage('p1');
    expect(useInsightsStore.getState().status.phase).toBe('idle');
    expect(toast).not.toHaveBeenCalled();
  });
});

describe('a refused background call', () => {
  it('env and branch saves are logged, not shown', async () => {
    const error = vi.spyOn(console, 'error').mockImplementation(() => {});
    const { result } = renderHook(() => useProjectSettings(project as never, false));
    act(() => result.current.setEnvConfig({} as never));
    await act(() => result.current.updateEnvConfig({ githubRepo: 'o/r' }, true));
    expect(result.current.envConfig?.githubRepo).toBeUndefined();
    expect(await updateProjectSettings('p1', { mainBranch: 'dev' }, true)).toBe(false);
    expect(toast).not.toHaveBeenCalled();
    expect(error.mock.calls.map(([text]) => text as string)).toEqual([
      '[useProjectSettings] Failed to auto-save env config:',
      '[ProjectStore] Failed to save project settings:',
    ]);
    error.mockRestore();
  });

  it('auto-fix start is logged, not shown', async () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
    void webAPI.github.startAutoFix('p1', 3);
    await settle();
    expect(warn.mock.calls.flat().join(' ')).toContain('Auto-fix start refused');
    expect(toast).not.toHaveBeenCalled();
    warn.mockRestore();
  });

  it('tab state save is logged', async () => {
    const error = vi.spyOn(console, 'error').mockImplementation(() => {});
    useProjectStore.getState().openProjectTab('p9');
    await act(() => new Promise<void>((resolve) => setTimeout(resolve, 200)));
    expect(error).toHaveBeenCalledWith('[ProjectStore] Failed to save tab state:', REASON);
    error.mockRestore();
  });
});
