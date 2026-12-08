/** @vitest-environment jsdom */
import { expect, it, vi } from 'vitest';
import '@testing-library/jest-dom/vitest';
import { render, screen } from '@testing-library/react';
import { GeneralSettings } from './GeneralSettings';
import { DEFAULT_PROJECT_SETTINGS } from '../../shared/constants/config';
import type { Project } from '../../shared/types';
import en from '../../shared/i18n/locales/en/settings.json';
import fr from '../../shared/i18n/locales/fr/settings.json';
import ptBR from '../../shared/i18n/locales/pt-BR/settings.json';

vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));

const settings = DEFAULT_PROJECT_SETTINGS as unknown as Project['settings'];

it('says under Notifications that email follows Preferences', () => {
  const project: Project = {
    id: '1',
    name: 'Alpha',
    path: '/p',
    autoBuildPath: '.auto-claude',
    settings,
    createdAt: new Date(),
    updatedAt: new Date(),
  };
  render(
    <GeneralSettings
      project={project}
      settings={settings}
      setSettings={vi.fn()}
      versionInfo={null}
      isCheckingVersion={false}
      isUpdating={false}
      handleInitialize={vi.fn()}
    />
  );
  expect(screen.getByText('projectSections.general.notificationsHint')).toBeInTheDocument();
});

it.each([['en', en], ['fr', fr], ['pt-BR', ptBR]])('%s has the hint text', (_locale, messages) => {
  expect(messages.projectSections.general.notificationsHint.trim()).not.toBe('');
});
