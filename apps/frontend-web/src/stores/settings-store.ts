import { create } from 'zustand';
import type { AppSettings } from '../shared/types';
import type { APIProfile, ProfileFormData, TestConnectionResult, ModelInfo } from '../shared/types/profile';
import { DEFAULT_APP_SETTINGS } from '../shared/constants';
import { toast } from '../hooks/use-toast';
import i18n from '../shared/i18n';

interface SettingsState {
  settings: AppSettings;
  savedSettings: AppSettings; // what the server has; `settings` may run ahead as a preview
  isLoading: boolean;
  error: string | null;

  // API Profile state
  profiles: APIProfile[];
  activeProfileId: string | null;
  profilesLoading: boolean;
  profilesError: string | null;

  // Test connection state
  isTestingConnection: boolean;
  testConnectionResult: TestConnectionResult | null;

  // Model discovery state
  modelsLoading: boolean;
  modelsError: string | null;
  discoveredModels: Map<string, ModelInfo[]>; // Cache key -> models mapping

  // Actions
  setSettings: (settings: AppSettings) => void;
  updateSettings: (updates: Partial<AppSettings>) => void;
  setLoading: (loading: boolean) => void;
  setError: (error: string | null) => void;

  // Profile actions
  setProfiles: (profiles: APIProfile[], activeProfileId: string | null) => void;
  setProfilesLoading: (loading: boolean) => void;
  setProfilesError: (error: string | null) => void;
  saveProfile: (profile: ProfileFormData) => Promise<boolean>;
  updateProfile: (profile: APIProfile) => Promise<boolean>;
  deleteProfile: (profileId: string) => Promise<boolean>;
  setActiveProfile: (profileId: string | null) => Promise<boolean>;
  testConnection: (baseUrl: string, apiKey: string, signal?: AbortSignal) => Promise<TestConnectionResult | null>;
  discoverModels: (baseUrl: string, apiKey: string, signal?: AbortSignal) => Promise<ModelInfo[] | null>;
}

