import { create } from 'zustand';
import type { Task, TaskStatus, ImplementationPlan, Subtask, TaskMetadata, ExecutionProgress, ExecutionPhase, ReviewReason, TaskDraft, SubtaskStatus } from '../shared/types';
import { useProjectStore } from './project-store';
import { PR_STATE_REVIEW_REASONS } from '../shared/constants';

// Fields that can be included in a full task update from WebSocket events
export interface TaskFullUpdate {
  taskId: string;
  executionProgress?: Partial<ExecutionProgress>;
  subtasks?: Subtask[];
  subtasksCompleted?: number;
  subtasksTotal?: number;
  status?: TaskStatus;
  reviewReason?: ReviewReason;
  phase?: ExecutionPhase;
  title?: string;
  description?: string;
}

interface TaskState {
  tasks: Task[];
  selectedTaskId: string | null;
  isLoading: boolean;
  error: string | null;

  // Actions
  setTasks: (tasks: Task[]) => void;
  addTask: (task: Task) => void;
  updateTask: (taskId: string, updates: Partial<Task>) => void;
  updateTaskFull: (update: TaskFullUpdate) => void;
  updateTaskStatus: (taskId: string, status: TaskStatus, reviewReason?: ReviewReason) => void;
  updateTaskFromPlan: (taskId: string, plan: ImplementationPlan) => void;
  updateExecutionProgress: (taskId: string, progress: Partial<ExecutionProgress>) => void;
  updateSubtaskStatuses: (taskId: string, subtaskUpdates: { id: string; status: string; title?: string }[]) => void;
  updateSingleSubtaskStatus: (taskId: string, subtaskId: string, status: string) => void;
  appendLog: (taskId: string, log: string) => void;
  batchAppendLogs: (taskId: string, logs: string[]) => void;
  selectTask: (taskId: string | null) => void;
  setLoading: (loading: boolean) => void;
  setError: (error: string | null) => void;
  clearTasks: () => void;

  // Selectors
  getSelectedTask: () => Task | undefined;
  getTasksByStatus: (status: TaskStatus) => Task[];
}

/**
 * Helper to find task index by id or specId.
 * Returns -1 if not found.
 */
function findTaskIndex(tasks: Task[], taskId: string): number {
  return tasks.findIndex((t) => t.id === taskId || t.specId === taskId);
}

/**
 * Helper to update a single task efficiently.
 * Uses slice instead of map to avoid iterating all tasks.
 *
 * REACTIVITY NOTE: This function returns a NEW array reference when a task is updated,
 * which is critical for React/Zustand reactivity. Components that select `state.tasks`
 * will re-render when this returns a new array. The selectedTask derivation in App.tsx
 * depends on this behavior to provide live updates to TaskDetailModal.
 */
function updateTaskAtIndex(tasks: Task[], index: number, updater: (task: Task) => Task): Task[] {
  if (index < 0 || index >= tasks.length) return tasks;

  const updatedTask = updater(tasks[index]);

  // If the task reference didn't change, return original array
  if (updatedTask === tasks[index]) {
    return tasks;
  }

  // Create new array with only the changed task replaced
  const newTasks = [...tasks];
  newTasks[index] = updatedTask;

  return newTasks;
}

