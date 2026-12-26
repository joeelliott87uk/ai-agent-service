import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import NewProjectModal from './NewProjectModal';
import StacksModal from './StacksModal';
import * as api from '../api';
import type { Project, Stack } from '../api';

vi.mock('../api', async importOriginal => ({
  ...(await importOriginal<typeof import('../api')>()),
  getStacks: vi.fn(),
  getGitHub: vi.fn(),
  publishProject: vi.fn(),
  setOwnStacks: vi.fn(),
  setStackPackages: vi.fn(),
  sharePackages: vi.fn(),
  newProject: vi.fn(),
  browseFolders: vi.fn(),
}));

function stack(name: string, change: Partial<Stack> = {}): Stack {
  return { name, about: `About ${name}.`, own: false, steps: [], missing: [], packages: null, listed: [], extra: [], parts: [], ...change };
}

const stacks = [stack('React'), stack('FastAPI', { missing: ['python'] }), stack('Empty')];
const made: Project = { id: 'p-9', name: 'shop', path: 'C:\\Programming\\shop', missing: false, opened_at: '2026-12-23T19:00:00+00:00', locked: [], agents: [] };
const onMade = vi.fn();
const store = [{ kind: 'python', title: 'Python', installer: 'uv', plain: 'pip', shared: true }, { kind: 'node', title: 'Node', installer: 'pnpm', plain: 'npm', shared: false }];

beforeEach(() => {
  onMade.mockReset();
  vi.mocked(api.getStacks).mockReset().mockResolvedValue({ home: 'C:\\Programming', store, stacks });
  vi.mocked(api.setOwnStacks).mockReset();
  vi.mocked(api.newProject).mockReset().mockResolvedValue({ project: made, terminal: null });
  vi.mocked(api.getGitHub).mockReset().mockResolvedValue({ host: 'github', title: 'GitHub', installed: true, signed_in: false, login: '', install: '' });
  vi.mocked(api.publishProject).mockReset().mockResolvedValue({ is_repository: true, remote: 'x', name: 'joe/shop' });
  vi.mocked(api.browseFolders).mockReset().mockResolvedValue({ path: 'D:\\Work', name: 'Work', parent: 'D:\\', folders: [], roots: [] });
});

