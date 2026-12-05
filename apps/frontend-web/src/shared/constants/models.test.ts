import { beforeEach, expect, it, vi } from 'vitest';
import * as apiClient from '../../lib/api-client';
import { fetchOllamaModels } from './models';

const models = [{ value: 'ollama:m', label: 'Ollama — m' }];
const apiRequest = vi.spyOn(apiClient, 'apiRequest');

beforeEach(() => {
  apiRequest.mockReset();
  apiRequest.mockResolvedValue({ success: true, data: { models: [{ name: 'm' }] } });
});

it('shares one in-flight request per base URL and caches nothing', async () => {
  const results = await Promise.all([
    fetchOllamaModels('http://o:11434'),
    fetchOllamaModels(' http://o:11434 '),
  ]);
  expect(apiRequest).toHaveBeenCalledTimes(1);
  expect(results).toEqual([models, models]);

  await fetchOllamaModels('http://o:11434');
  expect(apiRequest).toHaveBeenCalledTimes(2);
});

it('sends one request per distinct base URL', async () => {
  await Promise.all([fetchOllamaModels('http://a:11434'), fetchOllamaModels('http://b:11434')]);
  expect(apiRequest).toHaveBeenCalledTimes(2);
});

it('returns [] on failure and asks again next time', async () => {
  apiRequest.mockRejectedValueOnce(new Error('down'));
  expect(await fetchOllamaModels('http://o:11434')).toEqual([]);
  expect(await fetchOllamaModels('http://o:11434')).toEqual(models);
  expect(apiRequest).toHaveBeenCalledTimes(2);
});