export const useTaskStore = create<TaskState>((set, get) => ({
  tasks: [],
  selectedTaskId: null,
  isLoading: false,
  error: null,

  setTasks: (tasks) => { set({ tasks }); },

  addTask: (task) =>
    { set((state) => ({
      tasks: [...state.tasks, task]
    })); },

  updateTask: (taskId, updates) =>
    { set((state) => {
      const index = findTaskIndex(state.tasks, taskId);
      if (index === -1) return state;

      return {
        tasks: updateTaskAtIndex(state.tasks, index, (t) => ({ ...t, ...updates }))
      };
    }); },

  // Handle complete task data updates from WebSocket events
  // This action merges all provided fields efficiently in a single state update
  updateTaskFull: (update) =>
    { set((state) => {
      const index = findTaskIndex(state.tasks, update.taskId);
      if (window.DEBUG) {
        console.log('[task-store] updateTaskFull:', update.taskId, 'found index:', index);
      }
      if (index === -1) {
        if (window.DEBUG) {
          console.log('[task-store] Task not found for full update! Available IDs:', state.tasks.map(t => ({ id: t.id, specId: t.specId })));
        }
        return state;
      }

      return {
        tasks: updateTaskAtIndex(state.tasks, index, (t) => {
          // Build the updated task with all provided fields
          const updates: Partial<Task> = {};

          // Update status if provided
          if (update.status !== undefined) {
            updates.status = update.status;
          }

          // Update reviewReason if provided
          if (update.reviewReason !== undefined) {
            updates.reviewReason = update.reviewReason;
          }

          // Update title if provided
          if (update.title !== undefined) {
            updates.title = update.title;
          }

          // Update description if provided
          if (update.description !== undefined) {
            updates.description = update.description;
          }

          // Update subtasks if provided
          if (update.subtasks !== undefined) {
            updates.subtasks = update.subtasks;
          }

          // Build execution progress update if any progress fields are provided
          if (update.executionProgress !== undefined || update.phase !== undefined ||
              update.subtasksCompleted !== undefined || update.subtasksTotal !== undefined) {
            const existingProgress = t.executionProgress || {
              phase: 'idle' as ExecutionPhase,
              phaseProgress: 0,
              overallProgress: 0,
              sequenceNumber: 0
            };

            updates.executionProgress = {
              ...existingProgress,
              ...(update.executionProgress || {}),
              // Override phase if explicitly provided at top level
              ...(update.phase !== undefined ? { phase: update.phase } : {})
            };
            // Note: subtasksCompleted and subtasksTotal from WebSocket events are
            // informational only - actual counts are computed from the subtasks array
          }

          // Only update if there are actual changes
          if (Object.keys(updates).length === 0) {
            return t;
          }

          if (window.DEBUG) {
            console.log('[task-store] Applying full update:', updates);
          }

          return {
            ...t,
            ...updates,
            updatedAt: new Date()
          };
        })
      };
    }); },

  updateTaskStatus: (taskId, incoming, reviewReason) =>
    { set((state) => {
      // The server announces a parked build as status 'queued', which is no column:
      // the card stays in Backlog with a flag (#2448).
      const queued = (incoming as string) === 'queued';
      const status: TaskStatus = queued ? 'backlog' : incoming;
      const index = findTaskIndex(state.tasks, taskId);
      if (window.DEBUG) {
        console.log('[task-store] updateTaskStatus:', taskId, 'new status:', status, 'reviewReason:', reviewReason, 'found index:', index);
      }
      if (index === -1) {
        if (window.DEBUG) {
          console.log('[task-store] Task not found! Available task IDs:', state.tasks.map(t => t.id));
        }
        return state;
      }

      return {
        tasks: updateTaskAtIndex(state.tasks, index, (t) => {
          if (window.DEBUG) {
            console.log('[task-store] Updating task status from', t.status, 'to', status);
          }
          // Determine execution progress based on status transition
          let executionProgress = t.executionProgress;

          if (status === 'backlog') {
            // When status goes to backlog, reset execution progress to idle
            // This ensures the planning/coding animation stops when task is stopped
            executionProgress = { phase: 'idle' as ExecutionPhase, phaseProgress: 0, overallProgress: 0 };
          } else if (status === 'in_progress' && !t.executionProgress?.phase) {
            // When starting a task and no phase is set yet, default to planning
            // This prevents the "no active phase" UI state during startup race condition
            executionProgress = { phase: 'planning' as ExecutionPhase, phaseProgress: 0, overallProgress: 0 };
          } else if (status === 'done') {
            // When task completes, set phase to 'complete'
            // This ensures phase badges update to complete without page refresh
            executionProgress = {
              ...(t.executionProgress || { phaseProgress: 100, overallProgress: 100, sequenceNumber: 0 }),
              phase: 'complete' as ExecutionPhase,
              phaseProgress: 100,
              overallProgress: 100
            };
          } else if (status === 'human_review') {
            // When transitioning to human_review, check the review reason
            // Use provided reviewReason or fall back to existing task reviewReason
            const effectiveReviewReason = reviewReason ?? t.reviewReason;
            if (effectiveReviewReason === 'completed') {
              // Task finished successfully, set phase to 'complete'
              executionProgress = {
                ...(t.executionProgress || { phaseProgress: 100, overallProgress: 100, sequenceNumber: 0 }),
                phase: 'complete' as ExecutionPhase,
                phaseProgress: 100,
                overallProgress: 100
              };
            } else if (effectiveReviewReason === 'handed_to_tfactory') {
              // Nothing is building: drop the phase the optimistic start set.
              executionProgress = { phase: 'idle' as ExecutionPhase, phaseProgress: 0, overallProgress: 0 };
            } else if (effectiveReviewReason === 'plan_review') {
              // Task is waiting for plan approval, set phase to 'plan_review'
              executionProgress = {
                ...(t.executionProgress || { phaseProgress: 0, overallProgress: 15, sequenceNumber: 0 }),
                phase: 'plan_review' as ExecutionPhase,
                phaseProgress: 100,  // Planning is complete
                overallProgress: 15  // At the plan_review weight point
              };
            }
          }

          // Update reviewReason if provided. A queued retry drops the last run's reason,
          // as the server does; 'errors' would file the card under Failed.
          const keptReason = queued ? undefined : t.reviewReason;
          const updatedReviewReason = reviewReason !== undefined ? reviewReason : keptReason;

          return { ...t, status, queued, executionProgress, reviewReason: updatedReviewReason, updatedAt: new Date() };
        })
      };
    }); },

  updateTaskFromPlan: (taskId, plan) =>
    { set((state) => {
      const index = findTaskIndex(state.tasks, taskId);
      if (index === -1) return state;

      // Guard against malformed plan data
      if (!plan || !plan.phases || !Array.isArray(plan.phases)) {
        return state;
      }

      return {
        tasks: updateTaskAtIndex(state.tasks, index, (t) => {
          const subtasks: Subtask[] = plan.phases.flatMap((phase) =>
            (phase.subtasks || []).map((subtask) => ({
              id: subtask.id,
              title: subtask.description,
              description: subtask.description,
              status: subtask.status,
              files: [],
              verification: subtask.verification as Subtask['verification']
            }))
          );

          const allCompleted = subtasks.every((s) => s.status === 'completed');
          const anyFailed = subtasks.some((s) => s.status === 'failed');
          const anyInProgress = subtasks.some((s) => s.status === 'in_progress');
          const anyCompleted = subtasks.some((s) => s.status === 'completed');

          let status: TaskStatus = t.status;
          let reviewReason: ReviewReason | undefined = t.reviewReason;

          // RACE CONDITION FIX: Don't let stale plan data override status during active execution
          const activePhases: ExecutionPhase[] = ['planning', 'plan_review', 'coding', 'qa_review', 'qa_fixing'];
          const isInActivePhase = t.executionProgress?.phase && activePhases.includes(t.executionProgress.phase);

          // A queued card's plan is the last run's; only the server moves it.
          if (!isInActivePhase && !t.queued) {
            if (allCompleted) {
              status = 'ai_review';
            } else if (anyFailed) {
              status = 'human_review';
              reviewReason = 'errors';
            } else if (anyInProgress || anyCompleted) {
              status = 'in_progress';
            }
          }

          return {
            ...t,
            title: plan.feature || t.title,
            subtasks,
            status,
            reviewReason,
            updatedAt: new Date()
          };
        })
      };
    }); },

  updateExecutionProgress: (taskId, progress) =>
    { set((state) => {
      const index = findTaskIndex(state.tasks, taskId);
      // Debug logging (uncomment to trace progress updates)
      // console.log('[task-store] updateExecutionProgress:', taskId, 'progress:', progress, 'found index:', index);
      if (index === -1) {
        // console.log('[task-store] Task not found for progress update! Available IDs:', state.tasks.map(t => ({ id: t.id, specId: t.specId })));
        return state;
      }

      return {
        tasks: updateTaskAtIndex(state.tasks, index, (t) => {
          const existingProgress = t.executionProgress || {
            phase: 'idle' as ExecutionPhase,
            phaseProgress: 0,
            overallProgress: 0,
            sequenceNumber: 0
          };

          // #2448: a queued task runs nothing, so this is a late event of its last
          // run. The queue sends a status event when it starts the build.
          if (t.queued) return t;

          const incomingSeq = progress.sequenceNumber ?? 0;
          const currentSeq = existingProgress.sequenceNumber ?? 0;
          if (incomingSeq > 0 && currentSeq > 0 && incomingSeq < currentSeq) {
            // console.log('[task-store] Skipping out-of-order update:', { incomingSeq, currentSeq });
            return t; // Skip out-of-order update
          }

          // Only update updatedAt on phase transitions (not on every progress tick)
          // This prevents unnecessary re-renders from the memo comparator
          const phaseChanged = progress.phase && progress.phase !== existingProgress.phase;

          // console.log('[task-store] Applying progress update:', {
          //   taskId: t.specId,
          //   oldProgress: existingProgress.overallProgress,
          //   newProgress: progress.overallProgress,
          //   phaseChanged
          // });

          return {
            ...t,
            executionProgress: {
              ...existingProgress,
              ...progress
            },
            // Only set updatedAt on phase changes to reduce re-renders
            ...(phaseChanged ? { updatedAt: new Date() } : {})
          };
        })
      };
    }); },

  updateSubtaskStatuses: (taskId, subtaskUpdates) =>
    { set((state) => {
      const index = findTaskIndex(state.tasks, taskId);
      if (index === -1) return state;

      return {
        tasks: updateTaskAtIndex(state.tasks, index, (t) => {
          // If task has no subtasks yet but update provides them, create them
          if (t.subtasks.length === 0 && subtaskUpdates.length > 0) {
            return {
              ...t,
              subtasks: subtaskUpdates.map(u => ({
                id: u.id,
                title: u.title || u.id,
                description: u.title || u.id,
                status: u.status as SubtaskStatus,
                files: [],
                verification: undefined
              })),
              updatedAt: new Date()
            };
          }

          // Otherwise, update existing subtask statuses
          return {
            ...t,
            subtasks: t.subtasks.map(s => {
              const update = subtaskUpdates.find(u => u.id === s.id);
              return update ? { ...s, status: update.status as SubtaskStatus } : s;
            }),
            updatedAt: new Date()
          };
        })
      };
    }); },

  // Update a single subtask status - more efficient for granular WebSocket events
  updateSingleSubtaskStatus: (taskId, subtaskId, status) =>
    { set((state) => {
      const index = findTaskIndex(state.tasks, taskId);
      if (index === -1) return state;

      return {
        tasks: updateTaskAtIndex(state.tasks, index, (t) => {
          // Find the subtask to update
          const subtaskIndex = t.subtasks.findIndex(s => s.id === subtaskId);
          if (subtaskIndex === -1) return t;

          // Only update if status actually changed
          if (t.subtasks[subtaskIndex].status === status) return t;

          // Create new subtasks array with updated subtask
          const newSubtasks = [...t.subtasks];
          newSubtasks[subtaskIndex] = { ...newSubtasks[subtaskIndex], status: status as SubtaskStatus };

          return {
            ...t,
            subtasks: newSubtasks,
            updatedAt: new Date()
          };
        })
      };
    }); },

  appendLog: (taskId, log) =>
    { set((state) => {
      const index = findTaskIndex(state.tasks, taskId);
      if (index === -1) return state;

      return {
        tasks: updateTaskAtIndex(state.tasks, index, (t) => ({
          ...t,
          logs: [...(t.logs || []), log]
        }))
      };
    }); },

  // Batch append multiple logs at once (single state update instead of N updates)
  batchAppendLogs: (taskId, logs) =>
    { set((state) => {
      if (logs.length === 0) return state;
      const index = findTaskIndex(state.tasks, taskId);
      if (index === -1) return state;

      return {
        tasks: updateTaskAtIndex(state.tasks, index, (t) => ({
          ...t,
          logs: [...(t.logs || []), ...logs]
        }))
      };
    }); },

  selectTask: (taskId) => { set({ selectedTaskId: taskId }); },

  setLoading: (isLoading) => { set({ isLoading }); },

  setError: (error) => { set({ error }); },

  clearTasks: () => { set({ tasks: [], selectedTaskId: null }); },

  getSelectedTask: () => {
    const state = get();
    return state.tasks.find((t) => t.id === state.selectedTaskId);
  },

  getTasksByStatus: (status) => {
    const state = get();
    return state.tasks.filter((t) => t.status === status);
  }
}));

