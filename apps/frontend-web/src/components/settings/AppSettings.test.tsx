/**
 * @vitest-environment jsdom
 */
import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { PreferencesPage, ProjectSettingsPage } from './AppSettings';
import { DEFAULT_APP_SETTINGS, DEFAULT_PROJECT_SETTINGS } from '../../shared/constants';
import { useProjectStore } from '../../stores/project-store';
import '../../shared/i18n';

vi.mock('./hooks/useSettings', () => ({
  useSettings: () => ({
    settings: DEFAULT_APP_SETTINGS,
    setSettings: vi.fn(),
    isSaving: false,
    error: null,
    saveSettings: vi.fn(),
    revertTheme: vi.fn(),
    commitTheme: vi.fn(),
  }),
}));
vi.mock('./GeneralSettings', () => ({ GeneralSettings: () => null }));

describe('PreferencesPage version lookup', () => {
  it('fetches the app version on mount and retries when remounted', async () => {
    const getAppVersion = vi.fn()
      .mockResolvedValueOnce('unknown')
      .mockResolvedValueOnce('3.21.2');
    (window as unknown as { API: { getAppVersion: typeof getAppVersion } }).API = { getAppVersion };

    const { unmount } = render(<PreferencesPage />);
    await waitFor(() => expect(getAppVersion).toHaveBeenCalledTimes(1));
    unmount();
    render(<PreferencesPage />);
    await waitFor(() => expect(getAppVersion).toHaveBeenCalledTimes(2));
  });
});

it('hides Save Settings on Repositories and restores it on another tab', async () => {
  const listProjectRepositories = vi.fn().mockResolvedValue({ success: true, data: [] });
  vi.stubGlobal('API', { listProjectRepositories });
  const previousProjects = useProjectStore.getState().projects;
  useProjectStore.setState({
    projects: [{
      id: 'selected-id',
      slug: 'selected-slug',
      name: 'Selected project',
      path: '/projects/selected',
      autoBuildPath: '',
      settings: DEFAULT_PROJECT_SETTINGS,
      createdAt: new Date(),
      updatedAt: new Date(),
    }],
  });
  const { unmount } = render(<ProjectSettingsPage projectId="selected-id" />);
  try {
    expect(screen.getByRole('button', { name: 'Save Settings' })).toBeVisible();
    fireEvent.click(screen.getByRole('tab', { name: 'Repositories' }));
    expect(screen.queryByRole('button', { name: 'Save Settings' })).not.toBeInTheDocument();
    expect(await screen.findByText('No repositories linked to this project.')).toBeVisible();
    expect(listProjectRepositories).toHaveBeenCalledExactlyOnceWith('selected-id');
    fireEvent.click(screen.getByRole('tab', { name: 'General' }));
    expect(screen.getByRole('button', { name: 'Save Settings' })).toBeVisible();
  } finally {
    unmount();
    vi.unstubAllGlobals();
    useProjectStore.setState({ projects: previousProjects });
  }
});
