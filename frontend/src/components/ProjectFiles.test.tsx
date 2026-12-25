import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useProjectFiles } from './ProjectFiles';
import * as api from '../api';
import type { Project, ProjectFile, ProjectFolder } from '../api';

vi.mock('../api', async importOriginal => ({
  ...(await importOriginal<typeof import('../api')>()),
  getProjectFiles: vi.fn(),
  getProjectFile: vi.fn(),
  saveProjectFile: vi.fn(),
  findProjectFiles: vi.fn(),
  makeProjectFolder: vi.fn(),
  moveInProject: vi.fn(),
  deleteFromProject: vi.fn(),
  restoreToProject: vi.fn(),
  getCodeSettings: vi.fn(),
  saveCodeSettings: vi.fn(),
}));

// The parts are laid out by the Code window. Here they are put one after another, with the two buttons the window
// has for what it can do and for the editor's settings
function ProjectFiles({ project, onProject }: { project: Project; onProject?: (project: Project) => void }) {
  const files = useProjectFiles(project, onProject);

  return (
    <div data-testid="frame" className={files.dark ? 'dark' : ''}>
      {files.tree}
      {files.editor}
      {files.status}
      <button type="button" onClick={files.command}>Commands</button>
      <button type="button" onClick={files.set}>Editor settings</button>
      {files.extras}
    </div>
  );
}