let latestTasksRequest = 0;

// The running load. Calls for the same project join it and ask for one follow-up GET,
// so calls made during one GET share one follow-up and no caller gets an answer older than its call.
let runningTasksLoad: { projectId: string; request: number; rerun: boolean; promise: Promise<void> } | null = null;

/**
 * Load tasks for a project
 */

export function loadTasks(projectId: string): Promise<void> {
  const running = runningTasksLoad;
  if (running && running.projectId === projectId && running.request === latestTasksRequest) {
    running.rerun = true;
    return running.promise;
  }
  const load = { projectId, request: 0, rerun: false, promise: Promise.resolve() };
  runningTasksLoad = load;
  load.promise = (async () => {
    for (;;) {
      load.request = ++latestTasksRequest;
      await fetchTasks(projectId, load.request);
      if (!load.rerun || load.request !== latestTasksRequest) break;
      load.rerun = false;
    }
    // Clear here, in the same synchronous step as the loop exit, not in .finally():
    // a caller arriving after the last GET must start a new load, not join a finished one.
    if (runningTasksLoad === load) runningTasksLoad = null;
  })();
  return load.promise;
}

// Never throws: a rejection would reject the shared promise for every joined caller.
async function fetchTasks(projectId: string, request: number): Promise<void> {
  const store = useTaskStore.getState();
  store.setLoading(true);
  store.setError(null);

  try {
    const result = await window.API.getTasks(projectId);
    // A newer project switch superseded this request: never overwrite its tasks.
    if (request !== latestTasksRequest) return;
    if (result.success && result.data) {
      store.setTasks(result.data);
    } else {
      store.setError(result.error || 'Failed to load tasks');
    }
  } catch (error) {
    if (request === latestTasksRequest) store.setError(error instanceof Error ? error.message : 'Unknown error');
  } finally {
    if (request === latestTasksRequest) store.setLoading(false);
    // Clear project switching state
    useProjectStore.getState().clearSwitchingState();
  }
}

