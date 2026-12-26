import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import RunControl from './components/RunControl';
import * as api from './api';

vi.mock('./api', async importOriginal => ({
  ...(await importOriginal<typeof import('./api')>()),
  getRuns: vi.fn(), setOwnRuns: vi.fn(), startRun: vi.fn(), runFile: vi.fn(), getPackagePlaces: vi.fn(), changePackages: vi.fn(),
}));

const runs = { files: ['.py', '.js'], commands: [
  { key: 'main.py:', name: 'main.py', folder: '', command: 'python main.py', own: false },
  { key: 'dev:web', name: 'dev', folder: 'web', command: 'npm run dev', own: false },
  { key: 'own:0', name: 'Train', folder: '', command: 'python train.py --epochs 3', own: true },
] };
const terminal = { id: 't-1', name: 'Run', number: 1, kept: true, ended: false };
const onTerminal = vi.fn();
const onError = vi.fn();

beforeEach(() => {
  onTerminal.mockReset();
  onError.mockReset();
  vi.mocked(api.getRuns).mockReset().mockResolvedValue(runs);
  vi.mocked(api.setOwnRuns).mockReset().mockResolvedValue(runs);
  vi.mocked(api.startRun).mockReset().mockResolvedValue(terminal);
  vi.mocked(api.runFile).mockReset().mockResolvedValue(terminal);
});

describe('the Run control', () => {
  it('runs the file that is open when its kind can be run, and shows its terminal', async () => {
    const user = userEvent.setup();
    render(<RunControl projectId="p-1" file="tools/train.py" onTerminal={onTerminal} onError={onError} />);

    await user.click(await screen.findByRole('button', { name: 'Run train.py' }));

    expect(api.runFile).toHaveBeenCalledWith('p-1', 'tools/train.py');
    expect(onTerminal).toHaveBeenCalledWith('t-1');
  });

  it('does not offer to run a file there is no way to run, or no file at all', async () => {
    const shown = render(<RunControl projectId="p-1" file="notes.md" onTerminal={onTerminal} onError={onError} />);

    await vi.waitFor(() => expect(api.getRuns).toHaveBeenCalled());
    expect(screen.getByRole('button', { name: 'Run' })).toBeDisabled();

    shown.rerender(<RunControl projectId="p-1" file={null} onTerminal={onTerminal} onError={onError} />);
    expect(screen.getByRole('button', { name: 'Run' })).toHaveAttribute('title', 'Open a file to run it');
  });

  it('lists the commands of the project and runs one, and says why one could not run', async () => {
    const user = userEvent.setup();
    render(<RunControl projectId="p-1" file={null} onTerminal={onTerminal} onError={onError} />);

    await user.click(screen.getByRole('button', { name: 'Commands to run' }));

    const menu = within(await screen.findByRole('menu', { name: 'Commands to run' }));

    await user.click(await menu.findByRole('menuitem', { name: /dev/ }));
    expect(api.startRun).toHaveBeenCalledWith('p-1', 'dev:web');
    expect(onTerminal).toHaveBeenCalledWith('t-1');
    expect(screen.queryByRole('menu')).not.toBeInTheDocument();

    vi.mocked(api.startRun).mockRejectedValue(new Error('8 terminals are open in this project already.'));
    await user.click(screen.getByRole('button', { name: 'Commands to run' }));
    await user.click(await screen.findByRole('menuitem', { name: /main.py/ }));

    expect(onError).toHaveBeenCalledWith('8 terminals are open in this project already.');
  });

  it('keeps a command of the owner\'s own, and takes one away', async () => {
    const user = userEvent.setup();
    render(<RunControl projectId="p-1" file={null} onTerminal={onTerminal} onError={onError} />);

    await user.click(screen.getByRole('button', { name: 'Commands to run' }));
    await user.click(await screen.findByRole('menuitem', { name: 'Add a command of your own…' }));

    expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();

    await user.type(screen.getByRole('textbox', { name: 'Name' }), 'Eval');
    await user.type(screen.getByRole('textbox', { name: 'Command' }), 'python eval.py');
    await user.type(screen.getByRole('textbox', { name: 'Folder' }), 'lab');
    await user.click(screen.getByRole('button', { name: 'Save' }));

    expect(api.setOwnRuns).toHaveBeenCalledWith('p-1', [{ name: 'Train', folder: '', command: 'python train.py --epochs 3' }, { name: 'Eval', folder: 'lab', command: 'python eval.py' }]);

    await user.click(await screen.findByRole('button', { name: 'Remove Train' }));
    expect(api.setOwnRuns).toHaveBeenLastCalledWith('p-1', []);
  });

  it('adds packages to a folder of the project, or updates the ones it has, in a terminal', async () => {
    vi.mocked(api.getPackagePlaces).mockResolvedValue([{ folder: '', kind: 'python', title: 'Python', listed: ['fastapi'] }, { folder: 'web', kind: 'node', title: 'Node', listed: ['react', 'vite'] }]);
    vi.mocked(api.changePackages).mockResolvedValue(terminal);
    const user = userEvent.setup();
    render(<RunControl projectId="p-1" file={null} onTerminal={onTerminal} onError={onError} />);

    await user.click(screen.getByRole('button', { name: 'Commands to run' }));
    await user.click(await screen.findByRole('menuitem', { name: 'Packages…' }));
    await user.selectOptions(await screen.findByRole('combobox', { name: 'Where' }), 'Node in web (2 listed)');
    await user.type(screen.getByRole('textbox', { name: 'Packages to add' }), 'zustand, @tanstack/react-query');
    await user.click(screen.getByRole('button', { name: 'Add' }));

    expect(api.changePackages).toHaveBeenCalledWith('p-1', { folder: 'web', kind: 'node', title: 'Node', listed: ['react', 'vite'] }, ['zustand', '@tanstack/react-query']);
    expect(onTerminal).toHaveBeenCalledWith('t-1');

    await user.click(screen.getByRole('button', { name: 'Commands to run' }));
    await user.click(await screen.findByRole('menuitem', { name: 'Packages…' }));
    await user.click(await screen.findByRole('button', { name: 'Update all' }));

    expect(api.changePackages).toHaveBeenLastCalledWith('p-1', expect.objectContaining({ folder: '', kind: 'python' }), [], true);
  });
});
