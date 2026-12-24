import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import ServerControl from './ServerControl';
import ServersView from './ServersView';
import { useServers } from '../servers';
import * as api from '../api';
import type { ProjectServer, TerminalInfo } from '../api';

vi.mock('../api', async importOriginal => ({
  ...(await importOriginal<typeof import('../api')>()),
  getServers: vi.fn(),
  startServer: vi.fn(),
  stopServer: vi.fn(),
  fixServer: vi.fn(),
  proveServers: vi.fn(),
  setOwnServers: vi.fn(),
}));

function server(name: string, folder: string, change: Partial<ProjectServer> = {}): ProjectServer {
  return {
    key: `${name}:${folder}`, name, folder, command: 'npm run dev', own: false, ready: true, light: 'green', state: 'stopped', code: null, terminal: null, address: null, answers: null, proof: null,
    needs: [{ name: 'npm is installed', met: true, fix: null }, { name: 'Its packages are installed', met: true, fix: null }],
    ...change,
  };
}

const react = server('React', 'frontend');
const fastapi = server('FastAPI', 'backend', {
  command: 'python -m uvicorn main:app --reload --port {port}', ready: false, light: 'amber',
  needs: [{ name: 'Python is installed', met: true, fix: null }, { name: 'Its packages are installed', met: false, fix: 'python -m pip install -r requirements.txt' }],
});
const ran: TerminalInfo = { id: 't-9', name: 'React (frontend)', number: 1, kept: true, ended: false };
const shownTerminal = vi.fn();
const details = vi.fn();
const live = vi.fn();

// The bar's control and the panel's list, fed by the same servers the way the window feeds them
function Both() {
  const run = useServers('p-1', terminal => terminal && shownTerminal(terminal.id));

  return (
    <>
      <ServerControl run={run} onDetails={details} onLive={live} />
      <ServersView run={run} onTerminal={shownTerminal} />
    </>
  );
}

beforeEach(() => {
  [shownTerminal, details, live].forEach(spy => spy.mockReset());
  vi.mocked(api.getServers).mockReset().mockResolvedValue([react, fastapi]);
  vi.mocked(api.startServer).mockReset().mockResolvedValue(ran);
  vi.mocked(api.stopServer).mockReset().mockResolvedValue(undefined);
  vi.mocked(api.fixServer).mockReset().mockResolvedValue({ ...ran, id: 't-10', name: 'Setting up FastAPI (backend)' });
  vi.mocked(api.setOwnServers).mockReset();
});

