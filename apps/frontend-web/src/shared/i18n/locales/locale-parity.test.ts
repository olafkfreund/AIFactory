import { expect, it } from 'vitest';
import en from './en/settings.json';
import fr from './fr/settings.json';
import ptBR from './pt-BR/settings.json';

function messageKeys(messages: Record<string, unknown>, prefix = ''): string[] {
  return Object.entries(messages)
    .flatMap(([key, value]) => {
      const path = prefix + key;
      if (value && typeof value === 'object') {
        return messageKeys(value as Record<string, unknown>, `${path}.`);
      }
      expect(typeof value === 'string' && value.trim().length > 0, path).toBe(true);
      return [path];
    })
    .sort();
}

it.each([
  ['fr', fr],
  ['pt-BR', ptBR],
] as const)('%s has every repository and service key message', (_locale, locale) => {
  expect(messageKeys(locale.projectSections.repositories)).toEqual(
    messageKeys(en.projectSections.repositories),
  );
  expect(messageKeys(locale.sections.serviceKeys)).toEqual(messageKeys(en.sections.serviceKeys));
});
