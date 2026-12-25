/** @vitest-environment jsdom */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { recoverStuckTask, startTask, useTaskStore } from './task-store';
import type { Task } from '../shared/types';

const task: Task = {
  id: 'alpha:1', specId: '1', projectId: 'alpha', title: 'a', description: '', status: 'backlog',
  subtasks: [], logs: [], createdAt: new Date(), updatedAt: new Date(),
};

// Start answers 'queued' after the server has already sent `events`.
async function startWith(events: string[], from = 'alpha:1') {
  let send: (id: string, status: string) => void = () => undefined;
  const off = vi.fn();
  window.API = {
    updateTaskStatus: vi.fn().mockResolvedValue({ success: true }),
    onTaskStatusChange: (callback: typeof send) => { send = callback; return off; },
    startTask: async () => {
      for (const status of events) {
        send(from, status);
        useTaskStore.getState().updateTaskStatus(from, status as Task['status']);
      }
      return { success: true, status: 'queued' };
    },
  } as unknown as typeof window.API;
  await startTask('alpha:1');
  return { ...useTaskStore.getState().tasks[0]!, off };
}

beforeEach(() => {
  useTaskStore.setState({ tasks: [task], error: null });
});

describe('a Start answered queued (#2476)', () => {
  it('shows Queued when nothing newer arrived', async () => {
    expect(await startWith([])).toMatchObject({ status: 'backlog', queued: true });
    useTaskStore.setState({ tasks: [task] });
    const parked = await startWith(['queued']);
    expect(parked).toMatchObject({ status: 'backlog', queued: true });
    expect(parked.off).toHaveBeenCalled(); // the listener does not outlive Start
  });

  it('ignores the status events of other tasks', async () => {
    expect(await startWith(['in_progress'], 'beta:2')).toMatchObject({ status: 'backlog', queued: true });
  });

  it('does not put Queued back on a build that already started', async () => {
    expect(await startWith(['queued', 'in_progress'])).toMatchObject({ status: 'in_progress', queued: false });
  });

  it('does not put Queued back on a build that already failed to start', async () => {
    expect(await startWith(['queued', 'human_review'])).toMatchObject({ status: 'human_review', queued: false });
  });
});

// Recover with auto-restart, parked: the answer can also arrive late.
async function recoverWith(events: string[], newStatus = 'queued', reviewReason?: string) {
  let send: (id: string, status: string) => void = () => undefined;
  const off = vi.fn();
  window.API = {
    onTaskStatusChange: (callback: typeof send) => { send = callback; return off; },
    recoverStuckTask: async () => {
      for (const status of events) {
        send('alpha:1', status);
        useTaskStore.getState().updateTaskStatus('alpha:1', status as Task['status']);
      }
      return { success: true, data: { newStatus, reviewReason, message: '' } };
    },
  } as unknown as typeof window.API;
  await recoverStuckTask('alpha:1');
  expect(off).toHaveBeenCalled();
  return useTaskStore.getState().tasks[0]!;
}

describe('a Recover answered queued (#2476)', () => {
  it('applies every other answer', async () => {
    expect(await recoverWith(['in_progress'], 'backlog')).toMatchObject({ status: 'backlog' });
  });

  it('keeps the reason of a start that failed meanwhile', async () => {
    expect(await recoverWith([], 'human_review', 'errors')).toMatchObject({ reviewReason: 'errors' });
  });

  it('shows Queued when nothing newer arrived', async () => {
    expect(await recoverWith(['queued'])).toMatchObject({ queued: true });
  });

  it('does not put Queued back on a build that already started', async () => {
    expect(await recoverWith(['queued', 'in_progress'])).toMatchObject({ status: 'in_progress', queued: false });
  });
});