describe('a project\'s servers', () => {
  it('shows a light for each, and says what each needs and whether it has it', async () => {
    render(<Both />);

    expect(await screen.findByRole('img', { name: 'React (frontend): Ready to start' })).toHaveClass('light', 'green');
    expect(screen.getByRole('img', { name: 'FastAPI (backend): Not ready' })).toHaveClass('light', 'amber');

    const backend = within(screen.getByRole('group', { name: 'FastAPI' }));

    expect(backend.getByText('Its packages are installed').closest('li')).not.toHaveClass('met');
    expect(backend.getByText('Python is installed').closest('li')).toHaveClass('met');
    expect(backend.getByRole('button', { name: 'Start FastAPI' })).toBeDisabled();
    expect(backend.getByText('python -m uvicorn main:app --reload')).toBeInTheDocument();  // the port is picked when it starts
  });

  it('starts every server that is ready with one press, and shows the terminal it runs in', async () => {
    const user = userEvent.setup();
    render(<Both />);

    await user.click(await screen.findByRole('button', { name: 'Start servers' }));

    expect(api.startServer).toHaveBeenCalledTimes(1);
    expect(api.startServer).toHaveBeenCalledWith('p-1', 'React:frontend');  // the one that is not ready is left alone
    expect(shownTerminal).toHaveBeenCalledWith('t-9');
  });

  it('offers to start them again, stop them and look at the page once one is running', async () => {
    vi.mocked(api.getServers).mockResolvedValue([{ ...react, state: 'running', terminal: 't-9', address: 'http://localhost:5174/' }, fastapi]);
    const user = userEvent.setup();
    render(<Both />);

    const control = within(await screen.findByRole('group', { name: 'Servers' }));

    expect(screen.getByRole('button', { name: 'Running at http://localhost:5174/' })).toBeInTheDocument();

    await user.click(control.getByRole('button', { name: 'Live view' }));
    expect(live).toHaveBeenCalledTimes(1);

    await user.click(control.getByRole('button', { name: 'Stop servers' }));
    expect(api.stopServer).toHaveBeenCalledWith('p-1', 'React:frontend');

    await user.click(control.getByRole('button', { name: /Restart/ }));
    expect(api.startServer).toHaveBeenCalledWith('p-1', 'React:frontend');
  });

  it('puts right what a server needs with one press, and shows that running', async () => {
    const user = userEvent.setup();
    render(<Both />);

    const fix = await within(await screen.findByRole('group', { name: 'FastAPI' })).findByRole('button', { name: 'Fix' });

    expect(fix).toHaveAttribute('title', 'Runs: python -m pip install -r requirements.txt');

    await user.click(fix);

    expect(api.fixServer).toHaveBeenCalledWith('p-1', 'FastAPI:backend', 'Its packages are installed');
    expect(shownTerminal).toHaveBeenCalledWith('t-10');
  });

  it('says a server stopped with an error, in red, and why it could not be started', async () => {
    vi.mocked(api.getServers).mockResolvedValue([{ ...react, state: 'ended', code: 1, light: 'red', terminal: 't-9' }]);
    vi.mocked(api.startServer).mockRejectedValue(new Error('8 terminals are open in this project already. Close one first.'));
    const user = userEvent.setup();
    render(<Both />);

    expect(await screen.findByRole('img', { name: 'React (frontend): Stopped with an error (code 1)' })).toHaveClass('red');

    await user.click(screen.getByRole('button', { name: 'Stopped with an error (code 1)' }));
    expect(shownTerminal).toHaveBeenCalledWith('t-9');  // what it printed is one press away

    await user.click(screen.getByRole('button', { name: 'Start server' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('8 terminals are open in this project already. Close one first.');
  });

  it('adds a server of the owner\'s own, and takes one away, keeping the others', async () => {
    const mine = server('Docs', 'docs', { key: 'own:0', own: true, command: 'mkdocs serve', needs: [] });
    vi.mocked(api.getServers).mockResolvedValue([react, mine]);
    vi.mocked(api.setOwnServers).mockResolvedValue([react, mine]);
    const user = userEvent.setup();
    render(<Both />);

    await user.click(await screen.findByRole('button', { name: 'Add a server of your own' }));
    await user.type(screen.getByLabelText('Name'), 'Worker');
    await user.type(screen.getByLabelText('Command'), 'python worker.py');
    await user.click(screen.getByRole('button', { name: 'Add' }));

    expect(api.setOwnServers).toHaveBeenCalledWith('p-1', [{ name: 'Docs', folder: 'docs', command: 'mkdocs serve' }, { name: 'Worker', folder: '', command: 'python worker.py' }]);

    await user.click(screen.getByRole('button', { name: 'Remove Docs' }));

    expect(api.setOwnServers).toHaveBeenLastCalledWith('p-1', []);
  });

  it('offers to add one when nothing was recognised', async () => {
    vi.mocked(api.getServers).mockResolvedValue([]);
    const user = userEvent.setup();
    render(<Both />);

    await user.click(await screen.findByRole('button', { name: 'Add a server' }));

    expect(details).toHaveBeenCalledTimes(1);
    expect(screen.getByText('Nothing here was recognised as a server. Add the command that starts yours.')).toBeInTheDocument();
  });

  it('says a server is started but not answering, and shows what the last check found', async () => {
    vi.mocked(api.getServers).mockResolvedValue([
      { ...react, state: 'running', light: 'amber', terminal: 't-9', address: 'http://127.0.0.1:49545', answers: false, proof: { answered: false, address: null, why: "ModuleNotFoundError: No module named 'backend'" } },
      { ...fastapi, proof: { answered: true, address: 'http://127.0.0.1:8000', why: null } },
    ]);
    render(<Both />);

    expect(await screen.findByRole('button', { name: 'Started, but nothing is answering at http://127.0.0.1:49545' })).toBeInTheDocument();
    expect(screen.getByRole('note', { name: 'Last check of React' })).toHaveTextContent("Did not start when checkedModuleNotFoundError: No module named 'backend'");
    expect(screen.getByRole('note', { name: 'Last check of FastAPI' })).toHaveTextContent('Started and answered when checked');
  });

  it('checks that every server starts with one press', async () => {
    vi.mocked(api.proveServers).mockReset().mockResolvedValue([]);
    const user = userEvent.setup();
    render(<Both />);

    await user.click(await screen.findByRole('button', { name: 'Check that they start' }));

    expect(api.proveServers).toHaveBeenCalledWith('p-1');
  });
});
