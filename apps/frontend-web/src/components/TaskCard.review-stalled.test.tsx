/** @vitest-environment jsdom */
import { describe, expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import '../shared/i18n';
import type { Task } from '../shared/types';
import { TaskCard } from './TaskCard';

function renderCard(reviewReason: string) {
  const task = {
    id: 'p1:001-x',
    specId: '001-x',
    projectId: 'p1',
    title: 'Login',
    description: '',
    status: 'human_review',
    reviewReason,
    subtasks: [{ id: '1', title: 'a', status: 'pending', files: [] }],
    logs: [],
    createdAt: new Date(),
    updatedAt: new Date(),
  } as unknown as Task;
  render(<TaskCard task={task} onClick={() => {}} />);
}

describe('TaskCard stalled review', () => {
  // #2370
  it('shows Incomplete and Review stalled, and keeps Resume, when no subtask is completed', () => {
    renderCard('review_stalled');
    expect(screen.getByText('Incomplete · Review stalled')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Resume' })).toBeInTheDocument();
  });

  // #2370: only a stalled review is named next to "Incomplete".
  it('shows only Incomplete for another review reason', () => {
    renderCard('errors');
    expect(screen.getByText('Incomplete')).toBeInTheDocument();
    expect(screen.queryByText(/has errors/i)).not.toBeInTheDocument();
  });
});