export const useSettingsStore = create<SettingsState>((set) => ({
  settings: DEFAULT_APP_SETTINGS,
  savedSettings: DEFAULT_APP_SETTINGS,
  isLoading: true,  // Start as true since we load settings on app init
  error: null,

  // API Profile state
  profiles: [],
  activeProfileId: null,
  profilesLoading: false,
  profilesError: null,

  // Test connection state
  isTestingConnection: false,
  testConnectionResult: null,

  // Model discovery state
  modelsLoading: false,
  modelsError: null,
  discoveredModels: new Map<string, ModelInfo[]>(),

  setSettings: (settings) => { set({ settings, savedSettings: settings }); },

  updateSettings: (updates) =>
    { set((state) => ({
      settings: { ...state.settings, ...updates }
    })); },

  setLoading: (isLoading) => { set({ isLoading }); },

  setError: (error) => { set({ error }); },

  // Profile actions
  setProfiles: (profiles, activeProfileId) => { set({ profiles, activeProfileId }); },

  setProfilesLoading: (profilesLoading) => { set({ profilesLoading }); },

  setProfilesError: (profilesError) => { set({ profilesError }); },

  saveProfile: async (profile: ProfileFormData): Promise<boolean> => {
    set({ profilesLoading: true, profilesError: null });
    try {
      const result = await window.API.saveAPIProfile(profile);
      if (result.success && result.data) {
        // Re-fetch profiles from backend to get authoritative activeProfileId
        // (backend only auto-activates the first profile)
        try {
          const profilesResult = await window.API.getAPIProfiles();
          if (profilesResult.success && profilesResult.data) {
            set({
              profiles: profilesResult.data.profiles,
              activeProfileId: profilesResult.data.activeProfileId,
              profilesLoading: false
            });
          } else {
            // Fallback: add profile locally but don't assume activeProfileId
            set((state) => ({
              profiles: [...state.profiles, result.data!],
              profilesLoading: false
            }));
          }
        } catch {
          // Fallback on fetch error: add profile locally
          set((state) => ({
            profiles: [...state.profiles, result.data!],
            profilesLoading: false
          }));
        }
        return true;
      }
      set({
        profilesError: result.error || 'Failed to save profile',
        profilesLoading: false
      });
      return false;
    } catch (error) {
      set({
        profilesError: error instanceof Error ? error.message : 'Failed to save profile',
        profilesLoading: false
      });
      return false;
    }
  },

  updateProfile: async (profile: APIProfile): Promise<boolean> => {
    set({ profilesLoading: true, profilesError: null });
    try {
      const result = await window.API.updateAPIProfile(profile);
      if (result.success && result.data) {
        set((state) => ({
          profiles: state.profiles.map((p) =>
            p.id === result.data!.id ? result.data! : p
          ),
          profilesLoading: false
        }));
        return true;
      }
      set({
        profilesError: result.error || 'Failed to update profile',
        profilesLoading: false
      });
      return false;
    } catch (error) {
      set({
        profilesError: error instanceof Error ? error.message : 'Failed to update profile',
        profilesLoading: false
      });
      return false;
    }
  },

  deleteProfile: async (profileId: string): Promise<boolean> => {
    set({ profilesLoading: true, profilesError: null });
    try {
      const result = await window.API.deleteAPIProfile(profileId);
      if (result.success) {
        set((state) => ({
          profiles: state.profiles.filter((p) => p.id !== profileId),
          activeProfileId: state.activeProfileId === profileId ? null : state.activeProfileId,
          profilesLoading: false
        }));
        return true;
      }
      set({
        profilesError: result.error || 'Failed to delete profile',
        profilesLoading: false
      });
      return false;
    } catch (error) {
      set({
        profilesError: error instanceof Error ? error.message : 'Failed to delete profile',
        profilesLoading: false
      });
      return false;
    }
  },

  setActiveProfile: async (profileId: string | null): Promise<boolean> => {
    set({ profilesLoading: true, profilesError: null });
    try {
      const result = await window.API.setActiveAPIProfile(profileId);
      if (result.success) {
        set({ activeProfileId: profileId, profilesLoading: false });
        return true;
      }
      set({
        profilesError: result.error || 'Failed to set active profile',
        profilesLoading: false
      });
      return false;
    } catch (error) {
      set({
        profilesError: error instanceof Error ? error.message : 'Failed to set active profile',
        profilesLoading: false
      });
      return false;
    }
  },

  testConnection: async (baseUrl: string, apiKey: string, signal?: AbortSignal): Promise<TestConnectionResult | null> => {
    set({ isTestingConnection: true, testConnectionResult: null });
    try {
      const result = await window.API.testConnection(baseUrl, apiKey, signal);

      // Type narrowing pattern
      if (result.success && result.data) {
        set({ testConnectionResult: result.data, isTestingConnection: false });

        // Show toast on success
        if (result.data.success) {
          toast({
            title: i18n.t('settings:connection.successTitle'),
            description: i18n.t('settings:connection.successDescription'),
          });
        }
        return result.data;
      }

      // Error from IPC layer - set testConnectionResult for inline display
      const errorResult: TestConnectionResult = {
        success: false,
        errorType: 'unknown',
        message: result.error || 'Failed to test connection'
      };
      set({ testConnectionResult: errorResult, isTestingConnection: false });
      toast({
        variant: 'destructive',
        title: 'Connection test failed',
        description: result.error || 'Failed to test connection'
      });
      return errorResult;
    } catch (error) {
      // Unexpected error - set testConnectionResult for inline display
      const errorResult: TestConnectionResult = {
        success: false,
        errorType: 'unknown',
        message: error instanceof Error ? error.message : 'Failed to test connection'
      };
      set({ testConnectionResult: errorResult, isTestingConnection: false });
      toast({
        variant: 'destructive',
        title: 'Connection test failed',
        description: error instanceof Error ? error.message : 'Failed to test connection'
      });
      return errorResult;
    }
  },

  discoverModels: async (baseUrl: string, apiKey: string, signal?: AbortSignal): Promise<ModelInfo[] | null> => {
    console.log('[settings-store] discoverModels called with:', { baseUrl, apiKey: apiKey.slice(-4) });
    // Generate cache key from baseUrl and apiKey (last 4 chars)
    const cacheKey = `${baseUrl}::${apiKey.slice(-4)}`;

    // Check cache first
    const state = useSettingsStore.getState();
    const cached = state.discoveredModels.get(cacheKey);
    if (cached) {
      console.log('[settings-store] Returning cached models');
      return cached;
    }

    // Fetch from API
    set({ modelsLoading: true, modelsError: null });
    try {
      console.log('[settings-store] Calling window.API.discoverModels...');
      const result = await window.API.discoverModels(baseUrl, apiKey, signal);
      console.log('[settings-store] discoverModels result:', result);

      if (result.success && result.data) {
        const models = result.data.models;
        // Cache the results
        set((state) => ({
          discoveredModels: new Map(state.discoveredModels).set(cacheKey, models),
          modelsLoading: false
        }));
        return models;
      }

      // Error from IPC layer
      set({ modelsError: result.error || 'Failed to discover models', modelsLoading: false });
      return null;
    } catch (error) {
      set({
        modelsError: error instanceof Error ? error.message : 'Failed to discover models',
        modelsLoading: false
      });
      return null;
    }
  }
}));

