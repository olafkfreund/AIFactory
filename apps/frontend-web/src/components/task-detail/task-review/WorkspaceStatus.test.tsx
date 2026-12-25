import { fireEvent, render, screen } from '@testing-library/react';
import { expect, test, vi } from 'vitest';
import '../../../shared/i18n';
import en from '../../../shared/i18n/locales/en/taskReview.json';
import fr from '../../../shared/i18n/locales/fr/taskReview.json';
import ptBR from '../../../shared/i18n/locales/pt-BR/taskReview.json';
import type { Task, WorktreeStatus } from '../../../shared/types';
import { WorkspaceStatus } from './WorkspaceStatus';

const renderStatus = (mergeInProgress: boolean, over: Record<string, unknown> = {}) => {
  const props = {
    task: { id: 'p:041-feat', specId: '041-feat' } as unknown as Task,
    worktreeStatus: { exists: true } as WorktreeStatus,
    workspaceError: null,
    stageOnly: false,
    mergePreview: {
      files: [],
      conflicts: [],
      summary: {},
      gitConflicts: { mergeInProgress },
    } as never,
    isLoadingPreview: false,
    isMerging: false,
    isDiscarding: false,
    mergeStep: 'idle' as const,
    onShowDiffDialog: vi.fn(),
    onShowDiscardDialog: vi.fn(),
    onShowConflictDialog: vi.fn(),
    onLoadMergePreview: vi.fn(),
    onStageOnlyChange: vi.fn(),
    onMerge: vi.fn(),
    onAbortMerge: vi.fn(),
    ...over,
  };
  render(<WorkspaceStatus {...props} />);
  return props;
};

const abortButton = () => screen.queryByRole('button', { name: /abort merge/i });

test('offers to abort an open merge, and aborts only after confirmation', () => {
  const props = renderStatus(true);

  fireEvent.click(abortButton()!);
  expect(props.onAbortMerge).not.toHaveBeenCalled();
  expect(screen.getByRole('alertdialog')).toHaveTextContent(/conflict resolutions/);
  expect(screen.getByRole('alertdialog')).toHaveTextContent(/task's worktree/);
  expect(screen.getByRole('alertdialog')).toHaveTextContent(/Stage only/);
  expect(screen.getByRole('alertdialog')).toHaveTextContent(/may still be running/);

  fireEvent.click(screen.getByRole('button', { name: /abort and discard/i }));
  expect(props.onAbortMerge).toHaveBeenCalledTimes(1);
});

test('no button when no merge is open', () => {
  renderStatus(false);
  expect(abortButton()).toBeNull();
});

test('offers to abort a merge open only in the task worktree', () => {
  renderStatus(false, {
    mergePreview: {
      files: [],
      conflicts: [],
      summary: {},
      gitConflicts: { mergeInProgress: false, worktreeMergeInProgress: true },
    } as never,
  });
  expect(abortButton()).not.toBeNull();
});

test('no button when the server would refuse the abort', () => {
  renderStatus(true, {
    mergePreview: {
      files: [],
      conflicts: [],
      summary: {},
      gitConflicts: { mergeInProgress: true, abortMergeBlocked: true },
    } as never,
  });
  expect(abortButton()).toBeNull();
});

test('shows why an abort failed', () => {
  renderStatus(true, { workspaceError: 'Main project: error: not uptodate' });
  expect(screen.getByText('Main project: error: not uptodate')).toBeInTheDocument();
});

test.each([
  ['en', en, 'newly added files are deleted'],
  ['fr', fr, 'fichiers nouvellement ajoutés sont supprimés'],
  ['pt-BR', ptBR, 'arquivos recém-adicionados são excluídos'],
])('%s abort text covers a worktree merge', (_locale, locale, added) => {
  expect(locale.merge.abort.notice).toContain('worktree');
  expect(locale.merge.abort.description).toContain('worktree');
  expect(locale.merge.abort.description).toContain(added);
});

// The work to merge and the error draw the progress block, where the button was before #2397.
test.each([{ isMerging: true }, { mergeStep: 'merging' }])('no button while a merge is running %o', (running) => {
  renderStatus(true, {
    worktreeStatus: { exists: true, filesChanged: 1 } as WorktreeStatus,
    workspaceError: 'failed',
    ...running,
  });
  expect(abortButton()).toBeNull();
});

test('button is disabled while aborting', () => {
  renderStatus(true, { isAbortingMerge: true });
  expect(screen.getByRole('button', { name: /aborting/i })).toBeDisabled();
});

// locale-parity.test.ts reads settings.json only.
test.each([
  ['fr', fr],
  ['pt-BR', ptBR],
])('%s has every abort merge message', (_locale, locale) => {
  expect(Object.keys(locale.merge.abort)).toEqual(Object.keys(en.merge.abort));
  expect(Object.values(locale.merge.abort).filter((v) => !v.trim())).toEqual([]);
});
