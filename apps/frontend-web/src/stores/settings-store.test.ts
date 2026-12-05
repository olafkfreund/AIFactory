/** @vitest-environment jsdom */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { loadSettings, useSettingsStore } from './settings-store';
import { DEFAULT_APP_SETTINGS } from '../shared/constants';

const saveSettings = vi.fn(() => Promise.resolve({ success: true }));

const load = async (data: Record<string, unknown>) => {
  window.API = { getSettings: vi.fn(() => Promise.resolve({ success: true, data })), saveSettings } as unknown as typeof window.API;
  await loadSettings();
  return useSettingsStore.getState();
};

beforeEach(() => {
  saveSettings.mockClear();
  useSettingsStore.setState({ settings: DEFAULT_APP_SETTINGS, isLoading: true });
});

describe('loadSettings', () => {
  it.each([
    ['null with a token', { onboardingCompleted: null, globalClaudeOAuthToken: 'x' }, true],
    ['null for a new user', { onboardingCompleted: null }, false],
    ['undefined with an auto-build path', { autoBuildPath: '/x' }, true],
    ['true', { onboardingCompleted: true }, true],
    ['false', { onboardingCompleted: false }, false],
  ])('never saves on load: onboardingCompleted %s', async (_name, data, expected) => {
    const state = await load(data);
    expect(saveSettings).not.toHaveBeenCalled();
    expect(state.settings.onboardingCompleted).toBe(expected);
    expect(state.isLoading).toBe(false);
  });

  it('shares one GET between concurrent callers, then loads again', async () => {
    const getSettings = vi.fn(() => Promise.resolve({ success: true, data: { onboardingCompleted: true } }));
    window.API = { getSettings, saveSettings } as unknown as typeof window.API;
    await Promise.all([loadSettings(), loadSettings()]);
    expect(getSettings).toHaveBeenCalledTimes(1);
    expect(useSettingsStore.getState().isLoading).toBe(false);
    await loadSettings();
    expect(getSettings).toHaveBeenCalledTimes(2);
  });
});