// The real editor needs a real browser. This stands in for it: a box to type in, with the same things said to the page
vi.mock('./CodeEditor', () => ({
  default: ({ file, open, settings, onChange }: { file: { path: string; content: string; revision: number }; open: string[]; settings: { theme: string; font_size: number }; onChange: (path: string, content: string) => void }) => (
    <textarea
      aria-label="Editor text" data-path={file.path} data-open={open.join(',')} data-revision={file.revision} data-theme={settings.theme} data-size={settings.font_size}
      value={file.content} onChange={e => onChange(file.path, e.target.value)}
    />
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
  vi.mocked(api.makeProjectFolder).mockReset();
  vi.mocked(api.moveInProject).mockReset();
  vi.mocked(api.deleteFromProject).mockReset();
  vi.mocked(api.restoreToProject).mockReset();
  vi.mocked(api.getCodeSettings).mockReset().mockResolvedValue({ ...api.CODE_DEFAULTS });
  vi.mocked(api.saveCodeSettings).mockReset().mockImplementation(async sent => sent);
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
  it('makes a new folder beside what was clicked on, from the menu on a row', async () => {
    vi.mocked(api.makeProjectFolder).mockResolvedValue({ path: 'src/utils', name: 'utils' });
    const user = userEvent.setup();
    render(<ProjectFiles project={lab} />);

    await user.click(await screen.findByRole('button', { name: 'More for src' }));
    await user.click(screen.getByRole('menuitem', { name: 'New folder here' }));

    expect(screen.queryByRole('menu')).not.toBeInTheDocument();
    expect(screen.getByLabelText('Path of the new folder')).toHaveValue('src/');

    await user.type(screen.getByLabelText('Path of the new folder'), 'utils{Enter}');

    expect(api.makeProjectFolder).toHaveBeenCalledWith('p-1', 'src/utils');
    await vi.waitFor(() => expect(screen.queryByLabelText('Path of the new folder')).not.toBeInTheDocument());
    expect(api.getProjectFiles).toHaveBeenCalledWith('p-1', 'src/utils');
  });

  it('renames a folder, and its open file, what was typed in it and its locks all follow', async () => {
    const after = { ...lab, locked: [{ path: 'weights', missing: false }] };
    vi.mocked(api.moveInProject).mockResolvedValue({ from: 'src', to: 'code', kind: 'folder', project: after });
    const onProject = vi.fn();
    const user = userEvent.setup();
    render(<ProjectFiles project={lab} onProject={onProject} />);

    await openFromTree(user, 'src', 'train.py');
    await user.type(await screen.findByLabelText('Editor text'), '# mine');
    vi.mocked(api.getProjectFiles).mockImplementation(async (_id, path) => (path === 'code' ? { ...src, path: 'code', entries: [{ ...src.entries[0], path: 'code/train.py' }] } : { ...top, entries: [{ ...top.entries[1], name: 'code', path: 'code' }] }));
    fireEvent.contextMenu(screen.getByRole('treeitem', { name: 'src' }));
    await user.click(screen.getByRole('menuitem', { name: 'Move to…' }));

    const box = screen.getByLabelText('New path for src');

    expect(box).toHaveValue('src');

    await user.clear(box);
    await user.type(box, 'code{Enter}');

    expect(api.moveInProject).toHaveBeenCalledWith('p-1', 'src', 'code');
    await vi.waitFor(() => expect(screen.getByLabelText('Editor text')).toHaveAttribute('data-path', 'code/train.py'));
    expect(screen.getByLabelText('Editor text')).toHaveValue('STEPS = 10\n# mine');  // what was typed and not saved came along
    expect(screen.getByText('Not saved')).toBeInTheDocument();
    expect(onProject).toHaveBeenCalledWith(after);
    expect(await screen.findByRole('treeitem', { name: 'code' })).toHaveAttribute('aria-expanded', 'true');

    await user.click(screen.getByRole('button', { name: 'Save' }));

    expect(vi.mocked(api.saveProjectFile).mock.calls[0][1].path).toBe('code/train.py');
  });

  it('renames with F2 and does nothing when the name is left as it was', async () => {
    const user = userEvent.setup();
    render(<ProjectFiles project={lab} />);

    fireEvent.keyDown(await screen.findByRole('treeitem', { name: 'README.md' }), { key: 'F2' });
    await user.type(screen.getByLabelText('New name for README.md'), '{Enter}');

    expect(api.moveInProject).not.toHaveBeenCalled();
    expect(screen.queryByLabelText('New name for README.md')).not.toBeInTheDocument();
  });

  it('renames in place from the right-click menu, keeping the file in its folder', async () => {
    vi.mocked(api.moveInProject).mockResolvedValue({ from: 'src/train.py', to: 'src/fit.py', kind: 'file', project: lab });
    const user = userEvent.setup();
    render(<ProjectFiles project={lab} />);

    await user.click(await screen.findByRole('treeitem', { name: 'src' }));
    fireEvent.contextMenu(await screen.findByRole('treeitem', { name: 'train.py' }));
    await user.click(screen.getByRole('menuitem', { name: 'Rename' }));

    const box = screen.getByLabelText('New name for train.py');

    expect(box).toHaveValue('train.py');

    await user.clear(box);
    await user.type(box, 'fit.py{Enter}');

    expect(api.moveInProject).toHaveBeenCalledWith('p-1', 'src/train.py', 'src/fit.py');
  });

  it('will not rename to a name with a slash, and Escape leaves the name alone', async () => {
    const user = userEvent.setup();
    render(<ProjectFiles project={lab} />);

    fireEvent.keyDown(await screen.findByRole('treeitem', { name: 'README.md' }), { key: 'F2' });
    await user.clear(screen.getByLabelText('New name for README.md'));
    await user.type(screen.getByLabelText('New name for README.md'), 'docs/README.md{Enter}');

    expect(await screen.findByRole('alert')).toHaveTextContent('A name cannot have a slash in it');

    fireEvent.keyDown(screen.getByRole('treeitem', { name: 'README.md' }), { key: 'F2' });
    await user.type(screen.getByLabelText('New name for README.md'), 'x{Escape}');

    expect(api.moveInProject).not.toHaveBeenCalled();
    expect(screen.getByRole('treeitem', { name: 'README.md' })).toBeInTheDocument();
  });

  it('moves a file into the folder it is dragged onto, and opens that folder', async () => {
    vi.mocked(api.moveInProject).mockResolvedValue({ from: 'README.md', to: 'src/README.md', kind: 'file', project: lab });
    render(<ProjectFiles project={lab} />);

    const file = (await screen.findByRole('treeitem', { name: 'README.md' })).parentElement!;
    const folder = screen.getByRole('treeitem', { name: 'src' }).parentElement!;
    const carried = { setData: vi.fn(), effectAllowed: '', dropEffect: '' };

    fireEvent.dragStart(file, { dataTransfer: carried });
    fireEvent.dragOver(folder, { dataTransfer: carried });

    expect(folder).toHaveClass('dropInto');

    fireEvent.drop(folder, { dataTransfer: carried });

    await vi.waitFor(() => expect(api.moveInProject).toHaveBeenCalledWith('p-1', 'README.md', 'src/README.md'));
    await vi.waitFor(() => expect(screen.getByRole('treeitem', { name: 'src' })).toHaveAttribute('aria-expanded', 'true'));
    expect(folder).not.toHaveClass('dropInto');
  });

  it('moves a file out to the top when dropped on the empty part of the list, and onto a file means that file\'s folder', async () => {
    vi.mocked(api.moveInProject).mockResolvedValue({ from: 'src/train.py', to: 'train.py', kind: 'file', project: lab });
    const user = userEvent.setup();
    render(<ProjectFiles project={lab} />);

    await user.click(await screen.findByRole('treeitem', { name: 'src' }));

    const file = (await screen.findByRole('treeitem', { name: 'train.py' })).parentElement!;
    const carried = { setData: vi.fn(), effectAllowed: '', dropEffect: '' };

    fireEvent.dragStart(file, { dataTransfer: carried });
    fireEvent.drop(screen.getByRole('treeitem', { name: 'README.md' }).parentElement!, { dataTransfer: carried });

    await vi.waitFor(() => expect(api.moveInProject).toHaveBeenCalledWith('p-1', 'src/train.py', 'train.py'));

    vi.mocked(api.moveInProject).mockClear();
    fireEvent.dragStart(screen.getByRole('treeitem', { name: 'README.md' }).parentElement!, { dataTransfer: carried });
    fireEvent.drop(screen.getByRole('tree'), { dataTransfer: carried });

    expect(api.moveInProject).not.toHaveBeenCalled();  // it is at the top already
  });

  it('does not move a folder into itself or a file to where it already is, and says why a move was refused', async () => {
    const user = userEvent.setup();
    render(<ProjectFiles project={lab} />);

    await user.click(await screen.findByRole('treeitem', { name: 'src' }));

    const folder = screen.getByRole('treeitem', { name: 'src' }).parentElement!;
    const inside = (await screen.findByRole('treeitem', { name: 'train.py' })).parentElement!;
    const carried = { setData: vi.fn(), effectAllowed: '', dropEffect: '' };

    fireEvent.dragStart(folder, { dataTransfer: carried });
    fireEvent.dragOver(inside, { dataTransfer: carried });
    expect(folder).not.toHaveClass('dropInto');
    fireEvent.drop(inside, { dataTransfer: carried });

    fireEvent.dragStart(inside, { dataTransfer: carried });
    fireEvent.drop(folder, { dataTransfer: carried });

    expect(api.moveInProject).not.toHaveBeenCalled();

    vi.mocked(api.moveInProject).mockRejectedValue(new Error('models is locked, so nothing can be moved into it.'));
    fireEvent.dragStart(inside, { dataTransfer: carried });
    fireEvent.drop(screen.getByRole('treeitem', { name: /^models/ }).parentElement!, { dataTransfer: carried });

    expect(await screen.findByRole('alert')).toHaveTextContent('models is locked');
  });

  it('copies the whole path the way this computer writes it, or the path inside the project', async () => {
    const user = userEvent.setup();
    const written = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', { value: { writeText: written }, configurable: true });
    render(<ProjectFiles project={lab} />);

    await user.click(await screen.findByRole('treeitem', { name: 'src' }));
    fireEvent.contextMenu(await screen.findByRole('treeitem', { name: 'train.py' }));
    await user.click(screen.getByRole('menuitem', { name: 'Copy path' }));

    expect(written).toHaveBeenCalledWith('C:\\Work\\lab\\src\\train.py');

    fireEvent.contextMenu(screen.getByRole('treeitem', { name: 'train.py' }));
    await user.click(screen.getByRole('menuitem', { name: 'Copy path in project' }));

    expect(written).toHaveBeenLastCalledWith('src/train.py');
  });

  it('deletes a file, closes its tab, and puts it back when asked', async () => {
    vi.mocked(api.deleteFromProject).mockResolvedValue({ id: 'a'.repeat(32), path: 'README.md' });
    vi.mocked(api.restoreToProject).mockResolvedValue({ path: 'README.md', kind: 'file' });
    const user = userEvent.setup();
    render(<ProjectFiles project={lab} />);

    await openFromTree(user, 'README.md');
    await screen.findByRole('tab', { name: 'README.md' });
    fireEvent.keyDown(screen.getByRole('treeitem', { name: 'README.md' }), { key: 'Delete' });

    expect(await screen.findByText('Deleted README.md. It can be put back for a week.')).toBeInTheDocument();
    expect(api.deleteFromProject).toHaveBeenCalledWith('p-1', 'README.md');
    expect(screen.queryByRole('tab', { name: 'README.md' })).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Put it back' }));

    expect(api.restoreToProject).toHaveBeenCalledWith('p-1', 'a'.repeat(32));
    await vi.waitFor(() => expect(screen.queryByText(/It can be put back/)).not.toBeInTheDocument());
  });

  it('asks before deleting something with unsaved changes in it, and says why a delete failed', async () => {
    vi.mocked(api.deleteFromProject).mockRejectedValue(new Error('That could not be deleted: Access is denied.'));
    const confirm = vi.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true);
    const user = userEvent.setup();
    render(<ProjectFiles project={lab} />);

    await openFromTree(user, 'src', 'train.py');
    await user.type(await screen.findByLabelText('Editor text'), 'x');
    await user.click(screen.getByRole('button', { name: 'More for src' }));
    await user.click(screen.getByRole('menuitem', { name: 'Delete' }));

    expect(confirm.mock.calls[0][0]).toBe('Delete src? What you changed in train.py and have not saved will be lost.');
    expect(api.deleteFromProject).not.toHaveBeenCalled();

    await user.click(screen.getByRole('button', { name: 'More for src' }));
    await user.click(screen.getByRole('menuitem', { name: 'Delete' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('That could not be deleted: Access is denied.');
    expect(screen.getByRole('tab', { name: /train.py/ })).toBeInTheDocument();  // nothing was closed, since nothing was deleted
  });

  it('lists what can be done, narrows it as words are typed, and does the one chosen', async () => {
    const user = userEvent.setup();
    render(<ProjectFiles project={lab} />);

    await openFromTree(user, 'README.md');
    await screen.findByRole('tab', { name: 'README.md' });
    fireEvent.keyDown(window, { key: 'P', ctrlKey: true, shiftKey: true });

    const palette = within(await screen.findByRole('dialog', { name: 'Commands' }));

    expect(palette.getByRole('option', { name: /Save README.md/ })).toHaveTextContent('Ctrl+S');
    expect(palette.getByRole('option', { name: /Every editor command/ })).toBeInTheDocument();

    await user.type(palette.getByLabelText('Command'), 'dark theme');

    expect(palette.getAllByRole('option').map(option => option.textContent)).toEqual(['Theme: Dark', 'Theme: High contrast dark']);

    await user.keyboard('{Enter}');

    expect(api.saveCodeSettings).toHaveBeenCalledWith({ ...api.CODE_DEFAULTS, theme: 'vs-dark' });
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(screen.getByLabelText('Editor text')).toHaveAttribute('data-theme', 'vs-dark');
    expect(screen.getByTestId('frame')).toHaveClass('dark');  // the frame goes dark with the editor
  });

  it('offers only what makes sense with no file open', async () => {
    const user = userEvent.setup();
    render(<ProjectFiles project={lab} />);

    await user.click(await screen.findByRole('button', { name: 'Commands' }));

    const names = within(screen.getByRole('dialog', { name: 'Commands' })).getAllByRole('option').map(option => option.textContent);

    expect(names).toContain('Open a file by nameCtrl+P');
    expect(names.some(name => name?.startsWith('Save ') && name.includes('Ctrl+S'))).toBe(false);
    expect(names).not.toContain('Find in this fileCtrl+F');
  });

  it('opens with the saved settings, and changes one at once and for keeps', async () => {
    vi.mocked(api.getCodeSettings).mockResolvedValue({ ...api.CODE_DEFAULTS, font_size: 16 });
    const user = userEvent.setup();
    render(<ProjectFiles project={lab} />);

    await openFromTree(user, 'README.md');
    await vi.waitFor(() => expect(screen.getByLabelText('Editor text')).toHaveAttribute('data-size', '16'));
    await user.click(screen.getByRole('button', { name: 'Editor settings' }));

    const form = within(screen.getByRole('dialog', { name: 'Editor settings' }));

    await user.selectOptions(form.getByLabelText('Theme'), 'High contrast light');
    await user.click(form.getByLabelText('Wrap long lines'));

    expect(api.saveCodeSettings).toHaveBeenLastCalledWith({ ...api.CODE_DEFAULTS, font_size: 16, theme: 'hc-light', word_wrap: true });
    expect(screen.getByLabelText('Editor text')).toHaveAttribute('data-theme', 'hc-light');

    await user.click(form.getByRole('button', { name: 'Done' }));

    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('saves by itself a moment after typing stops, when that is switched on', async () => {
    vi.mocked(api.getCodeSettings).mockResolvedValue({ ...api.CODE_DEFAULTS, autosave: true });
    const user = userEvent.setup();
    render(<ProjectFiles project={lab} />);

    await openFromTree(user, 'README.md');
    await user.type(await screen.findByLabelText('Editor text'), 'ab');

    expect(api.saveProjectFile).not.toHaveBeenCalled();  // not while typing

    await vi.waitFor(() => expect(api.saveProjectFile).toHaveBeenCalledWith('p-1', { path: 'README.md', content: '# Lab\nab', version: 'v1', bom: false }), { timeout: 3000 });
    expect(await screen.findByText('Saved')).toBeInTheDocument();
    expect(api.saveProjectFile).toHaveBeenCalledTimes(1);
  });
});