export async function loadFleetTasks(projectIds: string[]): Promise<void> {
  const request = ++latestTasksRequest;
  const store = useTaskStore.getState();
  store.setLoading(true);
  store.setError(null);
  try {
    const results = await Promise.all(projectIds.map((id) => window.API.getTasks(id)));
    if (request !== latestTasksRequest) return;
    const failed = results.find((result) => !result.success);
    if (failed) store.setError(failed.error || 'Failed to load tasks');
    else store.setTasks(results.flatMap((result) => result.data ?? []));
  } catch (error) {
    if (request === latestTasksRequest) store.setError(error instanceof Error ? error.message : 'Unknown error');
  } finally {
    if (request === latestTasksRequest) store.setLoading(false);
  }
}

export function clearLoadedTasks(): void {
  ++latestTasksRequest;
  useTaskStore.getState().clearTasks();
}

/**
 * Create a new task
 */
export async function createTask(
  projectId: string,
  title: string,
  description: string,
  metadata?: TaskMetadata
): Promise<Task | null> {
  const store = useTaskStore.getState();

  try {
    if (window.DEBUG) {
      console.log('[createTask] Calling API with:', { projectId, title, description, metadata });
    }
    const result = await window.API.createTask(projectId, title, description, metadata);
    if (window.DEBUG) {
      console.log('[createTask] API result:', result);
    }
    if (result.success && result.data) {
      store.addTask(result.data);
      return result.data;
    } else {
      if (window.DEBUG) {
        console.error('[createTask] Failed:', result.error);
      }
      store.setError(result.error || 'Failed to create task');
      return null;
    }
  } catch (error) {
    if (window.DEBUG) {
      console.error('[createTask] Exception:', error);
    }
    store.setError(error instanceof Error ? error.message : 'Unknown error');
    return null;
  }
}

