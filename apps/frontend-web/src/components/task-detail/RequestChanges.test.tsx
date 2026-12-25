/** @vitest-environment jsdom */
// #2503: Request Changes posted to a missing route and cleared the typed text.
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import { TooltipProvider } from '../ui/tooltip';
import type { Task } from '../../shared/types';
import '../../shared/i18n';
import { webAPI } from '../../lib/api-adapter';
import { toast } from '../../hooks/use-toast';
import { TaskDetailModal } from './TaskDetailModal';
import { MissionControl } from '../MissionControl';

vi.mock('../../hooks/use-toast', () => ({ toast: vi.fn() }));

Object.assign(window, { API: webAPI });

const task = {
  id: 'p1:001-x',
  specId: '001-x',
  projectId: 'p1',
  title: 'Login',
  description: '',
  status: 'human_review',
  reviewReason: 'completed',
  subtasks: [{ id: '1', title: 'a', status: 'completed', files: [] }],
  logs: [],
} as unknown as Task;

const views = {
  modal: () => <TaskDetailModal open task={task} onOpenChange={() => {}} />,
  missionControl: () => <MissionControl task={task} onClose={() => {}} />,
};

async function requestChanges(view: keyof typeof views, status: number, body: unknown) {
  const fetchMock = vi.fn((url: string, _init?: RequestInit) => {
    const hit = url.endsWith('/apply-correction');
    return Promise.resolve(
      new Response(JSON.stringify(hit ? body : {}), { status: hit ? status : 404 }),
    );
  });
  vi.stubGlobal('fetch', fetchMock);
  render(<TooltipProvider>{views[view]()}</TooltipProvider>);
  const box = screen.getByPlaceholderText('Describe the issues or changes needed...');
  fireEvent.change(box, { target: { value: 'fix the label' } });
  fireEvent.click(screen.getByRole('button', { name: 'Request Changes' }));
  await waitFor(() => expect(toast).toHaveBeenCalled());
  const call = fetchMock.mock.calls.find(([url]) => url.endsWith('/apply-correction'));
  return { box, call };
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.mocked(toast).mockClear();
});

describe.each(['modal', 'missionControl'] as const)('Request Changes in %s', (view) => {
  it('sends the note to apply-correction and then clears it', async () => {
    const { box, call } = await requestChanges(view, 200, { success: true, started: true });
    expect(call?.[0]).toContain('/tasks/p1:001-x/apply-correction');
    expect(JSON.parse(call?.[1]?.body as string)).toEqual({
      fix_request_md: 'fix the label',
      source: 'human_review',
      confirm: true,
    });
    expect(box).toHaveValue('');
  });

  it('keeps the note and shows the error when the server refuses', async () => {
    const { box } = await requestChanges(view, 409, { detail: 'The task is running' });
    expect(box).toHaveValue('fix the label');
    expect(toast).toHaveBeenCalledWith(
      expect.objectContaining({ variant: 'destructive', description: 'The task is running' }),
    );
  });
});
