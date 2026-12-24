import { afterEach, describe, expect, it, vi } from 'vitest';
import { webAPI } from '../api-adapter';
import type { ProjectRepository, ServiceKeySummary } from '../../shared/types';

vi.mock('../websocket', () => ({ wsManager: {}, terminalWs: {} }));

const repo = {
  id: 'repo-b',
  provider: 'unresolved',
  instance: 'git.example.com',
  namespace: 'org/repo',
  defaultBranch: null,
  role: 'primary',
  primary: true,
  status: 'unresolved',
} satisfies ProjectRepository;
const serviceKey = {
  id: 'key-c',
  name: 'Registry',
  scopes: ['registry:read'],
  key_preview: 'acw_fake',
  created_by: null,
  created_at: '2026-12-07T15:00:00',
  expires_at: '2027-03-07T15:00:00',
  last_used_at: null,
} satisfies ServiceKeySummary;
const createKeyBody = {
  name: serviceKey.name,
  scopes: serviceKey.scopes,
  expires_in_days: 90,
};
const addBody = {
  url: 'https://git.example.com/org/repo',
  role: 'docs',
  default_branch: 'stable',
  provider: 'gitlab',
} as const;
const updateBody = {
  role: 'infra',
  default_branch: 'main',
  provider: 'github',
} as const;
const projectEndpoint = '/api/projects/project-a/repositories';
const serviceEndpoint = '/api/orgs/org-a/service-keys';

const requests = [
  {
    method: 'GET',
    path: projectEndpoint,
    call: () => webAPI.listProjectRepositories('project-a'),
    data: [repo],
  },
  {
    method: 'POST',
    path: projectEndpoint,
    call: () => webAPI.addProjectRepository('project-a', addBody),
    body: addBody,
    data: repo,
    status: 201,
  },
  {
    method: 'PATCH',
    path: `${projectEndpoint}/repo-b`,
    call: () => webAPI.updateProjectRepository('project-a', 'repo-b', updateBody),
    body: updateBody,
    data: repo,
  },
  {
    method: 'POST',
    path: `${projectEndpoint}/repo-b:primary`,
    call: () => webAPI.setPrimaryProjectRepository('project-a', 'repo-b'),
    data: repo,
  },
  {
    method: 'DELETE',
    path: `${projectEndpoint}/repo-b`,
    call: () => webAPI.removeProjectRepository('project-a', 'repo-b'),
    status: 204,
  },
  {
    method: 'GET',
    path: serviceEndpoint,
    call: () => webAPI.listServiceKeys('org-a'),
    data: [serviceKey],
  },
  {
    method: 'POST',
    path: serviceEndpoint,
    call: () => webAPI.createServiceKey('org-a', createKeyBody),
    body: createKeyBody,
    data: { ...serviceKey, key: 'one-time-sentinel' },
    status: 201,
  },
  {
    method: 'DELETE',
    path: `${serviceEndpoint}/key-c`,
    call: () => webAPI.revokeServiceKey('org-a', 'key-c'),
    status: 204,
  },
];

afterEach(() => vi.unstubAllGlobals());

describe.each(requests)('$method $path', ({ method, path, call, body, data, status = 200 }) => {
  it('uses the HTTP contract and wraps success', async () => {
    const fetch = vi.fn().mockResolvedValue(
      new Response(data === undefined ? null : JSON.stringify(data), {
        status,
      }),
    );
    vi.stubGlobal('fetch', fetch);

    await expect(call()).resolves.toEqual(
      data === undefined ? { success: true } : { success: true, data },
    );
    expect(fetch).toHaveBeenCalledExactlyOnceWith(
      path,
      expect.objectContaining({
        method,
        body: body === undefined ? undefined : JSON.stringify(body),
      }),
    );
  });

  it.each([
    { status: 403, detail: 'Forbidden', error: 'Forbidden' },
    { status: 409, detail: 'Conflict', error: 'Conflict' },
    {
      status: 422,
      detail: [{ loc: ['body', 'name'], msg: 'Invalid value' }],
      error: 'Invalid value',
    },
  ])('wraps a $status response', async ({ status: errorStatus, detail, error }) => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(new Response(JSON.stringify({ detail }), { status: errorStatus })),
    );

    await expect(call()).resolves.toEqual({ success: false, error });
  });
});
