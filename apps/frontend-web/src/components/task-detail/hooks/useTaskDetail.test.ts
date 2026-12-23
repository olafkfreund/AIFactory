import { act, renderHook, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import i18n from '../../../shared/i18n';
import type { Task } from '../../../shared/types';
import { useTaskDetail } from './useTaskDetail';

const task = {
  id: 'p:041-feat',
  specId: '041-feat',
  status: 'human_review',
  reviewReason: 'completed',
  subtasks: [],
} as unknown as Task;

const ok = (data: unknown) => Promise.resolve({ success: true, data });
const preview = (hasConflicts: boolean) =>
  ok({
    preview: {
      files: [],
      conflicts: [],
      summary: {},
      uncommittedChanges: { hasConflicts, files: ['a.txt'], count: 1 },
    },
  });

const api = {
  resolveUncommittedConflicts: vi.fn(),
  mergeWorktree: vi.fn(),
  mergeWorktreePreview: vi.fn(),
};
const original = window.API;

beforeEach(() => {
  // Everything the hook calls on mount answers "nothing there".
  window.API = new Proxy(api, {
    get: (target, name) =>
      name in target
        ? target[name as keyof typeof target]
        : String(name).startsWith('on')
          ? () => () => {}
          : () => Promise.resolve({ success: false }),
  }) as unknown as typeof window.API;
  api.mergeWorktreePreview.mockImplementation(() => preview(true));
});

afterEach(() => {
  window.API = original;
  vi.resetAllMocks();
});

async function merge() {
  const { result } = renderHook(() => useTaskDetail({ task }));
  await act(() => result.current.loadMergePreview());
  await waitFor(() =>
    expect(result.current.mergePreview?.uncommittedChanges?.hasConflicts).toBe(true)
  );
  let outcome: unknown;
  await act(async () => {
    outcome = await result.current.unifiedMerge(false);
  });
  return { outcome, error: result.current.workspaceError };
}

test('stops after merging uncommitted files and says which to commit', async () => {
  api.resolveUncommittedConflicts.mockReturnValue(ok({ resolved: ['a.txt'], message: 'x' }));

  await i18n.changeLanguage('fr');
  const { outcome, error } = await merge();
  await i18n.changeLanguage('en');

  expect(outcome).toEqual({ success: false });
  expect(error).toContain('a.txt');
  expect(error).toContain('Validez-les');
  expect(api.mergeWorktree).not.toHaveBeenCalled();
});

test('goes on to the merge when no file had to be merged', async () => {
  api.resolveUncommittedConflicts.mockReturnValue(ok({ resolved: [], message: '' }));
  api.mergeWorktree.mockReturnValue(ok({ success: true }));

  expect((await merge()).outcome).toMatchObject({ success: true });
});

test('shows the file names git gives when it refuses the merge', async () => {
  const error =
    'error: Your local changes to the following files would be overwritten by merge:\n\ta.txt';
  api.resolveUncommittedConflicts.mockReturnValue(ok({ resolved: [], message: '' }));
  api.mergeWorktree.mockResolvedValue({ success: false, error });

  expect(await merge()).toEqual({ outcome: { success: false }, error });
});