// A queued card sits in Backlog with a flag. Restoring its column alone would drop the flag.
const statusBefore = (task?: Task) => (task?.queued ? 'queued' : task?.status) as TaskStatus | undefined;

// The server keeps a queued task's place on a move to in_progress (#2442): the card stays put.
const keepsQueuedPlace = (task: Task | undefined, status: TaskStatus) => Boolean(task?.queued) && status === 'in_progress';

/**
 * What the server says while a request is in flight is newer than its answer
 * `queued`: the build may have started or failed meanwhile (#2476).
 */
function watchStatus(taskId: string, task: Task | undefined) {
  let announced: string | undefined;
  const stop = window.API.onTaskStatusChange?.((id, status) => {
    if (id === taskId || id === task?.id) announced = status;
  });
  return {
    outdates: (answer: string) => answer === 'queued' && (announced ?? answer) !== answer,
    latest: () => announced as TaskStatus | undefined,
    stop: () => stop?.()
  };
}

/**
 * Start a task - updates status to in_progress and starts execution
 */
export async function startTask(taskId: string, options?: { parallel?: boolean; workers?: number }): Promise<void> {
  const store = useTaskStore.getState();
  const task = store.tasks.find(t => t.id === taskId || t.specId === taskId);
  const previousStatus = task?.status || 'backlog';

  // Optimistically update local state to in_progress
  if (!keepsQueuedPlace(task, 'in_progress')) store.updateTaskStatus(taskId, 'in_progress');

  // Persist status change to backend
  let statusUpdated = false;
  let watch: ReturnType<typeof watchStatus> | undefined;
  try {
    const statusResult = await window.API.updateTaskStatus(taskId, 'in_progress');
    if (!statusResult.success) throw new Error(statusResult.error || 'Failed to update task status');
    statusUpdated = true;
    watch = watchStatus(taskId, task);
    const startResult = await window.API.startTask(taskId, options);
    if (!startResult.success) throw new Error(startResult.error || 'Failed to start task');
    // Parked at the build cap: show it now, the status event may not arrive.
    const answer = startResult as { status?: string; reviewReason?: ReviewReason; reviewDetail?: string; routed_to?: string };
    if (answer.status === 'queued' && !watch.outdates('queued')) {
      store.updateTaskStatus(taskId, 'queued' as TaskStatus);
    } else if (answer.routed_to === 'tfactory' && answer.status) {
      // Handed to TFactory instead of built: no AIFactory build is running.
      store.updateTaskStatus(taskId, answer.status as TaskStatus, answer.reviewReason);
      // Also drops the sentence an earlier hand-over left.
      store.updateTask(taskId, { reviewDetail: answer.reviewDetail });
    }
  } catch (error) {
    // A queued task wrote no status, and moving it to backlog would take it out of the queue.
    // A card that was already In progress is the server's to move: it gives back
    // one that a failed TFactory hand-over left with nothing running (#2497).
    const wasInProgress = previousStatus === 'in_progress';
    if (statusUpdated && !task?.queued && !wasInProgress) await window.API.updateTaskStatus(taskId, previousStatus).catch(() => undefined);
    // Rollback on failure - restore previous status
    store.updateTaskStatus(taskId, (wasInProgress ? watch?.latest() : undefined) ?? statusBefore(task) ?? previousStatus);
    // A refusal's body does not reach the page: unannounced, ask where the card is.
    if (wasInProgress && task && !watch?.latest()) void loadTasks(task.projectId);
    if (window.DEBUG) {
      console.error('Failed to persist task status:', error);
    }
    throw error; // Re-throw so caller can handle
  } finally {
    watch?.stop();
  }

}

