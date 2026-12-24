/** @vitest-environment jsdom */
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import '../../shared/i18n';
import type { ProjectRepository } from '../../shared/types';
import { RepositoriesSection } from './RepositoriesSection';

const repos: ProjectRepository[] = [
  {
    id: 'primary',
    provider: 'github',
    instance: 'github.com',
    namespace: 'example/main-app',
    role: 'primary',
    primary: true,
    status: 'ok',
    defaultBranch: 'main',
  },
  {
    id: 'secondary',
    provider: 'unresolved',
    instance: 'git.example.com',
    namespace: 'example/shared',
    role: 'service',
    primary: false,
    status: 'unresolved',
    defaultBranch: null,
  },
  {
    id: 'conflict',
    provider: 'gitlab',
    instance: 'gitlab.com',
    namespace: 'example/docs',
    role: 'docs',
    primary: false,
    status: 'conflict',
    defaultBranch: 'stable',
  },
];

const api = {
  listProjectRepositories: vi.fn(),
  addProjectRepository: vi.fn(),
  updateProjectRepository: vi.fn(),
  setPrimaryProjectRepository: vi.fn(),
  removeProjectRepository: vi.fn(),
};

beforeEach(() => {
  vi.resetAllMocks();
  api.listProjectRepositories.mockResolvedValue({ success: true, data: repos });
  api.addProjectRepository.mockResolvedValue({ success: true, data: repos[1] });
  api.updateProjectRepository.mockResolvedValue({
    success: true,
    data: repos[1],
  });
  api.setPrimaryProjectRepository.mockResolvedValue({
    success: true,
    data: repos[1],
  });
  api.removeProjectRepository.mockResolvedValue({ success: true });
  vi.stubGlobal('API', api);
});

afterEach(() => vi.unstubAllGlobals());

async function openRepositories() {
  render(<RepositoriesSection projectId="selected-project-id" />);
  await screen.findByText('github.com/example/main-app');
}

function row(location: string) {
  const item = screen.getByRole('group', { name: location }).closest('li');
  if (!item) throw new Error('Missing repository row');
  return within(item);
}

it('renders providers, role and status badges, and nullable branches for the selected project', async () => {
  await openRepositories();

  const primary = row('github.com/example/main-app');
  expect(primary.getByText('GitHub')).toBeVisible();
  expect(primary.getByText('Primary')).toBeVisible();
  expect(primary.getByText('OK')).toBeVisible();
  expect(primary.getByText('main')).toBeVisible();
  const unresolved = row('git.example.com/example/shared');
  expect(unresolved.getByText('No default branch')).toBeVisible();
  expect(unresolved.getByText('Unresolved')).toBeVisible();
  expect(unresolved.getByText('Unknown provider')).toBeVisible();
  expect(unresolved.getByLabelText('Resolve provider')).toBeEnabled();
  expect(row('gitlab.com/example/docs').getByText('Conflict')).toBeVisible();
  expect(api.listProjectRepositories).toHaveBeenCalledWith('selected-project-id');
});

it('adds a repository by URL with optional fields and refreshes the list', async () => {
  await openRepositories();
  const add = within(screen.getByRole('group', { name: 'Add repository' }));
  fireEvent.change(add.getByLabelText('Repository URL'), {
    target: { value: 'git@gitlab.com:example/new.git' },
  });
  fireEvent.change(add.getByLabelText('Role'), { target: { value: 'docs' } });
  fireEvent.change(add.getByLabelText('Default branch'), {
    target: { value: 'stable' },
  });
  fireEvent.change(add.getByLabelText('Provider'), {
    target: { value: 'gitlab' },
  });
  fireEvent.click(add.getByRole('button', { name: 'Add repository' }));

  expect(api.addProjectRepository).toHaveBeenCalledWith('selected-project-id', {
    url: 'git@gitlab.com:example/new.git',
    role: 'docs',
    default_branch: 'stable',
    provider: 'gitlab',
  });
  await waitFor(() => expect(add.getByLabelText('Repository URL')).toHaveValue(''));
  expect(api.listProjectRepositories).toHaveBeenCalledTimes(2);
});

it('promotes a repository and reflects the demoted row from the server', async () => {
  await openRepositories();
  api.listProjectRepositories.mockResolvedValueOnce({
    success: true,
    data: [
      { ...repos[0], primary: false, role: 'service' },
      { ...repos[1], primary: true, role: 'primary' },
      repos[2],
    ],
  });
  fireEvent.click(
    row('git.example.com/example/shared').getByRole('button', {
      name: 'Set as primary',
    }),
  );

  expect(api.setPrimaryProjectRepository).toHaveBeenCalledWith('selected-project-id', 'secondary');
  await waitFor(() =>
    expect(row('git.example.com/example/shared').getByText('Primary')).toBeVisible(),
  );
  expect(
    row('github.com/example/main-app').getByRole('button', {
      name: 'Set as primary',
    }),
  ).toBeEnabled();
});

