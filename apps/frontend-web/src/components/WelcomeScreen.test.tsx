/** @vitest-environment jsdom */
import { expect, it, vi } from 'vitest';
import '@testing-library/jest-dom/vitest';
import { render, screen, within } from '@testing-library/react';
import { WelcomeScreen } from './WelcomeScreen';
import { DEFAULT_PROJECT_SETTINGS } from '../shared/constants/config';
import type { Project } from '../shared/types';

vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));

const base = {
  path: '/home/nonroot/.aifactory/workspaces/demo',
  autoBuildPath: '',
  settings: DEFAULT_PROJECT_SETTINGS as unknown as Project['settings'],
  createdAt: new Date(),
  updatedAt: new Date(),
};

it('shows the slug, never the pod path, in Recent Projects', () => {
  const projects: Project[] = [
    { ...base, id: '1', name: 'Alpha', slug: 'demo', autoBuildPath: '.auto-claude' },
    { ...base, id: '2', name: 'Bravo' },
  ];
  render(
    <WelcomeScreen projects={projects} onNewProject={vi.fn()} onOpenProject={vi.fn()} onSelectProject={vi.fn()} />
  );

  const withSlug = screen.getByRole('button', { name: /Alpha/ });
  expect(within(withSlug).getByText('demo')).toBeInTheDocument();

  const withoutSlug = screen.getByRole('button', { name: /Bravo/ });
  expect(withoutSlug.querySelectorAll('p')).toHaveLength(0);

  expect(screen.queryByText(/nonroot/)).toBeNull();
  expect(screen.getByText('Initialized')).toHaveClass('text-xs');
});
