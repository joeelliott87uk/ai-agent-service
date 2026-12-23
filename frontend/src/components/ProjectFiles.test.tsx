import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import ProjectFiles from './ProjectFiles';
import * as api from '../api';
import type { Project, ProjectFile, ProjectFolder } from '../api';

vi.mock('../api', async importOriginal => ({
  ...(await importOriginal<typeof import('../api')>()),
  getProjectFiles: vi.fn(),
  getProjectFile: vi.fn(),
  saveProjectFile: vi.fn(),
  findProjectFiles: vi.fn(),
}));

// The real editor needs a real browser. This stands in for it: a box to type in, with the same things said to the page
vi.mock('./CodeEditor', () => ({
  default: ({ file, open, onChange }: { file: { path: string; content: string; revision: number }; open: string[]; onChange: (path: string, content: string) => void }) => (
    <textarea aria-label="Editor text" data-open={open.join(',')} data-revision={file.revision} value={file.content} onChange={e => onChange(file.path, e.target.value)} />
  ),
}));

const lab: Project = { id: 'p-1', name: 'lab', path: 'C:\\Work\\lab', missing: false, opened_at: '2026-12-23T15:00:00+00:00', locked: [{ path: 'models', missing: false }], agents: [] };
const top: ProjectFolder = {
  path: '', more: false,
  entries: [
    { name: 'models', path: 'models', kind: 'folder', size: null, locked_by: 'models' },
    { name: 'src', path: 'src', kind: 'folder', size: null, locked_by: null },
    { name: 'README.md', path: 'README.md', kind: 'file', size: 20, locked_by: null },
  ],
};
const src: ProjectFolder = { path: 'src', more: false, entries: [{ name: 'train.py', path: 'src/train.py', kind: 'file', size: 11, locked_by: null }] };
const models: ProjectFolder = { path: 'models', more: false, entries: [{ name: 'notes.md', path: 'models/notes.md', kind: 'file', size: 5, locked_by: 'models' }] };

function file(path: string, content: string, extra: Partial<ProjectFile> = {}): ProjectFile {
  return { path, name: path.split('/').pop()!, content, version: 'v1', bom: false, locked_by: null, ...extra };
}

const contents: Record<string, ProjectFile> = {
  'README.md': file('README.md', '# Lab\n'),
  'src/train.py': file('src/train.py', 'STEPS = 10\n'),
  'models/notes.md': file('models/notes.md', 'v1\n', { locked_by: 'models' }),
};

beforeEach(() => {
  vi.mocked(api.getProjectFiles).mockReset().mockImplementation(async (_id, path) => (path === 'src' ? src : path === 'models' ? models : top));
  vi.mocked(api.getProjectFile).mockReset().mockImplementation(async (_id, path) => contents[path]);
  vi.mocked(api.saveProjectFile).mockReset().mockImplementation(async (_id, sent) => ({ path: sent.path, name: sent.path.split('/').pop()!, version: 'v2', locked_by: null }));
  vi.mocked(api.findProjectFiles).mockReset().mockResolvedValue({ files: ['src/train.py', 'README.md'], more: false });
});

async function openFromTree(user: ReturnType<typeof userEvent.setup>, ...names: string[]) {
  for (const name of names) await user.click(await screen.findByRole('treeitem', { name }));
}

