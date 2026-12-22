/** @vitest-environment jsdom */
import { describe, expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import { TooltipProvider } from '../ui/tooltip';
import type { Task } from '../../shared/types';
import { TaskDetailModal } from './TaskDetailModal';

// #2343: the modal builds its own header, so the sentence must be asserted here.
const DETAIL = 'Peer review stalled: cycle 3 was requested but never started';

// The modal loads worktree and log data on mount; every bridge call answers "nothing".
Object.assign(window, {
  API: new Proxy({}, {
    get: (_target, name: string) =>
      name.startsWith('on') ? () => () => {} : () => Promise.resolve({ success: false }),
  }),
});

describe('TaskDetailModal review detail', () => {
  it('shows the badge and the sentence for a stalled review', () => {
    const task = {
      id: 'p1:001-x',
      specId: '001-x',
      projectId: 'p1',
      title: 'Login',
      description: '',
      status: 'human_review',
      reviewReason: 'review_stalled',
      reviewDetail: DETAIL,
      subtasks: [{ id: '1', title: 'a', status: 'completed', files: [] }],
      logs: [],
    } as unknown as Task;
    render(
      <TooltipProvider>
        <TaskDetailModal open task={task} onOpenChange={() => {}} />
      </TooltipProvider>,
    );
    expect(screen.getByText('Review stalled')).toBeInTheDocument();
    expect(screen.getByText(DETAIL)).toBeInTheDocument();
  });
});