/**
 * Check if settings need migration for onboardingCompleted flag.
 * Existing users (with tokens or projects configured) should have
 * onboardingCompleted set to true to skip the onboarding wizard.
 */
function migrateOnboardingCompleted(settings: AppSettings): AppSettings {
  // Only migrate if onboardingCompleted is undefined or null (the server sends null when unset)
  if (settings.onboardingCompleted != null) {
    return settings;
  }

  // Check for signs of an existing user:
  // - Has a Claude OAuth token configured
  // - Has the auto-build source path configured
  const hasOAuthToken = Boolean(settings.globalClaudeOAuthToken);
  const hasAutoBuildPath = Boolean(settings.autoBuildPath);

  const isExistingUser = hasOAuthToken || hasAutoBuildPath;

  if (isExistingUser) {
    // Mark onboarding as completed for existing users
    return { ...settings, onboardingCompleted: true };
  }

  // New user - set to false to trigger onboarding wizard
  return { ...settings, onboardingCompleted: false };
}

/**
 * Load settings from main process
 */
export function loadSettings(): Promise<void> {
  // One GET for concurrent callers (App and Preferences both load on mount): a second, older
  // answer would put back the pre-save onboarding flag and repeat the setup check's save.
  settingsLoad ??= fetchSettings();
  return settingsLoad;
}

let settingsLoad: Promise<void> | null = null;

async function fetchSettings(): Promise<void> {
  const store = useSettingsStore.getState();
  store.setLoading(true);
  store.setError(null);

  try {
    const result = await window.API.getSettings();
    if (result.success && result.data) {
      // Apply migration for onboardingCompleted flag
      const migratedSettings = migrateOnboardingCompleted(result.data);
      store.setSettings(migratedSettings);
    } else {
      // Callers must be able to tell "not loaded" from a loaded default (App's setup check).
      store.setError('Failed to load settings');
    }
  } catch (error) {
    store.setError(error instanceof Error ? error.message : 'Failed to load settings');
  } finally {
    settingsLoad = null;
    store.setLoading(false);
  }
}

// These are on the screen before they are saved (#2556).
const PREVIEWED = ['theme', 'colorTheme', 'uiScale', 'language'] as const;

function showSaved(updates: Partial<AppSettings>): void {
  const { settings, savedSettings, updateSettings } = useSettingsStore.getState();
  // Only where the refused value is still shown.
  const back = PREVIEWED.filter((key) => key in updates && settings[key] === updates[key]);
  if (back.length === 0) return;
  updateSettings(Object.fromEntries(back.map((key) => [key, savedSettings[key] ?? DEFAULT_APP_SETTINGS[key]])));
}

/**
 * Save settings to main process
 */
export async function saveSettings(updates: Partial<AppSettings>): Promise<boolean> {
  const store = useSettingsStore.getState();

  try {
    const result = await window.API.saveSettings(updates);
    if (result.success) {
      store.updateSettings(updates);
      useSettingsStore.setState((state) => ({ savedSettings: { ...state.savedSettings, ...updates } }));
      return true;
    }
    showSaved(updates);
    toast({ variant: 'destructive', title: i18n.t('common:errors.requestRefused'), description: result.error });
    return false;
  } catch {
    showSaved(updates);
    return false;
  }
}

/**
 * Load API profiles from main process
 */
export async function loadProfiles(): Promise<void> {
  const store = useSettingsStore.getState();
  store.setProfilesLoading(true);

  try {
    const result = await window.API.getAPIProfiles();
    if (result.success && result.data) {
      store.setProfiles(result.data.profiles, result.data.activeProfileId);
    }
  } catch (error) {
    store.setProfilesError(error instanceof Error ? error.message : 'Failed to load profiles');
  } finally {
    store.setProfilesLoading(false);
  }
}
