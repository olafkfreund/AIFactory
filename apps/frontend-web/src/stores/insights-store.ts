import { create } from 'zustand';
import type {
  InsightsSession,
  InsightsSessionSummary,
  InsightsChatMessage,
  InsightsChatStatus,
  InsightsStreamChunk,
  InsightsStreamMetrics,
  InsightsToolUsage,
  InsightsModelConfig,
  InsightsProviderInfo,
  TaskMetadata,
  Task
} from '../shared/types';
import { DEFAULT_FEATURE_MODELS, DEFAULT_FEATURE_THINKING } from '../shared/constants/models';
import { toast } from '../hooks/use-toast';
import i18n from '../shared/i18n';
import { useProjectStore } from './project-store';

interface ToolUsage {
  name: string;
  input?: string;
}

interface InsightsState {
  // Data
  session: InsightsSession | null;
  sessions: InsightsSessionSummary[]; // List of all sessions
  localSummaries: Record<string, InsightsSessionSummary>;
  status: InsightsChatStatus;
  pendingMessage: string;
  streamingContent: string; // Accumulates streaming response
  currentTool: ToolUsage | null; // Currently executing tool
  toolsUsed: InsightsToolUsage[]; // Tools used during current response
  isLoadingSessions: boolean;
  availableProviders: InsightsProviderInfo[];
  isLoadingProviders: boolean;
  lastMetrics: InsightsStreamMetrics | null; // Metrics from the last completed response

  // Actions
  setSession: (session: InsightsSession | null) => void;
  setSessions: (sessions: InsightsSessionSummary[], projectId: string) => void;
  setStatus: (status: InsightsChatStatus) => void;
  setPendingMessage: (message: string) => void;
  addMessage: (message: InsightsChatMessage) => void;
  updateLastAssistantMessage: (content: string) => void;
  appendStreamingContent: (content: string) => void;
  clearStreamingContent: () => void;
  setCurrentTool: (tool: ToolUsage | null) => void;
  addToolUsage: (tool: ToolUsage) => void;
  clearToolsUsed: () => void;
  setLastMetrics: (metrics: InsightsStreamMetrics | null) => void;
  finalizeStreamingMessage: (suggestedTask?: InsightsChatMessage['suggestedTask']) => void;
  clearSession: () => void;
  setLoadingSessions: (loading: boolean) => void;
  setAvailableProviders: (providers: InsightsProviderInfo[]) => void;
  setLoadingProviders: (loading: boolean) => void;
}

const initialStatus: InsightsChatStatus = {
  phase: 'idle',
  message: ''
};

