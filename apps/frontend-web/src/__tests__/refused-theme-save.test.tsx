/** @vitest-environment jsdom */
// #2556: a theme or language that could not be saved must not stay on the screen.
import { describe, it, expect, vi, beforeEach } from 'vitest';
import '@testing-library/jest-dom/vitest';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import i18n from '../shared/i18n';
import App from '../App';
import { DEFAULT_APP_SETTINGS } from '../shared/constants';
import { useAuthStore } from '../stores/auth-store';
import { useSettingsStore } from '../stores/settings-store';

vi.mock('../hooks/useIpc', () => ({ useIpcListeners: () => undefined }));
vi.mock('../lib/api-client', () => ({
  apiRequest: vi.fn().mockResolvedValue({ success: true, data: {} }),
  get: vi.fn().mockResolvedValue({ success: false }),
}));
vi.mock('../components/TerminalGrid', () => ({ TerminalGrid: () => null }));

const saveSettings = vi.fn();
// The server always sends these four (routes/settings.py, AppSettings).
const saved = { onboardingCompleted: true, theme: 'dark', colorTheme: 'ocean', uiScale: 125, language: 'en' };

beforeEach(() => {
  localStorage.clear();
  Object.defineProperty(window, 'matchMedia', {
    writable: true,
    value: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
  });
  useAuthStore.setState({ isAuthenticated: true, checkAuth: () => Promise.resolve(true) });
  useSettingsStore.setState({ settings: { ...DEFAULT_APP_SETTINGS } });
  saveSettings.mockReset().mockResolvedValue({ success: false, error: 'refused' });
  const api: Record<string, unknown> = {
    getSettings: () => Promise.resolve({ success: true, data: { ...saved } }),
    saveSettings,
  };
  (window as unknown as { API: unknown }).API = new Proxy(api, {
    // on* members subscribe and return the unsubscribe function.
    get: (t, k: string) => t[k] ?? (k.startsWith('on') ? () => () => {} : () => Promise.resolve({ success: false })),
  });
});

async function openPreferences() {
  const { unmount } = render(<MemoryRouter initialEntries={['/preferences']}><App /></MemoryRouter>);
  const page = await screen.findByTestId('preferences-page');
  await waitFor(() => expect(useSettingsStore.getState().settings.theme).toBe('dark'));
  return { ...within(page), unmount };
}

describe('a settings save that is refused', () => {
  it('goes back to the saved theme, says so, and keeps the other unsaved edits', async () => {
    const page = await openPreferences();
    fireEvent.click(page.getByRole('button', { name: /Notifications/i }));
    fireEvent.click(page.getAllByRole('switch')[0]);
    const edited = page.getAllByRole('switch')[0].getAttribute('aria-checked');
    fireEvent.click(page.getByRole('button', { name: /Appearance/i }));
    fireEvent.click(page.getByRole('button', { name: /light/i }));
    expect(document.documentElement).not.toHaveClass('dark');

    fireEvent.click(page.getByRole('button', { name: 'Save Settings' }));

    expect(await page.findByRole('alert')).toHaveTextContent('Failed to save settings');
    expect(useSettingsStore.getState().settings.theme).toBe('dark');
    expect(document.documentElement).toHaveClass('dark');
    fireEvent.click(page.getByRole('button', { name: /Notifications/i }));
    expect(page.getAllByRole('switch')[0]).toHaveAttribute('aria-checked', edited);
  });

  it('goes back to the saved language', async () => {
    await openPreferences();
    const { updateSettings } = useSettingsStore.getState();
    updateSettings({ language: 'fr' });
    await waitFor(() => expect(i18n.language).toBe('fr'));
    saveSettings.mockRejectedValueOnce(new Error('down')); // no answer at all
    const { saveSettings: save } = await import('../stores/settings-store');
    await save({ language: 'fr' });
    expect(useSettingsStore.getState().settings.language).toBe('en');
    await waitFor(() => expect(i18n.language).toBe('en'));
  });

  it('puts the top-bar theme choice back', async () => {
    await openPreferences();
    saveSettings.mockResolvedValueOnce({ success: false, error: 'top bar refused' });
    fireEvent.click(screen.getByRole('button', { name: /Light/ }));
    await waitFor(() => expect(saveSettings).toHaveBeenCalledWith({ theme: 'light' }));
    await waitFor(() => expect(useSettingsStore.getState().settings.theme).toBe('dark'));
    expect(document.documentElement).toHaveClass('dark');
    expect((await screen.findAllByText('top bar refused')).length).toBeGreaterThan(0);
  });

  it('goes back to the last theme that was saved, not the first one loaded', async () => {
    await openPreferences();
    saveSettings.mockResolvedValueOnce({ success: true });
    fireEvent.click(screen.getByRole('button', { name: /Light/ }));
    await waitFor(() => expect(saveSettings).toHaveBeenCalledTimes(1));
    const { saveSettings: save } = await import('../stores/settings-store');
    useSettingsStore.getState().updateSettings({ theme: 'system' });
    await save({ theme: 'system' });
    expect(useSettingsStore.getState().settings.theme).toBe('light');
  });

  it('puts the saved theme back when the page is left with an unsaved preview', async () => {
    const page = await openPreferences();
    fireEvent.click(page.getByRole('button', { name: /Appearance/i }));
    fireEvent.click(page.getByRole('button', { name: /light/i }));
    expect(useSettingsStore.getState().settings.theme).toBe('light');
    page.unmount();
    expect(useSettingsStore.getState().settings.theme).toBe('dark');
  });

  it('leaves a newer choice alone', async () => {
    await openPreferences();
    let refuse: (answer: { success: boolean }) => void = () => {};
    saveSettings.mockReturnValueOnce(new Promise((resolve) => { refuse = resolve; }));
    const { saveSettings: save } = await import('../stores/settings-store');
    useSettingsStore.getState().updateSettings({ theme: 'light' });
    const pending = save({ theme: 'light' });
    useSettingsStore.getState().updateSettings({ theme: 'system' });
    const shown = useSettingsStore.getState().settings;
    refuse({ success: false });
    await pending;
    expect(useSettingsStore.getState().settings).toBe(shown); // nothing to put back, no update
    expect(useSettingsStore.getState().settings.theme).toBe('system');
  });

  it('does not send or show a default for a setting the server did not send', async () => {
    const withoutColorTheme = { ...saved, colorTheme: undefined };
    delete withoutColorTheme.colorTheme;
    (window.API as unknown as Record<string, unknown>).getSettings = () =>
      Promise.resolve({ success: true, data: { ...withoutColorTheme } });
    const page = await openPreferences();
    fireEvent.click(page.getByRole('button', { name: 'Save Settings' }));
    await waitFor(() => expect(saveSettings).toHaveBeenCalled());
    expect(DEFAULT_APP_SETTINGS.changelogFormat).toBeDefined();
    expect(saveSettings.mock.lastCall?.[0]).not.toHaveProperty('changelogFormat');
    expect(await page.findByRole('alert')).toBeInTheDocument();
    expect(useSettingsStore.getState().settings).not.toHaveProperty('colorTheme');
  });
});
