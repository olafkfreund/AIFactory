import { expect, it } from 'vitest';
import { REVIEW_REASON_BADGES } from '../../shared/constants';
import en from '../../shared/i18n/locales/en/tasks.json';
import fr from '../../shared/i18n/locales/fr/tasks.json';
import ptBR from '../../shared/i18n/locales/pt-BR/tasks.json';

// #2370: the task window translates the badge, so every language needs every label.
it.each([['en', en], ['fr', fr], ['pt-BR', ptBR]] as const)('%s has every review-reason label', (_name, messages) => {
  const labels: Record<string, string> = messages.reviewReason;
  for (const { labelKey } of Object.values(REVIEW_REASON_BADGES)) {
    expect(labels[labelKey.replace('reviewReason.', '')], labelKey).toBeTruthy();
  }
});