it('patches role, branch and the unresolved provider independently', async () => {
  await openRepositories();
  const unresolved = row('git.example.com/example/shared');

  fireEvent.change(unresolved.getByLabelText('Role'), {
    target: { value: 'infra' },
  });
  expect(api.updateProjectRepository).toHaveBeenNthCalledWith(
    1,
    'selected-project-id',
    'secondary',
    { role: 'infra' },
  );

  await waitFor(() => expect(unresolved.getByLabelText('Default branch')).toBeEnabled());
  fireEvent.change(unresolved.getByLabelText('Default branch'), {
    target: { value: 'release' },
  });
  fireEvent.click(unresolved.getByRole('button', { name: 'Update branch' }));
  expect(api.updateProjectRepository).toHaveBeenNthCalledWith(
    2,
    'selected-project-id',
    'secondary',
    { default_branch: 'release' },
  );

  await waitFor(() => expect(unresolved.getByLabelText('Resolve provider')).toBeEnabled());
  fireEvent.change(unresolved.getByLabelText('Resolve provider'), {
    target: { value: 'gitlab' },
  });
  expect(api.updateProjectRepository).toHaveBeenNthCalledWith(
    3,
    'selected-project-id',
    'secondary',
    { provider: 'gitlab' },
  );
  await waitFor(() => expect(unresolved.getByLabelText('Resolve provider')).toBeEnabled());
});

it('asks before removing and can cancel', async () => {
  await openRepositories();
  const remove = row('git.example.com/example/shared').getByRole('button', {
    name: 'Remove repository git.example.com/example/shared',
  });
  fireEvent.click(remove);
  expect(api.removeProjectRepository).not.toHaveBeenCalled();
  fireEvent.click(
    within(screen.getByRole('alertdialog')).getByRole('button', {
      name: 'Cancel',
    }),
  );
  expect(api.removeProjectRepository).not.toHaveBeenCalled();

  api.listProjectRepositories.mockResolvedValueOnce({
    success: true,
    data: [repos[0], repos[2]],
  });
  fireEvent.click(remove);
  fireEvent.click(
    within(screen.getByRole('alertdialog')).getByRole('button', {
      name: 'Remove repository',
    }),
  );
  expect(api.removeProjectRepository).toHaveBeenCalledWith('selected-project-id', 'secondary');
  await waitFor(() =>
    expect(screen.queryByText('git.example.com/example/shared')).not.toBeInTheDocument(),
  );
});

it.each([
  [403, 'Project admin role required'],
  [409, 'Repository already belongs to another project in this organization'],
  [422, 'Unrecognized repository URL'],
])('shows a %s error inline without resetting the form', async (_status, error) => {
  api.addProjectRepository.mockResolvedValueOnce({ success: false, error });
  await openRepositories();
  fireEvent.change(screen.getByLabelText('Repository URL'), {
    target: { value: 'https://example.com/a/b' },
  });
  fireEvent.click(screen.getByRole('button', { name: 'Add repository' }));

  expect(await screen.findByRole('alert')).toHaveTextContent(error);
  expect(screen.getByLabelText('Repository URL')).toHaveValue('https://example.com/a/b');
});

it('shows a row action error in that row, not at the top', async () => {
  api.setPrimaryProjectRepository.mockResolvedValueOnce({
    success: false,
    error: 'Repository conflict',
  });
  await openRepositories();
  const target = row('git.example.com/example/shared');
  fireEvent.click(target.getByRole('button', { name: /primary/i }));
  expect(await target.findByRole('alert')).toHaveTextContent('Repository conflict');
  expect(screen.getAllByRole('alert')).toHaveLength(1);

  fireEvent.click(target.getByRole('button', { name: /primary/i }));
  await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument());
});

it('shows a failed removal in the row it targeted', async () => {
  api.removeProjectRepository.mockResolvedValueOnce({
    success: false,
    error: 'Project admin role required',
  });
  await openRepositories();
  const target = row('git.example.com/example/shared');
  fireEvent.click(
    target.getByRole('button', { name: 'Remove repository git.example.com/example/shared' }),
  );
  fireEvent.click(
    within(screen.getByRole('alertdialog')).getByRole('button', { name: 'Remove repository' }),
  );
  expect(await target.findByRole('alert')).toHaveTextContent('Project admin role required');
});
