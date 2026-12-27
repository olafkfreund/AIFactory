import { useState, useEffect, useRef, useCallback } from 'react';
import { useSettingsStore, saveSettings as saveSettingsToStore, loadSettings as loadSettingsFromStore } from '../../../stores/settings-store';
import type { AppSettings } from '../../../shared/types';
import { UI_SCALE_DEFAULT } from '../../../shared/constants';

/**
 * Custom hook for managing application settings
 * Provides state management and save/load functionality
 *
 * Theme and UI scale changes are applied immediately for live preview. If the user
 * cancels without saving, call revertTheme() to restore the saved values.
 */
export function useSettings() {
  const currentSettings = useSettingsStore((state) => state.settings);
  const updateStoreSettings = useSettingsStore((state) => state.updateSettings);
  const [settings, setSettings] = useState<AppSettings>(currentSettings);
  const [isSaving, setIsSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Sync with store. Only the keys that changed there, so a preview that is put
  // back after a refused save does not drop the other unsaved edits.
  const syncedRef = useRef(currentSettings);
  useEffect(() => {
    const before = syncedRef.current;
    syncedRef.current = currentSettings;
    setSettings((draft) => {
      const next: Partial<AppSettings> = { ...draft };
      for (const key of Object.keys({ ...before, ...currentSettings }) as (keyof AppSettings)[]) {
        if (before[key] === currentSettings[key]) continue;
        // A key the loaded settings do not have is removed, so Save does not send a client default.
        if (key in currentSettings) Object.assign(next, { [key]: currentSettings[key] });
        else delete next[key];
      }
      return next as AppSettings;
    });
  }, [currentSettings]);

  // Load settings on mount
  useEffect(() => {
    loadSettingsFromStore();
  }, []);

  const saveSettings = async () => {
    setIsSaving(true);
    setError(null);

    try {
      const success = await saveSettingsToStore(settings);
      if (success) {
        // Apply theme immediately
        applyTheme(settings.theme);
        return true;
      } else {
        setError('Failed to save settings');
        return false;
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Unknown error');
      return false;
    } finally {
      setIsSaving(false);
    }
  };

  const applyTheme = (theme: 'light' | 'dark' | 'system') => {
    if (theme === 'dark') {
      document.documentElement.classList.add('dark');
    } else if (theme === 'light') {
      document.documentElement.classList.remove('dark');
    } else {
      // System preference
      if (window.matchMedia('(prefers-color-scheme: dark)').matches) {
        document.documentElement.classList.add('dark');
      } else {
        document.documentElement.classList.remove('dark');
      }
    }
  };

  const updateSettings = (partial: Partial<AppSettings>) => {
    setSettings((prev) => ({ ...prev, ...partial }));
  };

  /**
   * Put the saved theme back (drops any preview).
   * Call this when the user leaves without saving.
   */
  const revertTheme = useCallback(() => {
    const { theme, colorTheme, uiScale } = useSettingsStore.getState().savedSettings;
    updateStoreSettings({ theme, colorTheme, uiScale: uiScale ?? UI_SCALE_DEFAULT });
  }, [updateStoreSettings]);

  return {
    settings,
    setSettings,
    updateSettings,
    isSaving,
    error,
    saveSettings,
    applyTheme,
    revertTheme
  };
}
