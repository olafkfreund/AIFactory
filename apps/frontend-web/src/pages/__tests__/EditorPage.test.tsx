/** Saving in the Files view goes to the project's write route (#2504). */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { useState } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { webAPI } from '../../lib/api-adapter';
import { EditorPage } from '../EditorPage';

vi.mock('@monaco-editor/react', () => ({
  // data-mounted keeps the value the instance started with, so a reused editor shows
  default: function MockEditor(p: { value: string; onChange: (v: string) => void }) {
    const [mounted] = useState(p.value);
    return (
      <textarea aria-label="code" data-mounted={mounted} value={p.value}
        onChange={(e) => { p.onChange(e.target.value); }} />
    );
  },
  loader: { config: vi.fn() },
}));
vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (k: string) => k }) }));

const fetchMock = vi.fn<typeof fetch>();
let disk: Record<string, string> = {};
const puts = () => fetchMock.mock.calls.filter(([, init]) => init?.method === 'PUT');
const ok = () => new Response(JSON.stringify({ success: true }), {
  headers: { 'Content-Type': 'application/json' },
});

beforeEach(() => {
  fetchMock.mockReset().mockImplementation(() => Promise.resolve(ok()));
  vi.stubGlobal('fetch', fetchMock);
  vi.stubGlobal('alert', vi.fn());
  vi.stubGlobal('confirm', vi.fn(() => false));
  disk = { '/x/a.txt': 'old', '/x/b.txt': 'bee' };
  Object.assign(window, {
    API: {
      listDirectory: () => Promise.resolve({
        success: true,
        data: { entries: ['a.txt', 'b.txt'].map((name) => ({ name, path: `/x/${name}`, type: 'file' })) },
      }),
      readFile: (path: string) => Promise.resolve({ success: true, data: { content: disk[path] } }),
      writeFile: webAPI.writeFile,
    },
  });
});
afterEach(() => { vi.unstubAllGlobals(); });

async function editOpenFile() {
  const view = render(<EditorPage projectId="p1" projectPath="/x" />);
  fireEvent.click(await screen.findByText('a.txt'));
  fireEvent.change(await screen.findByLabelText('code'), { target: { value: 'new' } });
  return view;
}

describe('EditorPage save', () => {
  it('puts the content to the project write route and marks the tab saved', async () => {
    await editOpenFile();
    fireEvent.click(screen.getByText('Save'));

    await waitFor(() => { expect(screen.queryByText('Save')).toBeNull(); });
    const [url, init] = puts()[0];
    expect(String(url)).toContain('/files/p1/write?path=%2Fx%2Fa.txt');
    expect(init?.body).toBe(JSON.stringify({ content: 'new' }));
    expect(window.alert).not.toHaveBeenCalled();
  });

  it('saves a tab to the project it was opened in', async () => {
    const view = await editOpenFile();
    view.rerender(<EditorPage projectId="p2" projectPath="/y" />);
    fireEvent.click(screen.getByText('Save'));

    await waitFor(() => { expect(puts()).toHaveLength(1); });
    expect(String(puts()[0][0])).toContain('/files/p1/write?');
  });

  it('keeps text typed during a save marked unsaved', async () => {
    let finish: (r: Response) => void = () => {};
    fetchMock.mockImplementation(() => new Promise((resolve) => { finish = resolve; }));
    await editOpenFile();
    fireEvent.click(screen.getByText('Save'));
    await waitFor(() => { expect(puts()).toHaveLength(1); });
    fireEvent.change(screen.getByLabelText('code'), { target: { value: 'newer' } });
    finish(ok());

    // the save ends: the button is still there because 'newer' was never sent
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(screen.getByText('Save')).toBeTruthy();
  });

  it('saves a file opened after a project switch to the new project', async () => {
    const view = render(<EditorPage projectId="p1" projectPath="/x" />);
    await screen.findByText('a.txt');
    view.rerender(<EditorPage projectId="p2" projectPath="/x" />);
    fireEvent.click(screen.getByText('a.txt'));
    fireEvent.change(await screen.findByLabelText('code'), { target: { value: 'new' } });
    fireEvent.click(screen.getByText('Save'));

    await waitFor(() => { expect(puts()).toHaveLength(1); });
    expect(String(puts()[0][0])).toContain('/files/p2/write?');
  });

  it('gives each file its own editor instance', async () => {
    await editOpenFile();
    fireEvent.click(screen.getByText('b.txt'));

    await waitFor(() => { expect(screen.getByLabelText('code').dataset.mounted).toBe('bee'); });
  });

  it('asks before overwriting a file that changed on disk', async () => {
    await editOpenFile();
    disk['/x/a.txt'] = 'from an agent';
    fireEvent.click(screen.getByText('Save'));
    await waitFor(() => { expect(window.confirm).toHaveBeenCalled(); });
    expect(puts()).toHaveLength(0);

    vi.mocked(window.confirm).mockReturnValue(true);
    fireEvent.click(screen.getByText('Save'));
    await waitFor(() => { expect(puts()).toHaveLength(1); });
  });

  it('saves once when Ctrl+S is pressed twice', async () => {
    await editOpenFile();
    fireEvent.keyDown(window, { key: 's', ctrlKey: true });
    fireEvent.keyDown(window, { key: 's', ctrlKey: true });

    await waitFor(() => { expect(screen.queryByText('Save')).toBeNull(); });
    expect(puts()).toHaveLength(1);
  });

  it('says it could not check the file when the re-read fails', async () => {
    await editOpenFile();
    window.API.readFile = () => Promise.resolve({ success: false, error: 'HTTP 500' });
    fireEvent.click(screen.getByText('Save'));

    await waitFor(() => {
      expect(window.confirm).toHaveBeenCalledWith('Could not check a.txt on disk (HTTP 500). Save anyway?');
    });
    expect(puts()).toHaveLength(0);
  });

  it('keeps a byte order mark that the editor dropped', async () => {
    disk['/x/a.txt'] = '\uFEFFold';
    await editOpenFile();
    fireEvent.click(screen.getByText('Save'));

    await waitFor(() => { expect(puts()).toHaveLength(1); });
    expect(puts()[0][1]?.body).toBe(JSON.stringify({ content: '\uFEFFnew' }));
  });
});