describe('ProjectFiles', () => {
  it('shows the project, opens a folder when it is clicked, and marks what is locked for agents', async () => {
    const user = userEvent.setup();
    render(<ProjectFiles project={lab} />);

    expect(await screen.findByRole('treeitem', { name: /models/ })).toHaveAttribute('aria-expanded', 'false');
    expect(screen.getByLabelText('Locked for agents')).toBeInTheDocument();
    expect(screen.queryByRole('treeitem', { name: 'train.py' })).not.toBeInTheDocument();
    expect(screen.getByText('Open a file from the left, or press Ctrl+P to find one by name.')).toBeInTheDocument();

    await openFromTree(user, 'src');

    expect(await screen.findByRole('treeitem', { name: 'train.py' })).toBeInTheDocument();
    expect(screen.getByRole('treeitem', { name: 'src' })).toHaveAttribute('aria-expanded', 'true');

    await openFromTree(user, 'src');

    expect(screen.queryByRole('treeitem', { name: 'train.py' })).not.toBeInTheDocument();
  });

  it('opens files in tabs and goes back to a tab that is already open', async () => {
    const user = userEvent.setup();
    render(<ProjectFiles project={lab} />);

    await openFromTree(user, 'README.md', 'src', 'train.py');

    expect(await screen.findByRole('tab', { name: 'train.py' })).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByLabelText('Editor text')).toHaveValue('STEPS = 10\n');
    expect(screen.getByLabelText('Editor text')).toHaveAttribute('data-open', 'README.md,src/train.py');

    await openFromTree(user, 'README.md');

    expect(screen.getByRole('tab', { name: 'README.md' })).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByLabelText('Editor text')).toHaveValue('# Lab\n');
    expect(api.getProjectFile).toHaveBeenCalledTimes(2);  // not read again
  });

  it('marks a changed file as not saved, saves it with the version it was opened at, and then says saved', async () => {
    const user = userEvent.setup();
    render(<ProjectFiles project={lab} />);

    await openFromTree(user, 'README.md');
    expect(await screen.findByText('Saved')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();

    await user.type(screen.getByLabelText('Editor text'), 'More.');

    expect(screen.getByText('Not saved')).toBeInTheDocument();
    expect(within(screen.getByRole('tab', { name: /README.md/ })).getByLabelText('Not saved')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Save' }));

    expect(api.saveProjectFile).toHaveBeenCalledWith('p-1', { path: 'README.md', content: '# Lab\nMore.', version: 'v1', bom: false });
    expect(await screen.findByText('Saved')).toBeInTheDocument();

    await user.type(screen.getByLabelText('Editor text'), '!');
    await user.click(screen.getByRole('button', { name: 'Save' }));

    expect(vi.mocked(api.saveProjectFile).mock.calls[1][1].version).toBe('v2');  // the version the first save gave back
  });

  it('saves with Ctrl+S, once, and finds a file with Ctrl+P', async () => {
    const user = userEvent.setup();
    render(<ProjectFiles project={lab} />);

    await openFromTree(user, 'README.md');
    await user.type(await screen.findByLabelText('Editor text'), 'x');
    fireEvent.keyDown(window, { key: 's', ctrlKey: true });
    fireEvent.keyDown(window, { key: 's', ctrlKey: true });

    await vi.waitFor(() => expect(screen.getByText('Saved')).toBeInTheDocument());
    expect(api.saveProjectFile).toHaveBeenCalledTimes(1);

    fireEvent.keyDown(window, { key: 'p', ctrlKey: true });

    expect(await screen.findByRole('dialog', { name: 'Open a file by name' })).toBeInTheDocument();
  });

  it('does not save over a file that changed on disk, and lets the person choose which one to keep', async () => {
    vi.mocked(api.saveProjectFile).mockRejectedValueOnce(new api.FileChanged('README.md was changed on disk after you opened it.'));
    const user = userEvent.setup();
    render(<ProjectFiles project={lab} />);

    await openFromTree(user, 'README.md');
    await user.type(await screen.findByLabelText('Editor text'), 'Mine.');
    await user.click(screen.getByRole('button', { name: 'Save' }));

    expect(await screen.findByText('README.md was changed on disk after you opened it, so it was not saved.')).toBeInTheDocument();
    expect(screen.getByText('Not saved')).toBeInTheDocument();
    expect(screen.getByLabelText('Editor text')).toHaveValue('# Lab\nMine.');  // nothing typed is lost

    await user.click(screen.getByRole('button', { name: 'Save mine over it' }));

    expect(vi.mocked(api.saveProjectFile).mock.calls[1][1]).toEqual({ path: 'README.md', content: '# Lab\nMine.', version: null, bom: false });
    expect(await screen.findByText('Saved')).toBeInTheDocument();
    expect(screen.queryByText(/was changed on disk/)).not.toBeInTheDocument();
  });

  it('loads the one on disk when asked, in place of what was typed', async () => {
    vi.mocked(api.saveProjectFile).mockRejectedValueOnce(new api.FileChanged('changed'));
    const user = userEvent.setup();
    render(<ProjectFiles project={lab} />);

    await openFromTree(user, 'README.md');
    await user.type(await screen.findByLabelText('Editor text'), 'Mine.');
    await user.click(screen.getByRole('button', { name: 'Save' }));
    vi.mocked(api.getProjectFile).mockResolvedValueOnce(file('README.md', '# Lab\nAn agent wrote this.\n', { version: 'v9' }));
    await user.click(await screen.findByRole('button', { name: 'Load the one on disk' }));

    await vi.waitFor(() => expect(screen.getByLabelText('Editor text')).toHaveValue('# Lab\nAn agent wrote this.\n'));
    expect(screen.getByLabelText('Editor text')).toHaveAttribute('data-revision', '1');
    expect(screen.getByText('Saved')).toBeInTheDocument();
  });

  it('asks before closing a file that is not saved, and goes to the next tab when one closes', async () => {
    const confirm = vi.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true);
    const user = userEvent.setup();
    render(<ProjectFiles project={lab} />);

    await openFromTree(user, 'README.md', 'src', 'train.py');
    await user.type(await screen.findByLabelText('Editor text'), 'x');
    await user.click(screen.getByRole('button', { name: 'Close train.py' }));

    expect(confirm.mock.calls[0][0]).toBe('Close train.py without saving? What you changed in it will be lost.');
    expect(screen.getByRole('tab', { name: /train.py/ })).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Close train.py' }));

    expect(screen.queryByRole('tab', { name: /train.py/ })).not.toBeInTheDocument();
    expect(screen.getByRole('tab', { name: 'README.md' })).toHaveAttribute('aria-selected', 'true');

    await user.click(screen.getByRole('button', { name: 'Close README.md' }));  // saved, so nothing is asked

    expect(confirm).toHaveBeenCalledTimes(2);
    expect(screen.getByText('Open a file from the left, or press Ctrl+P to find one by name.')).toBeInTheDocument();
  });

  it('says a locked file is locked for agents and still lets the owner save it', async () => {
    const user = userEvent.setup();
    render(<ProjectFiles project={lab} />);

    await user.click(await screen.findByRole('treeitem', { name: /^models/ }));
    await user.click(await screen.findByRole('treeitem', { name: /notes.md/ }));

    expect(await screen.findByText('Locked for agents')).toBeInTheDocument();

    await user.type(screen.getByLabelText('Editor text'), 'mine');
    await user.click(screen.getByRole('button', { name: 'Save' }));

    expect(api.saveProjectFile).toHaveBeenCalledWith('p-1', { path: 'models/notes.md', content: 'v1\nmine', version: 'v1', bom: false });
  });

  it('makes a new file beside the one that is open, shows it in the tree and opens it', async () => {
    vi.mocked(api.saveProjectFile).mockResolvedValue({ path: 'src/eval.py', name: 'eval.py', version: 'v1', locked_by: null });
    const user = userEvent.setup();
    render(<ProjectFiles project={lab} />);

    await openFromTree(user, 'src', 'train.py');
    contents['src/eval.py'] = file('src/eval.py', '');
    await user.click(screen.getByRole('button', { name: 'New file' }));

    expect(screen.getByLabelText('Path of the new file')).toHaveValue('src/');

    await user.type(screen.getByLabelText('Path of the new file'), 'eval.py{Enter}');

    expect(api.saveProjectFile).toHaveBeenCalledWith('p-1', { path: 'src/eval.py', content: '', version: null, create: true });
    expect(await screen.findByRole('tab', { name: 'eval.py' })).toHaveAttribute('aria-selected', 'true');
    expect(screen.queryByLabelText('Path of the new file')).not.toBeInTheDocument();
  });

  it('says why a new file could not be made and keeps what was typed', async () => {
    vi.mocked(api.saveProjectFile).mockRejectedValue(new Error('README.md is already in the project.'));
    const user = userEvent.setup();
    render(<ProjectFiles project={lab} />);

    await user.click(await screen.findByRole('button', { name: 'New file' }));
    await user.type(screen.getByLabelText('Path of the new file'), 'README.md{Enter}');

    expect(await screen.findByRole('alert')).toHaveTextContent('README.md is already in the project.');
    expect(screen.getByLabelText('Path of the new file')).toHaveValue('README.md');
  });

  it('finds a file by name and opens the one chosen with the keyboard', async () => {
    const user = userEvent.setup();
    render(<ProjectFiles project={lab} />);

    await screen.findByRole('tree');
    fireEvent.keyDown(window, { key: 'p', ctrlKey: true });
    await user.type(await screen.findByLabelText('File name'), 'rea');

    await vi.waitFor(() => expect(api.findProjectFiles).toHaveBeenLastCalledWith('p-1', 'rea'));
    expect(await screen.findByRole('option', { name: /train.py/ })).toHaveAttribute('aria-selected', 'true');

    await user.keyboard('{ArrowDown}{Enter}');

    expect(await screen.findByRole('tab', { name: 'README.md' })).toHaveAttribute('aria-selected', 'true');
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('says why a file could not be opened', async () => {
    vi.mocked(api.getProjectFile).mockRejectedValue(new Error('weights.bin is not a text file, so it cannot be opened in the editor.'));
    const user = userEvent.setup();
    render(<ProjectFiles project={lab} />);

    await openFromTree(user, 'README.md');

    expect(await screen.findByRole('alert')).toHaveTextContent('weights.bin is not a text file');
    expect(screen.queryByRole('tab')).not.toBeInTheDocument();
  });
});