export const useInsightsStore = create<InsightsState>((set, _get) => ({
  // Initial state
  session: null,
  sessions: [],
  localSummaries: {},
  status: initialStatus,
  pendingMessage: '',
  streamingContent: '',
  currentTool: null,
  toolsUsed: [],
  isLoadingSessions: false,
  availableProviders: [],
  isLoadingProviders: false,
  lastMetrics: null,

  // Actions
  setSession: (session) => { set({ session }); },

  setSessions: (sessions, projectId) => { set((state) => {
    const merged = sessions.map((summary) => {
      const local = state.localSummaries[summary.id];
      const current = state.sessions.find((item) => item.id === summary.id);
      const newerCount = local ? Math.max(local.messageCount, current?.messageCount || 0) : 0;
      return local && newerCount > summary.messageCount
        ? { ...summary, messageCount: newerCount, updatedAt: current?.updatedAt || local.updatedAt }
        : summary;
    });
    for (const local of Object.values(state.localSummaries)) {
      if (local.projectId === projectId && !merged.some((summary) => summary.id === local.id)) {
        merged.push(state.sessions.find((summary) => summary.id === local.id) || local);
      }
    }
    return { sessions: merged };
  }); },

  setStatus: (status) => { set({ status }); },

  setLoadingSessions: (loading) => { set({ isLoadingSessions: loading }); },

  setAvailableProviders: (providers) => { set({ availableProviders: providers }); },

  setLoadingProviders: (loading) => { set({ isLoadingProviders: loading }); },

  setPendingMessage: (message) => { set({ pendingMessage: message }); },

  addMessage: (message) =>
    { set((state) => {
      const now = new Date();
      if (!state.session) {
        // Create new session if none exists
        return {
          session: {
            id: `session-${Date.now()}`,
            projectId: '',
            messages: [message],
            createdAt: now,
            updatedAt: now
          }
        };
      }

      const updatedMessages = [...state.session.messages, message];
      const sessionId = state.session.id;
      const existing = state.sessions.find((s) => s.id === sessionId);
      const summary: InsightsSessionSummary = {
        id: sessionId,
        projectId: state.session.projectId,
        title: existing?.title || state.session.title || 'New conversation',
        messageCount: Math.max((existing?.messageCount || 0) + 1, updatedMessages.length),
        modelConfig: state.session.modelConfig,
        createdAt: state.session.createdAt,
        updatedAt: now,
      };
      const sessions = existing
        ? state.sessions.map((s) => s.id === sessionId ? { ...s, ...summary } : s)
        : [...state.sessions, summary];

      return {
        session: {
          ...state.session,
          messages: updatedMessages,
          updatedAt: now
        },
        sessions,
        localSummaries: { ...state.localSummaries, [sessionId]: summary },
      };
    }); },

  updateLastAssistantMessage: (content) =>
    { set((state) => {
      if (!state.session || state.session.messages.length === 0) return state;

      const messages = [...state.session.messages];
      const lastIndex = messages.length - 1;
      const lastMessage = messages[lastIndex];

      if (lastMessage.role === 'assistant') {
        messages[lastIndex] = { ...lastMessage, content };
      }

      return {
        session: {
          ...state.session,
          messages,
          updatedAt: new Date()
        }
      };
    }); },

  appendStreamingContent: (content) =>
    { set((state) => ({
      streamingContent: state.streamingContent + content
    })); },

  clearStreamingContent: () => { set({ streamingContent: '' }); },

  setCurrentTool: (tool) => { set({ currentTool: tool }); },

  addToolUsage: (tool) =>
    { set((state) => ({
      toolsUsed: [
        ...state.toolsUsed,
        {
          name: tool.name,
          input: tool.input,
          timestamp: new Date()
        }
      ]
    })); },

  clearToolsUsed: () => { set({ toolsUsed: [] }); },

  setLastMetrics: (metrics) => { set({ lastMetrics: metrics }); },

  finalizeStreamingMessage: (suggestedTask) =>
    { set((state) => {
      const content = state.streamingContent;
      const toolsUsed = state.toolsUsed.length > 0 ? [...state.toolsUsed] : undefined;

      if (!content && !suggestedTask && !toolsUsed) {
        return { streamingContent: '', toolsUsed: [] };
      }

      // Attach provider info from current session config
      const config = state.session?.modelConfig;
      const newMessage: InsightsChatMessage = {
        id: `msg-${Date.now()}`,
        role: 'assistant',
        content,
        timestamp: new Date(),
        suggestedTask,
        toolsUsed,
        provider: config?.provider,
        providerModel: config?.model,
      };

      if (!state.session) {
        return {
          streamingContent: '',
          toolsUsed: [],
          session: {
            id: `session-${Date.now()}`,
            projectId: '',
            messages: [newMessage],
            createdAt: new Date(),
            updatedAt: new Date()
          }
        };
      }

      const now = new Date();
      const updatedMessages = [...state.session.messages, newMessage];
      const sessionId = state.session.id;
      const sessions = state.sessions.some((s) => s.id === sessionId)
        ? state.sessions.map((s) =>
            s.id === sessionId
              ? {
                  ...s,
                  messageCount: Math.max(s.messageCount + 1, updatedMessages.length),
                  updatedAt: now
                }
              : s
          )
        : state.sessions;

      return {
        streamingContent: '',
        toolsUsed: [],
        session: {
          ...state.session,
          messages: updatedMessages,
          updatedAt: now
        },
        sessions
      };
    }); },

  clearSession: () =>
    { set((state) => {
      const localSummaries = { ...state.localSummaries };
      if (state.session) delete localSummaries[state.session.id];
      return {
      session: null,
      localSummaries,
      sessions: state.sessions.filter((summary) => summary.id !== state.session?.id),
      status: initialStatus,
      pendingMessage: '',
      streamingContent: '',
      currentTool: null,
      toolsUsed: []
      };
    }); }
}));

// Helper functions

export async function loadInsightsSessions(projectId: string): Promise<void> {
  const store = useInsightsStore.getState();
  store.setLoadingSessions(true);

  try {
    const result = await window.API.listInsightsSessions(projectId);
    if (result.success && result.data) {
      store.setSessions(result.data, projectId);
    } else {
      store.setSessions([], projectId);
    }
  } finally {
    store.setLoadingSessions(false);
  }
}

export async function loadInsightsProviders(projectId: string): Promise<void> {
  const store = useInsightsStore.getState();
  store.setLoadingProviders(true);

  try {
    const result = await window.API.detectInsightsProviders(projectId);
    if (result.success && result.data) {
      store.setAvailableProviders(result.data);
    } else {
      store.setAvailableProviders([]);
    }
  } catch {
    store.setAvailableProviders([]);
  } finally {
    store.setLoadingProviders(false);
  }
}

export async function loadInsightsSession(projectId: string): Promise<void> {
  const result = await window.API.getInsightsSession(projectId);
  if (result.success && result.data) {
    useInsightsStore.getState().setSession(result.data);
  } else {
    useInsightsStore.getState().setSession(null);
  }
  // Also load the sessions list
  await loadInsightsSessions(projectId);
}

