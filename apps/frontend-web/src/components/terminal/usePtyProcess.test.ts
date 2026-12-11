/**
 * @vitest-environment jsdom
 */

import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { renderHook, waitFor } from '@testing-library/react';
import { usePtyProcess } from './usePtyProcess';
import { useTerminalStore } from '../../stores/terminal-store';

describe('usePtyProcess', () => {
  let createTerminalMock: ReturnType<typeof vi.fn>;
  let restoreTerminalSessionMock: ReturnType<typeof vi.fn>;
  const originalApi = window.API;

  beforeEach(() => {
    useTerminalStore.setState({
      terminals: [],
      layouts: [],
      activeTerminalId: null,
      hasRestoredSessions: false,
    });
    createTerminalMock = vi.fn();
    restoreTerminalSessionMock = vi.fn();
    window.API = {
      createTerminal: createTerminalMock,
      restoreTerminalSession: restoreTerminalSessionMock,
    } as unknown as typeof window.API;
  });

  afterEach(() => {
    window.API = originalApi;
    vi.clearAllMocks();
  });

  it('calls createTerminal and onError only once when createTerminal resolves with an error across rerenders', async () => {
    createTerminalMock.mockResolvedValue({ success: false, error: 'needs admin' });
    const onErrorCalls: string[] = [];

    const { rerender } = renderHook(
      ({ cols, onError }: { cols: number; onError: (err: string) => void }) =>
        usePtyProcess({
          terminalId: 'term-1',
          cwd: '/tmp/project',
          projectPath: '/tmp/project',
          cols,
          rows: 24,
          onError,
        }),
      {
        initialProps: {
          cols: 80,
          onError: (err: string) => {
            onErrorCalls.push(err);
          },
        },
      }
    );

    await waitFor(() => {
      expect(onErrorCalls).toHaveLength(1);
    });

    rerender({
      cols: 100,
      onError: (err: string) => {
        onErrorCalls.push(err);
      },
    });
    rerender({
      cols: 120,
      onError: (err: string) => {
        onErrorCalls.push(err);
      },
    });

    await waitFor(() => {
      expect(createTerminalMock).toHaveBeenCalledTimes(1);
    });
    expect(onErrorCalls).toEqual(['needs admin']);
  });

  it('calls createTerminal and onError only once when createTerminal rejects across rerenders', async () => {
    createTerminalMock.mockRejectedValue(new Error('needs admin'));
    const onErrorCalls: string[] = [];

    const { rerender } = renderHook(
      ({ cols, onError }: { cols: number; onError: (err: string) => void }) =>
        usePtyProcess({
          terminalId: 'term-2',
          cwd: '/tmp/project',
          projectPath: '/tmp/project',
          cols,
          rows: 24,
          onError,
        }),
      {
        initialProps: {
          cols: 80,
          onError: (err: string) => {
            onErrorCalls.push(err);
          },
        },
      }
    );

    await waitFor(() => {
      expect(onErrorCalls).toHaveLength(1);
    });

    rerender({
      cols: 100,
      onError: (err: string) => {
        onErrorCalls.push(err);
      },
    });
    rerender({
      cols: 120,
      onError: (err: string) => {
        onErrorCalls.push(err);
      },
    });

    await waitFor(() => {
      expect(createTerminalMock).toHaveBeenCalledTimes(1);
    });
    expect(onErrorCalls).toEqual(['needs admin']);
  });

  it('calls onCreated and createTerminal once on success even after rerenders', async () => {
    createTerminalMock.mockResolvedValue({ success: true });
    const onCreatedCalls: number[] = [];

    const { rerender } = renderHook(
      ({ cols, onCreated }: { cols: number; onCreated: () => void }) =>
        usePtyProcess({
          terminalId: 'term-3',
          cwd: '/tmp/project',
          projectPath: '/tmp/project',
          cols,
          rows: 24,
          onCreated,
        }),
      {
        initialProps: {
          cols: 80,
          onCreated: () => {
            onCreatedCalls.push(1);
          },
        },
      }
    );

    await waitFor(() => {
      expect(onCreatedCalls).toHaveLength(1);
    });

    rerender({
      cols: 100,
      onCreated: () => {
        onCreatedCalls.push(1);
      },
    });
    rerender({
      cols: 120,
      onCreated: () => {
        onCreatedCalls.push(1);
      },
    });

    await waitFor(() => {
      expect(createTerminalMock).toHaveBeenCalledTimes(1);
    });
    expect(onCreatedCalls).toHaveLength(1);
  });

  it('retries createTerminal when cwd changes after a failure', async () => {
    createTerminalMock.mockResolvedValue({ success: false, error: 'needs admin' });
    const onError = vi.fn();

    const { rerender } = renderHook(
      ({ cwd }: { cwd: string }) =>
        usePtyProcess({
          terminalId: 'term-4',
          cwd,
          projectPath: '/tmp/project',
          cols: 80,
          rows: 24,
          onError,
        }),
      {
        initialProps: {
          cwd: '/tmp/project-a',
        },
      }
    );

    await waitFor(() => {
      expect(onError).toHaveBeenCalledTimes(1);
    });
    expect(createTerminalMock).toHaveBeenCalledTimes(1);

    rerender({ cwd: '/tmp/project-b' });

    await waitFor(() => {
      expect(createTerminalMock).toHaveBeenCalledTimes(2);
    });
  });
});