/**
 * Stop a task
 */
export async function stopTask(taskId: string): Promise<void> {
  const store = useTaskStore.getState();
  const previous = store.tasks.find(t => t.id === taskId || t.specId === taskId);
  const previousStatus = previous?.status || 'in_progress';

  // Update local state to backlog (task is being stopped)
  store.updateTaskStatus(taskId, 'backlog');

  // Tell backend to stop the task
  try {
    const result = await window.API.stopTask(taskId);
    if (!result.success) throw new Error(result.error || 'Failed to stop task');
  } catch (error) {
    store.updateTaskStatus(taskId, statusBefore(previous) ?? previousStatus);
    throw error;
  }
}

/**
 * Submit review for a task
 */
export async function submitReview(
  taskId: string,
  approved: boolean,
  feedback?: string
): Promise<boolean> {
  const store = useTaskStore.getState();

  try {
    const result = await window.API.submitReview(taskId, approved, feedback);
    if (result.success) {
      if (approved) {
        store.updateTaskStatus(taskId, 'done');
      } else {
        // On rejection: reset to in_progress and clear reviewReason
        // Also reset execution progress to start fresh
        store.updateTask(taskId, {
          status: 'in_progress',
          reviewReason: undefined,
          executionProgress: {
            phase: 'planning',
            phaseProgress: 0,
            overallProgress: 0
          }
        });
      }
      return true;
    }
    return false;
  } catch {
    return false;
  }
}

/**
 * Update task status and persist to file
 */
export async function persistTaskStatus(
  taskId: string,
  status: TaskStatus,
  options?: { force?: boolean }
): Promise<boolean> {
  const store = useTaskStore.getState();
  const task = store.tasks.find(t => t.id === taskId || t.specId === taskId);
  const previousStatus = statusBefore(task);

  try {
    // Update local state first for immediate feedback
    if (!keepsQueuedPlace(task, status)) store.updateTaskStatus(taskId, status);

    // Persist to file
    const result = await window.API.updateTaskStatus(taskId, status, options);
    if (!result.success) {
      if (previousStatus) store.updateTaskStatus(taskId, previousStatus);
      console.error('Failed to persist task status:', result.error);
      return false;
    }
    // The flag was stale: the server moved the task instead of keeping its place.
    const moved = (result.data as { status?: TaskStatus } | undefined)?.status;
    if (keepsQueuedPlace(task, status) && moved === 'in_progress') store.updateTaskStatus(taskId, moved);
    return true;
  } catch (error) {
    if (previousStatus) store.updateTaskStatus(taskId, previousStatus);
    console.error('Error persisting task status:', error);
    return false;
  }
}