// `session-…` is addMessage's local placeholder, not a server id.
const serverId = (id?: string) => (id?.startsWith('session-') ? undefined : id);

/**
 * Resolves false when a conversation's first message was refused and taken back
 * while that conversation is still shown, so its composer can have the text.
 */
export function sendMessage(projectId: string, message: string, modelConfig?: InsightsModelConfig): Promise<boolean> {
  const store = useInsightsStore.getState();
  const session = store.session;

  // Add user message to session
  const userMessage: InsightsChatMessage = {
    id: `msg-${Date.now()}`,
    role: 'user',
    content: message,
    timestamp: new Date()
  };
  const first = !session?.messages.length;
  const rowBefore = store.sessions.find((s) => s.id === session?.id);
  store.addMessage(userMessage);
  // Taken after addMessage, which creates a session when there was none.
  const sentIn = useInsightsStore.getState().session?.id;

  // Clear pending and set status
  store.setPendingMessage('');
  store.clearStreamingContent();
  store.clearToolsUsed(); // Clear tools from previous response
  store.setLastMetrics(null); // Clear metrics from previous response
  store.setStatus({
    phase: 'thinking',
    message: 'Processing your message...'
  });

  // Use provided modelConfig, or fall back to session's config, or use defaults
  // Ensure provider and model are always set so the backend never gets undefined
  const configToUse = modelConfig || session?.modelConfig;
  const configWithProvider = {
    provider: 'claude' as const,
    model: DEFAULT_FEATURE_MODELS.insights,
    thinkingLevel: DEFAULT_FEATURE_THINKING.insights,
    ...configToUse,
  };

  // Send to main process
  return window.API.sendInsightsMessage(projectId, message, configWithProvider as InsightsModelConfig, serverId(session?.id))
    .then((result) => {
      if (result.success) return true;
      if (first && sentIn) {
        // Nothing was saved: take back the history row and the shown message.
        useInsightsStore.setState((state) => {
          const localSummaries = { ...state.localSummaries };
          delete localSummaries[sentIn];
          return {
            localSummaries,
            sessions: rowBefore
              ? state.sessions.map((s) => (s.id === sentIn ? rowBefore : s))
              : state.sessions.filter((s) => s.id !== sentIn),
            session: state.session?.id === sentIn ? { ...state.session, messages: [] } : state.session,
          };
        });
      }
      // Refused: no stream will follow. The status is shared, so after a project
      // or session change only clear "thinking" and toast the reason.
      const now = useInsightsStore.getState();
      if (useProjectStore.getState().selectedProjectId !== projectId || now.session?.id !== sentIn) {
        now.setStatus({ phase: 'idle', message: '' });
        toast({ variant: 'destructive', title: i18n.t('common:errors.requestRefused'), description: result.error });
        return true; // another conversation's composer must not get this text
      }
      now.setStatus({ phase: 'error', error: result.error });
      return !first;
    });
}

export async function stopMessage(projectId: string): Promise<void> {
  const store = useInsightsStore.getState();
  // A finished task answers success; a refusal means the reply is still running.
  const result = await window.API.stopInsightsMessage(projectId);
  if (!result.success) {
    toast({ variant: 'destructive', title: i18n.t('common:errors.requestRefused'), description: result.error });
    return;
  }
  // Finalize any partial streaming content
  store.setCurrentTool(null);
  store.finalizeStreamingMessage();
  store.setStatus({ phase: 'idle', message: '' });
}

export async function clearSession(projectId: string): Promise<void> {
  const result = await window.API.clearInsightsSession(projectId);
  if (result.success) {
    useInsightsStore.getState().clearSession();
    // Reload sessions list and current session
    await loadInsightsSession(projectId);
  }
}

export async function newSession(projectId: string): Promise<void> {
  const result = await window.API.newInsightsSession(projectId);
  if (result.success && result.data) {
    useInsightsStore.getState().setSession(result.data);
    // Reload sessions list
    await loadInsightsSessions(projectId);
  }
}

export async function switchSession(projectId: string, sessionId: string): Promise<void> {
  const result = await window.API.switchInsightsSession(projectId, sessionId);
  if (result.success && result.data) {
    useInsightsStore.getState().setSession(result.data);
    // Reset streaming state when switching sessions
    useInsightsStore.getState().clearStreamingContent();
    useInsightsStore.getState().clearToolsUsed();
    useInsightsStore.getState().setCurrentTool(null);
    useInsightsStore.getState().setStatus({ phase: 'idle', message: '' });
  }
}

