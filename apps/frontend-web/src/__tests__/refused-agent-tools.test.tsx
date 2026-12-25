/** @vitest-environment jsdom */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import '../shared/i18n';
import { webAPI } from '../lib/api-adapter';
import { useProjectStore } from '../stores/project-store';
import { AgentTools } from '../components/AgentTools';
import { Toaster } from '../components/ui/toaster';
import { TooltipProvider } from '../components/ui/tooltip';

// #2505: PATCH /env is refused (admin only). The page must not look saved.
const env = {
  mcpServers: { context7Enabled: true },
  customMcpServers: [{ id: 'mine', name: 'Mine', type: 'command', command: 'x' }],
};

// What the server holds at the reload: different from both the first load and the click.
const later = { ...env, customMcpServers: [{ ...env.customMcpServers[0], name: 'Renamed' }] };

function answer(status: number, body: unknown) {
  return new Response(JSON.stringify(body), { status });
}

async function open(reload: () => Response | Promise<Response> = () => answer(200, { success: true, data: later }), beforeRefusal = () => {}) {
  const project = { id: 'p1', name: 'P', path: '/p', autoBuildPath: '.aifactory' };
  let refused = false;
  const fetchMock = vi.fn(async (_url: string, init?: RequestInit) => {
    if (init?.method === 'PATCH') {
      refused = true;
      beforeRefusal();
      return answer(403, { detail: 'Admin role required' });
    }
    if (_url.includes('/projects/p2/')) return answer(200, { success: true, data: env });
    return refused ? reload() : answer(200, { success: true, data: env });
  });
  vi.stubGlobal('fetch', fetchMock);
  Object.assign(window, { API: webAPI });
  useProjectStore.setState({
    projects: [project, { ...project, id: 'p2' }] as never,
    selectedProjectId: 'p1',
  });
  render(<TooltipProvider><AgentTools /><Toaster /></TooltipProvider>);
  await screen.findByText('Mine');
  return fetchMock;
}

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe('AgentTools when the server refuses a save', () => {
  it('shows the server value again and the reason', async () => {
    const fetchMock = await open();
    const context7 = screen.getAllByRole('switch')[0];
    expect(context7).toBeChecked();
    fireEvent.click(context7);
    expect(await screen.findByText('Admin role required')).toBeInTheDocument();
    expect(await screen.findByText('Renamed')).toBeInTheDocument();
    expect(context7).toBeChecked();
    // loaded, refused PATCH, loaded again
    expect(fetchMock.mock.calls.filter(([, i]) => i?.method === 'PATCH')).toHaveLength(1);
    expect(fetchMock.mock.calls.filter(([u]) => u.endsWith('/projects/p1/env'))).toHaveLength(3);
  });

  it('does not reload a project that is no longer selected', async () => {
    const fetchMock = await open(undefined, () => useProjectStore.setState({ selectedProjectId: 'p2' }));
    fireEvent.click(screen.getAllByRole('switch')[0]);
    await waitFor(() => expect(fetchMock.mock.calls.some(([, i]) => i?.method === 'PATCH')).toBe(true));
    await new Promise((resolve) => setTimeout(resolve, 50)); // let the refusal be handled
    // loaded, refused PATCH, no second load
    expect(fetchMock.mock.calls.filter(([u]) => u.endsWith('/projects/p1/env'))).toHaveLength(2);
  });

  it('drops the reload when the project changes while it runs', async () => {
    let reloaded = false;
    await open(async () => {
      useProjectStore.setState({ selectedProjectId: 'p2' });
      await new Promise((resolve) => setTimeout(resolve, 20)); // p2 loads first
      reloaded = true;
      return answer(200, { success: true, data: later });
    });
    fireEvent.click(screen.getAllByRole('switch')[0]);
    await waitFor(() => expect(reloaded).toBe(true));
    await new Promise((resolve) => setTimeout(resolve, 50)); // let the reload be handled
    expect(screen.getByText('Mine')).toBeInTheDocument();
    expect(screen.queryByText('Renamed')).not.toBeInTheDocument();
  });

  it('brings a deleted custom server back when the reload fails too', async () => {
    await open(() => answer(500, { detail: 'down' }));
    fireEvent.click(screen.getByTitle('Delete'));
    expect(screen.queryByText('Mine')).not.toBeInTheDocument(); // optimistic
    await waitFor(() => expect(screen.getByText('Mine')).toBeInTheDocument());
  });
});