describe('NewProjectModal', () => {
  it('makes a project of the chosen stack in the folder projects go in, and opens it', async () => {
    const user = userEvent.setup();
    render(<NewProjectModal onMade={onMade} onClose={() => {}} />);

    expect(await screen.findByRole('radio', { name: /React/ })).toBeChecked();  // the first one this computer can make
    expect(screen.getByRole('button', { name: 'Make the project' })).toBeDisabled();

    await user.type(screen.getByLabelText('Name'), 'shop');

    expect(screen.getByTitle('C:\\Programming')).toHaveTextContent('C:\\Programming\\shop');  // where it will be, before it is made

    await user.click(screen.getByRole('radio', { name: /Empty/ }));
    await user.click(screen.getByRole('button', { name: 'Make shop' }));

    expect(api.newProject).toHaveBeenCalledWith('shop', 'Empty', 'C:\\Programming', true);
    expect(onMade).toHaveBeenCalledWith(made, undefined);
  });

  it('will not offer a stack this computer lacks something for, and says what', async () => {
    render(<NewProjectModal onMade={onMade} onClose={() => {}} />);

    expect(await screen.findByRole('radio', { name: /FastAPI/ })).toBeDisabled();
    expect(screen.getByText('Needs python, which is not on this computer.')).toBeInTheDocument();
  });

  it('asks where projects go when that is not known yet, and uses the folder that is picked', async () => {
    vi.mocked(api.getStacks).mockResolvedValue({ home: null, store, stacks });
    const user = userEvent.setup();
    render(<NewProjectModal onMade={onMade} onClose={() => {}} />);

    await user.type(await screen.findByLabelText('Name'), 'shop');

    expect(screen.getByRole('button', { name: 'Make shop' })).toBeDisabled();

    await user.click(await screen.findByRole('button', { name: 'Put new projects in Work' }));
    await user.click(screen.getByRole('button', { name: 'Make shop' }));

    expect(api.newProject).toHaveBeenCalledWith('shop', 'React', 'D:\\Work', true);
  });

  it('says why the project could not be made, and stays open', async () => {
    vi.mocked(api.newProject).mockRejectedValue(new Error('There is already a shop in C:\\Programming.'));
    const user = userEvent.setup();
    render(<NewProjectModal onMade={onMade} onClose={() => {}} />);

    await user.type(await screen.findByLabelText('Name'), 'shop');
    await user.click(screen.getByRole('button', { name: 'Make shop' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('There is already a shop in C:\\Programming.');
    expect(onMade).not.toHaveBeenCalled();
  });

  it('saves a stack of the owner\'s own, chooses it, and takes one away', async () => {
    const mine = stack('Trainer', { own: true, steps: ['python -m venv .venv', 'pip install torch'] });
    vi.mocked(api.setOwnStacks).mockResolvedValueOnce({ home: 'C:\\Programming', store, stacks: [mine, ...stacks] }).mockResolvedValueOnce({ home: 'C:\\Programming', store, stacks });
    const user = userEvent.setup();
    render(<NewProjectModal onMade={onMade} onClose={() => {}} />);

    await user.click(await screen.findByRole('button', { name: 'Add a stack of your own' }));
    await user.type(screen.getByLabelText('Name of your stack'), 'Trainer');
    await user.type(screen.getByLabelText('Its commands, one on each line'), 'python -m venv .venv{Enter}pip install torch');
    await user.click(screen.getByRole('button', { name: 'Save this stack' }));

    expect(api.setOwnStacks).toHaveBeenCalledWith([{ name: 'Trainer', steps: ['python -m venv .venv', 'pip install torch'] }]);
    expect(await screen.findByRole('radio', { name: /Trainer/ })).toBeChecked();
    expect(screen.getByText('python -m venv .venv, then pip install torch')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Remove Trainer' }));

    expect(api.setOwnStacks).toHaveBeenLastCalledWith([]);
    expect(await screen.findByRole('radio', { name: /React/ })).toBeChecked();
  });

  it('offers a GitHub repository only when signed in, and makes a private one named after the project', async () => {
    const user = userEvent.setup();
    const { unmount } = render(<NewProjectModal onMade={onMade} onClose={vi.fn()} />);

    expect(await screen.findByRole('checkbox', { name: /Make a private repository on GitHub for it too \(sign in to GitHub first/ })).toBeDisabled();

    unmount();
    vi.mocked(api.getGitHub).mockResolvedValue({ host: 'github', title: 'GitHub', installed: true, signed_in: true, login: 'joe', install: '' });
    render(<NewProjectModal onMade={onMade} onClose={vi.fn()} />);

    await user.type(await screen.findByLabelText('Name'), 'my shop');
    await vi.waitFor(() => expect(screen.getByRole('checkbox', { name: 'Make a private repository on GitHub for it too' })).toBeEnabled());
    await user.click(screen.getByRole('checkbox', { name: 'Make a private repository on GitHub for it too' }));
    await user.click(screen.getByRole('button', { name: 'Make my shop' }));

    await vi.waitFor(() => expect(api.publishProject).toHaveBeenCalledWith('p-9', 'my-shop', true));
    expect(onMade).toHaveBeenCalledWith(made, undefined);
  });

  it('still makes the project when GitHub says no, and passes on why', async () => {
    const user = userEvent.setup();
    vi.mocked(api.getGitHub).mockResolvedValue({ host: 'github', title: 'GitHub', installed: true, signed_in: true, login: 'joe', install: '' });
    vi.mocked(api.publishProject).mockRejectedValue(new Error('GitHub would not make the repository: Name already exists on this account.'));
    render(<NewProjectModal onMade={onMade} onClose={vi.fn()} />);

    await user.type(await screen.findByLabelText('Name'), 'shop');
    await vi.waitFor(() => expect(screen.getByRole('checkbox', { name: 'Make a private repository on GitHub for it too' })).toBeEnabled());
    await user.click(screen.getByRole('checkbox', { name: 'Make a private repository on GitHub for it too' }));
    await user.click(screen.getByRole('button', { name: 'Make shop' }));

    await vi.waitFor(() => expect(onMade).toHaveBeenCalledWith(made, 'The project was made, but it is not on GitHub yet: GitHub would not make the repository: Name already exists on this account. You can publish it from its Git panel.'));
  });

  it('shows what a stack comes with, and saves the packages that go into every new project of it', async () => {
    const full = [stack('React', { packages: 'node' }), stack('FastAPI', { packages: 'python', listed: ['fastapi', 'uvicorn[standard]'], extra: ['sqlalchemy'] }), stack('React and FastAPI', { parts: ['React', 'FastAPI'] }), stack('Empty')];
    vi.mocked(api.getStacks).mockResolvedValue({ home: 'C:\\Programming', store, stacks: full });
    vi.mocked(api.setStackPackages).mockResolvedValue({ home: 'C:\\Programming', store, stacks: full.map(one => (one.name === 'FastAPI' ? { ...one, extra: ['sqlalchemy', 'pydantic-settings'] } : one)) });
    const user = userEvent.setup();
    render(<NewProjectModal onMade={onMade} onClose={vi.fn()} />);

    await user.click(await screen.findByRole('radio', { name: /^FastAPI/ }));

    const packages = within(screen.getByRole('group', { name: 'Packages' }));
    const box = packages.getByLabelText(/Comes with fastapi, uvicorn\[standard\]\. Add to every new FastAPI project/);

    expect(box).toHaveValue('sqlalchemy');
    expect(packages.getByRole('button', { name: 'Save' })).toBeDisabled();  // nothing has changed yet
    expect(packages.getByText(/Python packages are kept once on this computer \(uv\)/)).toBeInTheDocument();
    expect(packages.queryByText(/Node packages/)).not.toBeInTheDocument();  // this stack has none

    await user.type(box, ', pydantic-settings');
    await user.click(packages.getByRole('button', { name: 'Save' }));

    expect(api.setStackPackages).toHaveBeenCalledWith('FastAPI', ['sqlalchemy', 'pydantic-settings']);
    await vi.waitFor(() => expect(box).toHaveValue('sqlalchemy pydantic-settings'));

    await user.click(screen.getByRole('radio', { name: /^Empty/ }));
    expect(screen.queryByRole('group', { name: 'Packages' })).not.toBeInTheDocument();

    await user.click(screen.getByRole('radio', { name: /^React and FastAPI/ }));
    expect(within(screen.getByRole('group', { name: 'Packages' })).getAllByRole('textbox')).toHaveLength(2);  // one for each stack it is made of
  });

  it('offers to keep a kind of package once for the whole computer, and says why when that fails', async () => {
    const full = [stack('React', { packages: 'node' })];
    vi.mocked(api.getStacks).mockResolvedValue({ home: 'C:\\Programming', store, stacks: full });
    vi.mocked(api.sharePackages).mockRejectedValueOnce(new Error('pnpm could not be installed: no connection')).mockResolvedValue({ home: 'C:\\Programming', store: store.map(kind => ({ ...kind, shared: true })), stacks: full });
    const user = userEvent.setup();
    render(<NewProjectModal onMade={onMade} onClose={vi.fn()} />);

    expect(await screen.findByText('Node packages are downloaded again for every project (npm).')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Keep them once instead' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('pnpm could not be installed: no connection');

    await user.click(screen.getByRole('button', { name: 'Keep them once instead' }));

    expect(api.sharePackages).toHaveBeenLastCalledWith('node');
    expect(await screen.findByText(/Node packages are kept once on this computer \(pnpm\)/)).toBeInTheDocument();
  });

  it('has a Stacks page that sets every stack up in one place', async () => {
    const full = [stack('React', { packages: 'node' }), stack('FastAPI', { packages: 'python', listed: ['fastapi'], extra: ['sqlalchemy'] }), stack('Empty')];
    vi.mocked(api.getStacks).mockResolvedValue({ home: null, store, stacks: full });
    vi.mocked(api.setStackPackages).mockResolvedValue({ home: null, store, stacks: full.map(one => (one.name === 'React' ? { ...one, extra: ['zustand'] } : one)) });
    vi.mocked(api.sharePackages).mockResolvedValue({ home: null, store: store.map(kind => ({ ...kind, shared: true })), stacks: full });
    const user = userEvent.setup();
    render(<StacksModal onClose={vi.fn()} />);

    expect(await screen.findByText(/Python packages: yes \(uv\)/)).toBeInTheDocument();
    expect(screen.queryByRole('group', { name: 'Empty' })).not.toBeInTheDocument();  // it takes no packages
    expect(within(screen.getByRole('group', { name: 'FastAPI' })).getByRole('textbox')).toHaveValue('sqlalchemy');

    const react = within(screen.getByRole('group', { name: 'React' }));

    await user.type(react.getByRole('textbox'), 'zustand');
    await user.click(react.getByRole('button', { name: 'Save' }));

    expect(api.setStackPackages).toHaveBeenCalledWith('React', ['zustand']);
    expect(await screen.findByText('Saved for React.')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Keep them once instead' }));

    expect(api.sharePackages).toHaveBeenCalledWith('node');
    expect(await screen.findByText(/Node packages: yes \(pnpm\)/)).toBeInTheDocument();
  });
});
