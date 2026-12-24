/** @vitest-environment jsdom */
import { describe, expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import { TooltipProvider } from '../ui/tooltip';
import type { Task } from '../../shared/types';
import { TaskHeader } from './TaskHeader';

// #2341: the sentence TFactory's refusal carries, shown under the badges.
const DETAIL = 'TFactory refused the fix (409): <b>no base clone</b>';

function renderHeader(overrides: Partial<Task>) {
  const task = {
    id: 'p1:001-x',
    specId: '001-x',
    projectId: 'p1',
    title: 'Login',
    description: '',
    status: 'human_review',
    reviewReason: 'handback_refused',
    reviewDetail: DETAIL,
    subtasks: [],
    logs: [],
    ...overrides,
  } as unknown as Task;
  return render(
    <TooltipProvider>
      <TaskHeader
        task={task}
        isStuck={false}
        isIncomplete={false}
        taskProgress={{ completed: 0, total: 0 }}
        isRunning={false}
        onClose={() => {}}
        onEdit={() => {}}
      />
    </TooltipProvider>,
  );
}

describe('TaskHeader review detail', () => {
  it('shows the badge and the sentence as plain text for a refused handback', () => {
    const { container } = renderHeader({});
    expect(screen.getByText('TFactory refused')).toBeInTheDocument();
    expect(screen.getByText(DETAIL)).toBeInTheDocument();
    expect(container.querySelector('b')).toBeNull();
  });

  it('shows the badge and the sentence for a stalled review', () => {
    renderHeader({ reviewReason: 'review_stalled', reviewDetail: 'Peer review stalled: cycle 3' });
    expect(screen.getByText('Review stalled')).toBeInTheDocument();
    expect(screen.getByText('Peer review stalled: cycle 3')).toBeInTheDocument();
  });

  it('shows no detail line when there is no detail', () => {
    renderHeader({ reviewDetail: undefined });
    expect(screen.queryByText(/TFactory refused the fix/)).not.toBeInTheDocument();
  });

  // #2376: a damaged task says which file is damaged.
  it('shows the sentence for a task with errors', () => {
    renderHeader({ reviewReason: 'errors' });
    expect(screen.getByText(DETAIL)).toBeInTheDocument();
  });

  it('shows no detail line outside human review', () => {
    renderHeader({ status: 'in_progress' });
    expect(screen.queryByText(DETAIL)).not.toBeInTheDocument();
  });
});
