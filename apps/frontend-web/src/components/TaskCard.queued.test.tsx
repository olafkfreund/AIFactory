/** @vitest-environment jsdom */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import { TooltipProvider } from './ui/tooltip';
import type { Task, TaskStatus } from '../shared/types';
import '../shared/i18n';
import { useTaskStore, persistTaskStatus, startTask as startQueued } from '../stores/task-store';
import { TaskCard } from './TaskCard';
import { TaskDetailModal } from './task-detail/TaskDetailModal';
import { MissionControl } from './MissionControl';
import { isFailed as isTaskFailed, stageOf, activeStage } from './pipeline/PipelineBoard';

// #2448: a task that waits in the build queue says so and offers Stop.
const stopTask = vi.fn(() => Promise.resolve({ success: true }));
const startTask = vi.fn(() => Promise.resolve({ success: true }));
const updateTaskStatus = vi.fn(() => Promise.resolve({ success: true }));

Object.assign(window, {
  API: new Proxy({ stopTask, startTask, updateTaskStatus } as Record<string, unknown>, {
    get: (target, name: string) =>
      target[name] ?? (name.startsWith('on') ? () => () => {} : () => Promise.resolve({ success: false })),
  }),
});

const task = {
  id: 'p1:001-x',
  specId: '001-x',
  projectId: 'p1',
  title: 'Login',
  description: '',
  status: 'backlog',
  queued: true,
  subtasks: [],
  logs: [],
  createdAt: new Date(),
  updatedAt: new Date(),
} as unknown as Task;

const stored = () => useTaskStore.getState().tasks[0];

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe('queued task', () => {
  it('card shows Queued and Stop, and Stop calls the stop route', () => {
    useTaskStore.setState({ tasks: [task] });
    render(<TaskCard task={task} onClick={() => {}} expanded onToggle={() => {}} />);
    expect(screen.getByText('Queued')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Start' })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Stop' }));
    expect(stopTask).toHaveBeenCalledWith(task.id);
    expect(startTask).not.toHaveBeenCalled();
    expect(stored()).toMatchObject({ status: 'backlog', queued: false });
  });

  it('card follows the queued flag: Stop while queued, Start after', async () => {
    const card = (queued: boolean) => <TaskCard task={{ ...task, queued }} onClick={noop} expanded onToggle={noop} />;
    const view = render(card(false));
    view.rerender(card(true));
    fireEvent.click(screen.getByRole('button', { name: 'Stop' }));
    expect(stopTask).toHaveBeenCalledWith(task.id);
    cleanup();

    const after = render(card(true));
    after.rerender(card(false));
    expect(screen.queryByText('Queued')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Stop' })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Start' }));
    await vi.waitFor(() => expect(startTask).toHaveBeenCalled());
  });

  it('Mission Control shows Queued and Stop, not Start', () => {
    render(
      <TooltipProvider>
        <MissionControl task={task} onClose={noop} />
      </TooltipProvider>,
    );
    expect(screen.getByText('Queued')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Start' })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Stop' }));
    expect(stopTask).toHaveBeenCalledWith(task.id);
    expect(startTask).not.toHaveBeenCalled();
  });

  it('a refused or kept-place move does not lose the flag', async () => {
    useTaskStore.setState({ tasks: [task] });
    updateTaskStatus.mockResolvedValueOnce({ success: false });
    await persistTaskStatus(task.id, 'done');
    expect(stored()).toMatchObject({ status: 'backlog', queued: true });

    // The server accepts In Progress and keeps the task queued.
    await persistTaskStatus(task.id, 'in_progress');
    expect(stored()).toMatchObject({ status: 'backlog', queued: true });
  });

  it('a failed Start leaves the task queued and writes no backlog', async () => {
    useTaskStore.setState({ tasks: [task] });
    startTask.mockResolvedValueOnce({ success: false });
    await expect(startQueued(task.id)).rejects.toThrow();
    expect(stored()).toMatchObject({ status: 'backlog', queued: true });
    expect(updateTaskStatus).not.toHaveBeenCalledWith(task.id, 'backlog');
  });

  it('dialog shows Queued and Stop Task', () => {
    render(
      <TooltipProvider>
        <TaskDetailModal open task={task} onOpenChange={() => {}} />
      </TooltipProvider>,
    );
    expect(screen.getByText('Queued')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Start Task' })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Stop Task' }));
    expect(stopTask).toHaveBeenCalledWith(task.id);
  });

  it('the queued status event keeps the card in Backlog until a status event says otherwise', () => {
    useTaskStore.setState({ tasks: [{ ...task, status: 'in_progress', queued: false }] });
    useTaskStore.getState().updateTaskStatus(task.id, 'queued' as TaskStatus);
    const parked = stored();
    expect(parked).toMatchObject({ status: 'backlog', queued: true });
    // Late events of the last run change nothing.
    for (const phase of ['coding', 'plan_review', 'complete', 'failed'] as const) {
      useTaskStore.getState().updateExecutionProgress(task.id, { phase });
      expect(stored()).toEqual(parked);
    }
    useTaskStore.getState().updateTaskStatus(task.id, 'in_progress');
    expect(stored()).toMatchObject({ status: 'in_progress', queued: false });
  });

  it('a failed Stop leaves the task queued', async () => {
    useTaskStore.setState({ tasks: [task] });
    stopTask.mockResolvedValueOnce({ success: false });
    const { stopTask: stop } = await import('../stores/task-store');
    await expect(stop(task.id)).rejects.toThrow();
    expect(stored()).toMatchObject({ status: 'backlog', queued: true });
  });

  it('a parked Start shows the card as queued in Backlog, off the Failed list', async () => {
    const failed = {
      ...task,
      status: 'human_review',
      queued: false,
      reviewReason: 'errors',
      executionProgress: { phase: 'failed', phaseProgress: 0, overallProgress: 0 },
    } as Task;
    useTaskStore.setState({ tasks: [failed] });
    startTask.mockResolvedValueOnce({ success: true, status: 'queued' } as never);
    await startQueued(failed.id);
    expect(stored()).toMatchObject({ status: 'backlog', queued: true });
    expect(isTaskFailed(stored())).toBe(false);
    expect(stageOf(stored())).toBe('plan');
    expect(activeStage(stored())).toBeNull();
  });

  it('a move the server did not keep in place clears the flag', async () => {
    useTaskStore.setState({ tasks: [task] });
    updateTaskStatus.mockResolvedValueOnce({ success: true, data: { status: 'in_progress' } } as never);
    await persistTaskStatus(task.id, 'in_progress');
    expect(stored()).toMatchObject({ status: 'in_progress', queued: false });
  });

  it('old plan subtasks do not move a queued card', () => {
    useTaskStore.setState({ tasks: [task] });
    const plan = { phases: [{ subtasks: [{ id: 's1', description: 'd', status: 'failed' }] }] };
    useTaskStore.getState().updateTaskFromPlan(task.id, plan as never);
    expect(stored()).toMatchObject({ status: 'backlog', queued: true });
    expect(isTaskFailed(stored())).toBe(false);
  });
});

function noop() {}
