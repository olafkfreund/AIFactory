/** @vitest-environment jsdom */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { isIncompleteHumanReview, startTask, useTaskStore } from './task-store';
import { showsMergeReview } from '../shared/constants';
import type { Task } from '../shared/types';

const task: Task = {
  id: 'alpha:1', specId: '1', projectId: 'alpha', title: 'a', description: '', status: 'backlog',
  subtasks: [], logs: [], createdAt: new Date(), updatedAt: new Date(),
};

const updateTaskStatus = vi.fn();

beforeEach(() => {
  useTaskStore.setState({ tasks: [task], error: null });
  updateTaskStatus.mockReset().mockResolvedValue({ success: true });
});

function answer(result: object) {
  window.API = { updateTaskStatus, startTask: () => Promise.resolve(result) } as unknown as typeof window.API;
}

describe('a Start that hands the spec to TFactory (#2497)', () => {
  it('shows Human Review, not a running build, when it was sent', async () => {
    answer({ success: true, routed_to: 'tfactory', status: 'human_review', reviewReason: 'handed_to_tfactory' });
    await startTask('alpha:1');
    const card = useTaskStore.getState().tasks[0];
    expect(card).toMatchObject({ status: 'human_review', reviewReason: 'handed_to_tfactory' });
    expect(card.executionProgress?.phase).toBe('idle'); // the card does not say "Planning"
    expect(isIncompleteHumanReview(card)).toBe(false); // no "Resume"
    expect(showsMergeReview(card.reviewReason)).toBe(false); // nothing to merge
  });

  it('drops the running phase on the status event of an answered question', () => {
    useTaskStore.getState().updateTaskStatus('alpha:1', 'in_progress');
    useTaskStore.getState().updateTaskStatus('alpha:1', 'human_review', 'handed_to_tfactory');
    expect(useTaskStore.getState().tasks[0].executionProgress?.phase).toBe('idle');
  });

  it('drops an older sentence on a plain hand-over', async () => {
    useTaskStore.setState({ tasks: [{ ...task, reviewDetail: 'already has' }] });
    answer({ success: true, routed_to: 'tfactory', status: 'human_review', reviewReason: 'handed_to_tfactory' });
    await startTask('alpha:1');
    expect(useTaskStore.getState().tasks[0].reviewDetail).toBeUndefined();
  });

  it('asks where the card is when no status event arrived', async () => {
    useTaskStore.setState({ tasks: [{ ...task, status: 'in_progress' }] });
    const getTasks = vi.fn().mockResolvedValue({ success: true, data: [task] });
    window.API = { updateTaskStatus, getTasks, startTask: () => Promise.resolve({ success: false, error: 'Not sent' }) } as unknown as typeof window.API;
    await expect(startTask('alpha:1')).rejects.toThrow('Not sent');
    await vi.waitFor(() => expect(useTaskStore.getState().tasks[0].status).toBe('backlog'));
    expect(getTasks).toHaveBeenCalledWith('alpha');
  });

  // Already true before the fix: it holds the page to the 409 the server now answers.
  it('puts the card back and throws the reason when it was not sent', async () => {
    answer({ success: false, error: 'Not sent to TFactory: TFactory is not configured.' });
    await expect(startTask('alpha:1')).rejects.toThrow('not configured');
    expect(useTaskStore.getState().tasks[0].status).toBe('backlog');
    expect(updateTaskStatus).toHaveBeenLastCalledWith('alpha:1', 'backlog');
  });

  it('does not write In progress back onto a card the server gave back', async () => {
    useTaskStore.setState({ tasks: [{ ...task, status: 'in_progress' }] });
    let announce: (id: string, status: string) => void = () => {};
    window.API = {
      updateTaskStatus,
      onTaskStatusChange: (cb: typeof announce) => { announce = cb; return () => {}; },
      startTask: () => {
        announce('alpha:1', 'backlog');
        return Promise.resolve({ success: false, error: 'Not sent to TFactory' });
      },
    } as unknown as typeof window.API;
    await expect(startTask('alpha:1')).rejects.toThrow();
    expect(updateTaskStatus).toHaveBeenCalledTimes(1); // only the move to In progress
    expect(useTaskStore.getState().tasks[0].status).toBe('backlog');
  });

  it('keeps the sentence for a spec TFactory already had', async () => {
    answer({ success: true, routed_to: 'tfactory', status: 'human_review', reviewReason: 'handed_to_tfactory', reviewDetail: 'already has' });
    await startTask('alpha:1');
    expect(useTaskStore.getState().tasks[0].reviewDetail).toBe('already has');
  });
});
