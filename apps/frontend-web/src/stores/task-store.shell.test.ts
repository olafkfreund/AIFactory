/** @vitest-environment jsdom */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { archiveTasks, loadTasks, persistTaskStatus, startTask, stopTask, useTaskStore } from './task-store';
import type { Task } from '../shared/types';

const task = (projectId: string, status: Task['status'] = 'backlog'): Task => ({
  id: `${projectId}:1`, specId: '1', projectId, title: projectId, description: '', status,
  subtasks: [], logs: [], createdAt: new Date(), updatedAt: new Date(),
});

beforeEach(() => {
  useTaskStore.setState({ tasks: [], error: null });
});

describe('shell task actions', () => {
  it('does not replace the current project after an archive from another project settles', async () => {
    let finish: (value: { success: boolean }) => void = () => undefined;
    const getTasks = vi.fn();
    window.API = { archiveTasks: () => new Promise((resolve) => { finish = resolve; }), getTasks } as unknown as typeof window.API;
    useTaskStore.setState({ tasks: [task('alpha')] });
    const pending = archiveTasks('alpha', ['alpha:1']);
    useTaskStore.setState({ tasks: [task('beta')] });
    finish({ success: true });
    await pending;
    expect(useTaskStore.getState().tasks.map((item) => item.projectId)).toEqual(['beta']);
    expect(getTasks).not.toHaveBeenCalled();
  });

  it('restores a rejected drop and an unsuccessful start status patch', async () => {
    window.API = { updateTaskStatus: vi.fn().mockResolvedValue({ success: false, error: 'Blocked' }) } as unknown as typeof window.API;
    useTaskStore.setState({ tasks: [task('alpha')] });
    expect(await persistTaskStatus('alpha:1', 'done')).toBe(false);
    expect(useTaskStore.getState().tasks[0].status).toBe('backlog');
    await expect(startTask('alpha:1')).rejects.toThrow('Blocked');
    expect(useTaskStore.getState().tasks[0].status).toBe('backlog');
  });

  it('waits for start and stop and restores a rejected stop', async () => {
    let finishStart: (value: { success: boolean }) => void = () => undefined;
    let finishStop: (value: { success: boolean; error?: string }) => void = () => undefined;
    window.API = {
      updateTaskStatus: vi.fn().mockResolvedValue({ success: true }),
      startTask: () => new Promise((resolve) => { finishStart = resolve; }),
      stopTask: () => new Promise((resolve) => { finishStop = resolve; }),
    } as unknown as typeof window.API;
    useTaskStore.setState({ tasks: [task('alpha')] });
    let started = false;
    const starting = startTask('alpha:1').then(() => { started = true; });
    await Promise.resolve();
    expect(started).toBe(false);
    finishStart({ success: true });
    await starting;
    const stopping = stopTask('alpha:1');
    expect(useTaskStore.getState().tasks[0].status).toBe('backlog');
    finishStop({ success: false, error: 'Cannot stop' });
    await expect(stopping).rejects.toThrow('Cannot stop');
    expect(useTaskStore.getState().tasks[0].status).toBe('in_progress');
  });
});

