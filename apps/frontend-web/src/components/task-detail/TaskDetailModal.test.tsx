/** @vitest-environment jsdom */
import { afterEach, describe, expect, it } from 'vitest';
import { act, cleanup, render, screen } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import { TooltipProvider } from '../ui/tooltip';
import type { Task } from '../../shared/types';
import i18n from '../../shared/i18n';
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

function renderStalled(subtaskStatus: 'completed' | 'pending', reviewReason = 'review_stalled') {
  const task = {
    id: 'p1:001-x',
    specId: '001-x',
    projectId: 'p1',
    title: 'Login',
    description: '',
    status: 'human_review',
    reviewReason,
    reviewDetail: DETAIL,
    subtasks: [{ id: '1', title: 'a', status: subtaskStatus, files: [] }],
    logs: [],
  } as unknown as Task;
  render(
    <TooltipProvider>
      <TaskDetailModal open task={task} onOpenChange={() => {}} />
    </TooltipProvider>,
  );
}

afterEach(async () => {
  cleanup();
  await i18n.changeLanguage('en');
});

describe('TaskDetailModal review detail', () => {
  it('shows the badge and the sentence for a stalled review', () => {
    renderStalled('completed');
    expect(screen.getByText('Review stalled')).toBeInTheDocument();
    expect(screen.getByText(DETAIL)).toBeInTheDocument();
  });

  // #2370
  it('shows both badges and keeps Resume Task when no subtask is completed', () => {
    renderStalled('pending');
    expect(screen.getByText('Incomplete')).toBeInTheDocument();
    expect(screen.getByText('Review stalled')).toBeInTheDocument();
    // Two of them: the warning box and the footer.
    expect(screen.getAllByRole('button', { name: /resume task/i })).not.toHaveLength(0);
  });

  // #2370: only a stalled review gets a second badge.
  it('shows only Incomplete for another review reason', () => {
    renderStalled('pending', 'errors');
    expect(screen.getByText('Incomplete')).toBeInTheDocument();
    expect(screen.queryByText('Has Errors')).not.toBeInTheDocument();
  });

  // #2370
  it.each(['completed', 'pending'] as const)('translates the badge (%s subtask)', async (status) => {
    renderStalled(status);
    await act(() => i18n.changeLanguage('fr'));
    expect(screen.getByText('Revue bloquée')).toBeInTheDocument();
  });
});