export async function deleteSession(projectId: string, sessionId: string): Promise<boolean> {
  const result = await window.API.deleteInsightsSession(projectId, sessionId);
  if (result.success) {
    useInsightsStore.setState((state) => {
      const localSummaries = { ...state.localSummaries };
      delete localSummaries[sessionId];
      return { localSummaries, sessions: state.sessions.filter((s) => s.id !== sessionId) };
    });
    const data = result.data as { switchedTo?: string } | undefined;
    if (data?.switchedTo) {
      // Switch to the next available session
      await switchSession(projectId, data.switchedTo);
    } else {
      // No sessions remain — clear the view
      useInsightsStore.getState().clearSession();
    }
    // Reload sessions list
    await loadInsightsSessions(projectId);
    return true;
  }
  return false;
}

export async function renameSession(projectId: string, sessionId: string, newTitle: string): Promise<boolean> {
  const result = await window.API.renameInsightsSession(projectId, sessionId, newTitle);
  if (result.success) {
    // Reload sessions list to reflect the change
    await loadInsightsSessions(projectId);
    return true;
  }
  return false;
}

export async function updateModelConfig(projectId: string, sessionId: string, modelConfig: InsightsModelConfig): Promise<boolean> {
  const { session, sessions, setSession } = useInsightsStore.getState();
  // An unsaved session has nothing to patch: the first message carries the config.
  if (session?.id === sessionId && !session.messages.length && !sessions.some((s) => s.id === sessionId)) {
    setSession({ ...session, modelConfig });
    return true;
  }
  const result = await window.API.updateInsightsModelConfig(projectId, sessionId, modelConfig);
  if (result.success) {
    // Update local session state
    const store = useInsightsStore.getState();
    if (store.session?.id === sessionId) {
      store.setSession({
        ...store.session,
        modelConfig,
        updatedAt: new Date()
      });
    }
    // Reload sessions list to reflect the change
    await loadInsightsSessions(projectId);
    return true;
  }
  return false;
}

export async function createTaskFromSuggestion(
  projectId: string,
  title: string,
  description: string,
  metadata?: TaskMetadata
): Promise<Task | null> {
  const result = await window.API.createTaskFromInsights(
    projectId,
    title,
    description,
    metadata
  );

  if (result.success && result.data) {
    return result.data;
  }
  return null;
}

export async function generateTaskFromChat(
  projectId: string,
  modelConfig?: InsightsModelConfig,
  sessionId?: string
): Promise<{ title: string; description: string } | null> {
  const result = await window.API.generateTaskFromChat(projectId, modelConfig, serverId(sessionId));
  if (result.success && result.data) {
    return result.data;
  }
  return null;
}

// IPC listener setup - call this once when the app initializes
export function setupInsightsListeners(): () => void {
  const store = useInsightsStore.getState;

  // Listen for streaming chunks
  const unsubStreamChunk = window.API.onInsightsStreamChunk(
    (_projectId, chunk: InsightsStreamChunk) => {
      // Ignore events from the generate-task sentinel to avoid polluting the chat
      if (_projectId.startsWith('__gen_task_')) return;
      switch (chunk.type) {
        case 'text':
          if (chunk.content) {
            store().appendStreamingContent(chunk.content);
            store().setCurrentTool(null); // Clear tool when receiving text
            store().setStatus({
              phase: 'streaming',
              message: 'Receiving response...'
            });
          }
          break;
        case 'tool_start':
          if (chunk.tool) {
            store().setCurrentTool({
              name: chunk.tool.name,
              input: chunk.tool.input
            });
            // Record this tool usage for history
            store().addToolUsage({
              name: chunk.tool.name,
              input: chunk.tool.input
            });
            store().setStatus({
              phase: 'streaming',
              message: `Using ${chunk.tool.name}...`
            });
          }
          break;
        case 'tool_end':
          store().setCurrentTool(null);
          break;
        case 'task_suggestion':
          // Finalize the message with task suggestion
          store().setCurrentTool(null);
          store().finalizeStreamingMessage(chunk.suggestedTask);
          break;
        case 'done':
          // Capture metrics from the done event (if available)
          if (chunk.metrics) {
            store().setLastMetrics(chunk.metrics);
          }
          // Finalize any remaining content
          store().setCurrentTool(null);
          store().finalizeStreamingMessage();
          store().setStatus({
            phase: 'complete',
            message: ''
          });
          break;
        case 'error':
          store().setCurrentTool(null);
          store().setStatus({
            phase: 'error',
            error: chunk.error
          });
          break;
      }
    }
  );

  // Listen for status updates
  const unsubStatus = window.API.onInsightsStatus((_projectId, status) => {
    store().setStatus(status);
  });

  // Listen for errors
  const unsubError = window.API.onInsightsError((_projectId, error) => {
    store().setStatus({
      phase: 'error',
      error
    });
  });

  // Return cleanup function
  return () => {
    unsubStreamChunk();
    unsubStatus();
    unsubError();
  };
}