describe('loadTasks coalescing', () => {
  type Result = { success: boolean; data: Task[] };
  const titled = (title: string): Task => ({ ...task('alpha'), title });
  const flush = async (times = 5) => { for (let i = 0; i < times; i += 1) await Promise.resolve(); };
  // Each getTasks call stays pending until the test resolves it by index.
  const pendingApi = () => {
    const resolvers: Array<(value: Result) => void> = [];
    const getTasks = vi.fn((_projectId: string) => new Promise<Result>((resolve) => { resolvers.push(resolve); }));
    window.API = { getTasks } as unknown as typeof window.API;
    return { getTasks, resolve: (index: number, data: Task[]) => resolvers[index]({ success: true, data }) };
  };

  it('sends one request for concurrent calls and one follow-up', async () => {
    const { getTasks, resolve } = pendingApi();
    const calls = Array.from({ length: 5 }, () => loadTasks('alpha'));
    expect(getTasks).toHaveBeenCalledTimes(1);
    resolve(0, [task('alpha')]);
    await vi.waitFor(() => expect(getTasks).toHaveBeenCalledTimes(2));
    resolve(1, [titled('second')]);
    await Promise.all(calls);
    expect(getTasks).toHaveBeenCalledTimes(2);
    expect(useTaskStore.getState().tasks.map((item) => item.title)).toEqual(['second']);
  });

  it('does not rerun without a second caller', async () => {
    const { getTasks, resolve } = pendingApi();
    const call = loadTasks('alpha');
    resolve(0, [task('alpha')]);
    await call;
    await flush();
    expect(getTasks).toHaveBeenCalledTimes(1);
  });

  it('gives a caller during the follow-up its own later request', async () => {
    const { getTasks, resolve } = pendingApi();
    const first = [loadTasks('alpha'), loadTasks('alpha')];
    expect(getTasks).toHaveBeenCalledTimes(1);
    resolve(0, [task('alpha')]);
    await vi.waitFor(() => expect(getTasks).toHaveBeenCalledTimes(2));
    let settled = false;
    const late = loadTasks('alpha').then(() => { settled = true; });
    resolve(1, [titled('second')]);
    await vi.waitFor(() => expect(getTasks).toHaveBeenCalledTimes(3));
    await flush();
    expect(settled).toBe(false);
    resolve(2, [titled('third')]);
    await Promise.all([...first, late]);
    expect(settled).toBe(true);
    expect(getTasks).toHaveBeenCalledTimes(3);
    expect(useTaskStore.getState().tasks.map((item) => item.title)).toEqual(['third']);
  });

  it.each([0, 1, 2, 3, 4, 5, 6])('sends a request for a caller %i microtasks after the last GET', async (k) => {
    const { getTasks, resolve } = pendingApi();
    const first = loadTasks('alpha');
    resolve(0, [task('alpha')]);
    await flush(k);
    const before = getTasks.mock.calls.length;
    const state = { settled: false };
    const late = loadTasks('alpha').then(() => { state.settled = true; });
    for (let next = 1; !state.settled && next < 10; next += 1) {
      await flush();
      if (getTasks.mock.calls.length > next) resolve(next, [titled(`list ${String(next)}`)]);
    }
    await Promise.all([first, late]);
    expect(getTasks.mock.calls.length).toBeGreaterThan(before);
  });

  it('lets a project switch win and does not rerun the old project', async () => {
    const pendingAlpha: Array<(value: Result) => void> = [];
    const getTasks = vi.fn((projectId: string) => projectId === 'beta'
      ? Promise.resolve({ success: true, data: [task('beta')] })
      : new Promise<Result>((resolve) => { pendingAlpha.push(resolve); }));
    window.API = { getTasks } as unknown as typeof window.API;
    const alpha = [loadTasks('alpha'), loadTasks('alpha')];
    await loadTasks('beta');
    pendingAlpha[0]({ success: true, data: [task('alpha')] });
    await Promise.all(alpha);
    await flush();
    expect(useTaskStore.getState().tasks.map((item) => item.projectId)).toEqual(['beta']);
    expect(getTasks.mock.calls.filter(([projectId]) => projectId === 'alpha')).toHaveLength(1);
  });

  it('keeps the newest list when the user returns to the first project', async () => {
    const { getTasks, resolve } = pendingApi();
    const calls = [loadTasks('alpha'), loadTasks('beta'), loadTasks('alpha')];
    expect(getTasks).toHaveBeenCalledTimes(3);
    resolve(0, [titled('A1')]);
    resolve(1, [task('beta')]);
    resolve(2, [titled('A2')]);
    await Promise.all(calls);
    expect(useTaskStore.getState().tasks.map((item) => item.title)).toEqual(['A2']);
    expect(useTaskStore.getState().isLoading).toBe(false);
  });

  it('starts a new request after a load has settled', async () => {
    const { getTasks, resolve } = pendingApi();
    const first = loadTasks('alpha');
    resolve(0, [task('alpha')]);
    await first;
    const second = loadTasks('alpha');
    expect(getTasks).toHaveBeenCalledTimes(2);
    resolve(1, [titled('second')]);
    await second;
    expect(useTaskStore.getState().tasks.map((item) => item.title)).toEqual(['second']);
  });
});