/**
 * Update task title/description/metadata and persist to file
 */
export async function persistUpdateTask(
  taskId: string,
  updates: { title?: string; description?: string; metadata?: Partial<TaskMetadata> }
): Promise<boolean> {
  const store = useTaskStore.getState();

  try {
    // Call the IPC to persist changes to spec files
    const result = await window.API.updateTask(taskId, updates);

    if (result.success && result.data) {
      // Update local state with the returned task data
      store.updateTask(taskId, {
        title: result.data.title,
        description: result.data.description,
        metadata: result.data.metadata,
        updatedAt: new Date()
      });
      return true;
    }

    console.error('Failed to persist task update:', result.error);
    return false;
  } catch (error) {
    console.error('Error persisting task update:', error);
    return false;
  }
}

/**
 * Check if a task has an active running process
 */
export async function checkTaskRunning(taskId: string): Promise<boolean> {
  try {
    const result = await window.API.checkTaskRunning(taskId);
    return result.success && result.data === true;
  } catch (error) {
    console.error('Error checking task running status:', error);
    return false;
  }
}

/**
 * Recover a stuck task (status shows in_progress but no process running)
 * @param taskId - The task ID to recover
 * @param options - Recovery options (autoRestart defaults to true)
 */
export async function recoverStuckTask(
  taskId: string,
  options: { targetStatus?: TaskStatus; autoRestart?: boolean } = { autoRestart: true }
): Promise<{ success: boolean; message: string; autoRestarted?: boolean; autoRestartError?: string | null }> {
  const store = useTaskStore.getState();
  const watch = watchStatus(taskId, store.tasks.find(t => t.id === taskId || t.specId === taskId));

  try {
    const result = await window.API.recoverStuckTask(taskId, options);

    if (result.success && result.data) {
      // Update local state
      if (!watch.outdates(result.data.newStatus)) {
        store.updateTaskStatus(taskId, result.data.newStatus, result.data.reviewReason ?? undefined);
      }
      return {
        success: true,
        message: result.data.message,
        autoRestarted: result.data.autoRestarted,
        autoRestartError: result.data.autoRestartError
      };
    }

    return {
      success: false,
      message: result.error || 'Failed to recover task'
    };
  } catch (error) {
    console.error('Error recovering stuck task:', error);
    return {
      success: false,
      message: error instanceof Error ? error.message : 'Unknown error'
    };
  } finally {
    watch.stop();
  }
}

/**
 * Delete a task and its spec directory
 */
export async function deleteTask(
  taskId: string
): Promise<{ success: boolean; error?: string }> {
  const store = useTaskStore.getState();

  try {
    const result = await window.API.deleteTask(taskId);

    if (result.success) {
      // Remove from local state
      store.setTasks(store.tasks.filter(t => t.id !== taskId && t.specId !== taskId));
      // Clear selection if this task was selected
      if (store.selectedTaskId === taskId) {
        store.selectTask(null);
      }
      return { success: true };
    }

    return {
      success: false,
      error: result.error || 'Failed to delete task'
    };
  } catch (error) {
    console.error('Error deleting task:', error);
    return {
      success: false,
      error: error instanceof Error ? error.message : 'Unknown error'
    };
  }
}

/**
 * Archive tasks
 * Marks tasks as archived by adding archivedAt timestamp to metadata
 */
export async function archiveTasks(
  projectId: string,
  taskIds: string[],
  version?: string
): Promise<{ success: boolean; error?: string }> {
  try {
    const result = await window.API.archiveTasks(projectId, taskIds, version);

    if (result.success) {
      for (const taskId of taskIds) {
        const task = useTaskStore.getState().tasks.find((item) => item.id === taskId && item.projectId === projectId);
        if (task) useTaskStore.getState().updateTask(taskId, { metadata: { ...task.metadata, archivedAt: new Date().toISOString() } });
      }
      return { success: true };
    }

    return {
      success: false,
      error: result.error || 'Failed to archive tasks'
    };
  } catch (error) {
    console.error('Error archiving tasks:', error);
    return {
      success: false,
      error: error instanceof Error ? error.message : 'Unknown error'
    };
  }
}

// ============================================
// Task Creation Draft Management
// ============================================

const DRAFT_KEY_PREFIX = 'task-creation-draft';

/**
 * Get the localStorage key for a project's draft
 */
function getDraftKey(projectId: string): string {
  return `${DRAFT_KEY_PREFIX}-${projectId}`;
}

