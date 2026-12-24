/** @vitest-environment jsdom */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import type { Task } from '../../shared/types';
import { PlanReviewSection } from './PlanReviewSection';

// #2447: a task the content scan holds can be read and approved on its page.
const HOLD = { findings: [{ pattern: 'exfiltrate', file: '<img src=x>.md' }], digest: 'abc' };

const reply = (body: unknown) => ({ ok: true, status: 200, json: async () => body }) as Response;
const refused = (status: number, detail: string) =>
  ({ ok: false, status, json: async () => ({ detail }) }) as Response;
const taskWith = (status: string, reviewReason?: string) =>
  ({ id: 'p:001-x', status, reviewReason, subtasks: [] }) as unknown as Task;

function serve(scanHold: unknown) {
  vi.mocked(fetch).mockImplementation(async (_url, init) =>
    reply(init?.method === 'POST' ? { success: true, autoRestarted: true } : { id: 'p:001-x', scanHold }),
  );
}

const posts = () => vi.mocked(fetch).mock.calls.filter(([, init]) => init?.method === 'POST');
const approve = () => screen.queryByRole('button', { name: /approve/i });

beforeEach(() => { vi.stubGlobal('fetch', vi.fn()); });
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe('a content scan hold on the task page', () => {
  it.each(['injection_scan', 'plan_review'])('%s shows the findings as text and approves that warning', async (reason) => {
    serve(HOLD);
    const { container } = render(<PlanReviewSection task={taskWith('human_review', reason)} />);

    expect(await screen.findByText('exfiltrate in <img src=x>.md')).toBeInTheDocument();
    expect(container.querySelector('img')).toBeNull();
    fireEvent.click(approve()!);

    await screen.findByText(/plan approved/i);
    const post = vi.mocked(fetch).mock.calls.find(([, init]) => init?.method === 'POST')!;
    expect(JSON.parse(post[1]!.body as string)).toEqual({ auto_restart: true, scan_digest: 'abc' });
  });

  it('shows a hold the pause reason does not name', async () => {
    serve(HOLD);
    render(<PlanReviewSection task={taskWith('backlog')} />);

    expect(await screen.findByText('Held by the Content Scan')).toBeInTheDocument();
    expect(approve()).toBeEnabled();
  });

  it('keeps Approve off until the scan result is read', () => {
    vi.mocked(fetch).mockReturnValue(new Promise<Response>(() => {}));
    render(<PlanReviewSection task={taskWith('human_review', 'plan_review')} />);

    expect(approve()).toBeDisabled();
  });

  it.each([
    ['human_review', 'completed', HOLD],
    ['human_review', 'injection_scan', { findings: [], digest: null }],
    ['human_review', 'injection_scan', null],
  ])('%s/%s with %o cannot be approved', async (status, reason, hold) => {
    serve(hold);
    render(<PlanReviewSection task={taskWith(status, reason)} />);

    await waitFor(() => expect(screen.queryByText(/checking the content scan/i)).toBeNull());
    await waitFor(() => expect(approve()).toBeDisabled());
  });

  it('says how to go on when the pause has no hold behind it', async () => {
    serve(null);
    render(<PlanReviewSection task={taskWith('human_review', 'injection_scan')} />);

    expect(await screen.findByText(/recover it first/i)).toBeInTheDocument();
  });

  it('shows nothing for a task that is not held', async () => {
    serve(null);
    render(<PlanReviewSection task={taskWith('backlog')} />);

    await waitFor(() => expect(fetch).toHaveBeenCalled());
    expect(approve()).toBeNull();
  });

  it('reads the hold again when the status changes', async () => {
    serve(null);
    const { rerender } = render(<PlanReviewSection task={taskWith('human_review', 'plan_review')} />);
    await waitFor(() => expect(approve()).toBeEnabled());

    serve(HOLD);
    rerender(<PlanReviewSection task={taskWith('human_review', 'injection_scan')} />);

    expect(approve()).toBeDisabled();
    expect(await screen.findByText('Held by the Content Scan')).toBeInTheDocument();
  });

  it('shows a warning written since the read instead of approving it', async () => {
    serve(null);
    render(<PlanReviewSection task={taskWith('human_review', 'plan_review')} />);
    await waitFor(() => expect(approve()).toBeEnabled());

    serve(HOLD);
    fireEvent.click(approve()!);

    expect(await screen.findByText(/now holds this task/)).toBeInTheDocument();
    expect(screen.getByText('exfiltrate in <img src=x>.md')).toBeInTheDocument();
    expect(posts()).toHaveLength(0);
  });

  it('posts nothing when the read before the press fails', async () => {
    serve(null);
    render(<PlanReviewSection task={taskWith('human_review', 'plan_review')} />);
    await waitFor(() => expect(approve()).toBeEnabled());

    vi.mocked(fetch).mockResolvedValue(refused(500, 'boom'));
    fireEvent.click(approve()!);

    expect(await screen.findByRole('button', { name: 'Retry' })).toBeInTheDocument();
    expect(posts()).toHaveLength(0);
    expect(approve()).toBeDisabled();
  });

  it('posts nothing when the task changes during the read before the press', async () => {
    serve(null);
    const { rerender } = render(<PlanReviewSection task={taskWith('human_review', 'plan_review')} />);
    await waitFor(() => expect(approve()).toBeEnabled());

    let answer!: (response: Response) => void;
    vi.mocked(fetch).mockReturnValueOnce(new Promise<Response>((resolve) => { answer = resolve; }));
    fireEvent.click(approve()!);
    serve(HOLD);
    rerender(<PlanReviewSection task={taskWith('human_review', 'injection_scan')} />);
    expect(await screen.findByText('Held by the Content Scan')).toBeInTheDocument();
    answer(reply({ scanHold: null }));

    await waitFor(() => expect(approve()).toBeEnabled());
    expect(posts()).toHaveLength(0);
  });

  it('reads the warning again after a refused approval', async () => {
    let digest = 'abc';
    vi.mocked(fetch).mockImplementation(async (_url, init) => {
      if (init?.method !== 'POST') return reply({ scanHold: { ...HOLD, digest } });
      const stale = JSON.parse(init.body as string).scan_digest !== 'new';
      digest = 'new';
      return stale ? refused(409, 'the content scan result changed') : reply({ success: true });
    });
    render(<PlanReviewSection task={taskWith('human_review', 'injection_scan')} />);
    await waitFor(() => expect(approve()).toBeEnabled());

    fireEvent.click(approve()!);
    expect(await screen.findByText(/scan result changed/)).toBeInTheDocument();
    await waitFor(() => expect(approve()).toBeEnabled());
    fireEvent.click(approve()!);

    expect(await screen.findByText(/plan approved/i)).toBeInTheDocument();
    expect(JSON.parse(posts()[1][1]!.body as string).scan_digest).toBe('new');
  });

  it('offers a retry when the scan result cannot be read', async () => {
    vi.mocked(fetch).mockResolvedValue(refused(500, 'boom'));
    render(<PlanReviewSection task={taskWith('human_review', 'plan_review')} />);
    const retry = await screen.findByRole('button', { name: 'Retry' });
    expect(approve()).toBeDisabled();

    serve(null);
    fireEvent.click(retry);

    await waitFor(() => expect(approve()).toBeEnabled());
  });
});
