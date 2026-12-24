/** @vitest-environment jsdom */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import type { Task } from '../../shared/types';
import { PlanReviewSection } from './PlanReviewSection';

// #2399: the banner says what approving did, not always "coding starts".
beforeEach(() => { vi.stubGlobal('fetch', vi.fn()); });
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe('PlanReviewSection outcome after approval', () => {
  it.each([
    [{ delegated: true, copilotAssigned: true }, 'Plan approved! Delegated to the provider agent.'],
    [{ delegated: true, copilotAssigned: false }, 'Plan approved, but no agent was assigned. Check the issue.'],
    [{ autoRestarted: false }, 'Plan approved, but coding did not start. Press Start.'],
    [{ autoRestarted: true }, 'Plan approved! Coding phase starting...'],
  ])('%o', async (body, message) => {
    vi.mocked(fetch).mockResolvedValue(
      { ok: true, status: 200, json: async () => ({ success: true, ...body }) } as Response,
    );
    render(<PlanReviewSection task={{ id: 'p:001-x', subtasks: [] } as unknown as Task} />);
    fireEvent.click(screen.getByRole('button', { name: /approve plan/i }));
    expect(await screen.findByText(message)).toBeInTheDocument();
  });
});