/**
 * Save a task creation draft to localStorage
 * Note: For large images, we only store thumbnails in the draft to avoid localStorage limits
 */
export function saveDraft(draft: TaskDraft): void {
  try {
    const key = getDraftKey(draft.projectId);
    // Create a copy with thumbnails only to avoid localStorage size limits
    const draftToStore = {
      ...draft,
      images: draft.images.map(img => ({
        ...img,
        data: undefined // Don't store full image data in localStorage
      })),
      savedAt: new Date().toISOString()
    };
    localStorage.setItem(key, JSON.stringify(draftToStore));
  } catch (error) {
    console.error('Failed to save draft:', error);
  }
}

/**
 * Load a task creation draft from localStorage
 */
export function loadDraft(projectId: string): TaskDraft | null {
  try {
    const key = getDraftKey(projectId);
    const stored = localStorage.getItem(key);
    if (!stored) return null;

    const draft = JSON.parse(stored);
    // Convert savedAt back to Date
    draft.savedAt = new Date(draft.savedAt);
    return draft as TaskDraft;
  } catch (error) {
    console.error('Failed to load draft:', error);
    return null;
  }
}

/**
 * Clear a task creation draft from localStorage
 */
export function clearDraft(projectId: string): void {
  try {
    const key = getDraftKey(projectId);
    localStorage.removeItem(key);
  } catch (error) {
    console.error('Failed to clear draft:', error);
  }
}

/**
 * Check if a draft exists for a project
 */
export function hasDraft(projectId: string): boolean {
  const key = getDraftKey(projectId);
  return localStorage.getItem(key) !== null;
}

/**
 * Check if a draft has any meaningful content (title, description, or images)
 */
export function isDraftEmpty(draft: TaskDraft | null): boolean {
  if (!draft) return true;
  return (
    !draft.title.trim() &&
    !draft.description.trim() &&
    draft.images.length === 0 &&
    !draft.category &&
    !draft.priority &&
    !draft.complexity &&
    !draft.impact &&
    (!draft.mode || draft.mode === 'full')
  );
}

// ============================================
// GitHub Issue Linking Helpers
// ============================================

/**
 * Find a task by GitHub issue number
 * Used to check if a task already exists for a GitHub issue
 */
export function getTaskByGitHubIssue(issueNumber: number): Task | undefined {
  const store = useTaskStore.getState();
  return store.tasks.find(t => t.metadata?.githubIssueNumber === issueNumber);
}

// ============================================
// Task State Detection Helpers
// ============================================

/**
 * Check if a task is in human_review but has no completed subtasks.
 * This indicates the task crashed/exited before implementation completed
 * and should be resumed rather than reviewed.
 *
 * Returns false for plan_review tasks since they legitimately have 0 completed
 * subtasks (waiting for plan approval before implementation starts).
 */
export function isIncompleteHumanReview(task: Task): boolean {
  if (task.status !== 'human_review') return false;

  // Plan review tasks legitimately have 0 completed subtasks - they're waiting for approval
  if (task.reviewReason === 'plan_review' || task.reviewReason === 'needs_input' || task.reviewReason === 'approval_rejected') return false;
  // AIFactory built nothing for it: there is nothing to resume (#2497).
  if (task.reviewReason === 'handed_to_tfactory') return false;

  // The merger recorded the PR state: the PR, not the subtask count, says
  // what this task needs (Factory#2586). "Needs resume" would be wrong advice.
  if (task.reviewReason && PR_STATE_REVIEW_REASONS.has(task.reviewReason)) return false;

  // If no subtasks defined, task hasn't been planned yet (shouldn't be in human_review)
  if (!task.subtasks || task.subtasks.length === 0) return true;

  // Check if any subtasks are completed
  const completedSubtasks = task.subtasks.filter(s => s.status === 'completed').length;

  // If 0 completed subtasks, this task crashed before implementation
  return completedSubtasks === 0;
}

/**
 * Get the count of completed subtasks for a task
 */
export function getCompletedSubtaskCount(task: Task): number {
  if (!task.subtasks || task.subtasks.length === 0) return 0;
  return task.subtasks.filter(s => s.status === 'completed').length;
}

/**
 * Get task progress info
 */
export function getTaskProgress(task: Task): { completed: number; total: number; percentage: number } {
  const total = task.subtasks?.length || 0;
  const completed = task.subtasks?.filter(s => s.status === 'completed').length || 0;
  const percentage = total > 0 ? Math.round((completed / total) * 100) : 0;
  return { completed, total, percentage };
}
