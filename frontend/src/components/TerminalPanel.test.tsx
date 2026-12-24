import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import TerminalPanel from './TerminalPanel';
import * as api from '../api';
import { remember } from '../history';

vi.mock('../api', async importOriginal => ({
  ...(await importOriginal<typeof import('../api')>()),
  getTerminals: vi.fn(),
  startTerminal: vi.fn(),
  closeTerminal: vi.fn(),
  getOutside: vi.fn(),
  getToolChoices: vi.fn(),
  installOutside: vi.fn(),
  startOutside: vi.fn(),
  decideApproval: vi.fn(),
}));

// What draws a terminal needs a real browser. This stands in for it, with a button that says its shell ended
vi.mock('./TerminalView', () => ({
  default: ({ id, dark, fontSize, put, onEnded }: { id: string; dark: boolean; fontSize: number; put?: { text: string } | null; onEnded: (gone: boolean) => void }) => (
    <div data-testid="terminal" data-id={id} data-dark={dark} data-size={fontSize} data-put={put?.text ?? ''}><button type="button" onClick={() => onEnded(false)}>shell ends</button><button type="button" onClick={() => onEnded(true)}>closed elsewhere</button></div>
  ),
}));

const first = { id: 't-1', name: 'PowerShell', number: 1, kept: false, ended: false };
const second = { id: 't-2', name: 'PowerShell', number: 2, kept: false, ended: false };
const shells = ['PowerShell', 'Command Prompt', 'Git Bash'];

function renderPanel() {
  render(<TerminalPanel projectId="p-1" dark={false} fontSize={14} />);
}

beforeEach(() => {
  window.localStorage.clear();
  vi.mocked(api.getTerminals).mockReset().mockResolvedValue({ terminals: [first, second], shells });
  vi.mocked(api.startTerminal).mockReset().mockResolvedValue({ id: 't-3', name: 'PowerShell', number: 3, kept: false, ended: false });
  vi.mocked(api.closeTerminal).mockReset().mockResolvedValue(undefined);
  vi.mocked(api.getOutside).mockReset().mockResolvedValue({ tools: [], sittings: [] });
  vi.mocked(api.startOutside).mockReset();
  vi.mocked(api.decideApproval).mockReset().mockResolvedValue(undefined);
});

const claude = { id: 'claude', title: 'Claude Code', installed: true, asks_first: true };
const codex = { id: 'codex', title: 'Codex', installed: false, asks_first: false };
const tab = { id: 't-9', name: 'Claude Code', number: 3, kept: true, ended: false };
const sitting = { id: 's-1', tool: 'claude', title: 'Claude Code', terminal: 't-9', asks_first: true, approvals: [], flags: [], plan: null };

describe('outside coding tools in the terminal panel', () => {
  it('runs a tool you have in a terminal of its own, and opens set up for one that was not found', async () => {
    const user = userEvent.setup();
    vi.mocked(api.getOutside).mockResolvedValue({ tools: [claude, codex], sittings: [] });
    vi.mocked(api.startOutside).mockResolvedValue({ id: 's-1', terminal: tab });
    vi.mocked(api.getToolChoices).mockResolvedValue({ tools: [claude, { ...codex, install: 'npm install -g @openai/codex' }], paths: {}, added: [] });
    vi.mocked(api.installOutside).mockResolvedValue({ terminal: { id: 't-8', name: 'Install Codex', number: 4, kept: true, ended: false } });
    renderPanel();

    const pick = await screen.findByRole('combobox', { name: 'Run a coding tool' });

    expect(within(pick).getByRole('option', { name: 'Codex (set up…)' })).toBeEnabled();
    expect(within(pick).getByRole('option', { name: 'Set up tools…' })).toBeInTheDocument();

    await user.selectOptions(pick, 'Claude Code');

    expect(api.startOutside).toHaveBeenCalledWith('p-1', 'claude');
    expect(await screen.findByRole('tab', { name: 'Claude Code' })).toHaveAttribute('aria-selected', 'true');
    expect(pick).toHaveValue('');  // ready to run another

    await user.selectOptions(pick, 'Codex (set up…)');

    expect(api.startOutside).toHaveBeenCalledTimes(1);  // not run: it is not there to run
    expect(await screen.findByRole('dialog', { name: 'Set up coding tools' })).toBeInTheDocument();

    await user.click(await screen.findByRole('button', { name: 'Install' }));

    expect(api.installOutside).toHaveBeenCalledWith('p-1', 'codex');
    expect(await screen.findByRole('tab', { name: 'Install Codex' })).toHaveAttribute('aria-selected', 'true');
    expect(screen.queryByRole('dialog', { name: 'Set up coding tools' })).not.toBeInTheDocument();
  });

  it('says why a tool could not be started', async () => {
    const user = userEvent.setup();
    vi.mocked(api.getOutside).mockResolvedValue({ tools: [claude], sittings: [] });
    vi.mocked(api.startOutside).mockRejectedValue(new Error('Claude Code is not on this computer. Install it and sign in to it once in a terminal, then start it here.'));
    renderPanel();

    await user.selectOptions(await screen.findByRole('combobox', { name: 'Run a coding tool' }), 'Claude Code');

    expect(await screen.findByRole('alert')).toHaveTextContent('Install it and sign in to it once');
  });

  it('puts a tool\'s question to you above the terminal, and sends your answer and your reason', async () => {
    const user = userEvent.setup();
    const question = { id: 'a-1', tool: 'ask_owner', can_remember: false, worker: 'Claude Code', arguments: { what: 'Delete the old migrations', why: 'They are unused' } };
    vi.mocked(api.getOutside).mockResolvedValue({ tools: [claude], sittings: [{ ...sitting, approvals: [question] }] });
    renderPanel();

    expect(await screen.findByText('Delete the old migrations')).toBeInTheDocument();
    expect(screen.getByText(/Claude Code wants to go ahead with this/)).toBeInTheDocument();

    vi.mocked(api.getOutside).mockResolvedValue({ tools: [claude], sittings: [sitting] });
    await user.click(screen.getByRole('button', { name: 'Approve' }));

    expect(api.decideApproval).toHaveBeenCalledWith('a-1', true, undefined, undefined);
    expect(screen.queryByText('Delete the old migrations')).not.toBeInTheDocument();
  });

  it('tells you when a tool ran into one of your locks, until you have read it', async () => {
    const user = userEvent.setup();
    const flags = [{ path: 'README.md', what: 'put back' as const, at: '2026-12-24T10:00:00' }, { path: 'src/app.py', what: 'refused' as const, at: '2026-12-24T10:01:00' }];
    vi.mocked(api.getOutside).mockResolvedValue({ tools: [claude], sittings: [{ ...sitting, flags }] });
    renderPanel();

    expect(await screen.findByText(/Claude Code changed README.md, which you have locked. It was put back./)).toBeInTheDocument();
    expect(screen.getByText(/Claude Code was refused a change to src\/app.py, which you have locked./)).toBeInTheDocument();

    await user.click(screen.getAllByRole('button', { name: 'OK' })[0]);

    expect(screen.queryByText(/It was put back/)).not.toBeInTheDocument();
  });
});

describe('TerminalPanel', () => {
  it('shows the terminals that are already running, with the newest one chosen, and starts no other', async () => {
    renderPanel();

    expect(await screen.findByRole('tab', { name: 'PowerShell 2' })).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByRole('tab', { name: 'PowerShell' })).toHaveAttribute('aria-selected', 'false');
    expect(await screen.findByTestId('terminal')).toHaveAttribute('data-id', 't-2');
    expect(api.startTerminal).not.toHaveBeenCalled();
  });

  it('starts one by itself when none is running', async () => {
    vi.mocked(api.getTerminals).mockResolvedValue({ terminals: [], shells });
    vi.mocked(api.startTerminal).mockResolvedValue(first);
    renderPanel();

    expect(await screen.findByRole('tab', { name: 'PowerShell' })).toBeInTheDocument();
    expect(api.startTerminal).toHaveBeenCalledWith('p-1', null);
    expect(api.startTerminal).toHaveBeenCalledTimes(1);
  });

  it('shows the one whose tab is pressed', async () => {
    const user = userEvent.setup();
    renderPanel();

    await user.click(await screen.findByRole('tab', { name: 'PowerShell' }));

    expect(await screen.findByTestId('terminal')).toHaveAttribute('data-id', 't-1');
  });

  it('starts another with the shell that was picked, and remembers the pick', async () => {
    vi.mocked(api.startTerminal).mockResolvedValue({ id: 't-3', name: 'Git Bash', number: 3, kept: false, ended: false });
    const user = userEvent.setup();
    renderPanel();

    await user.selectOptions(await screen.findByRole('combobox', { name: 'Shell for new terminals' }), 'Git Bash');
    await user.click(screen.getByRole('button', { name: 'New terminal' }));

    expect(api.startTerminal).toHaveBeenCalledWith('p-1', 'Git Bash');
    expect(await screen.findByRole('tab', { name: 'Git Bash 3' })).toHaveAttribute('aria-selected', 'true');
    expect(window.localStorage.getItem('code-terminal-shell')).toBe('Git Bash');
  });

  it('offers no choice of shell when there is only one', async () => {
    vi.mocked(api.getTerminals).mockResolvedValue({ terminals: [first], shells: ['sh'] });
    renderPanel();

    await screen.findByRole('tab', { name: 'PowerShell' });

    expect(screen.queryByRole('combobox')).not.toBeInTheDocument();
  });

  it('closes a terminal on the server and shows the one beside it', async () => {
    const user = userEvent.setup();
    renderPanel();

    await user.click(await screen.findByRole('button', { name: 'Close PowerShell 2' }));

    expect(api.closeTerminal).toHaveBeenCalledWith('p-1', 't-2');
    expect(screen.queryByRole('tab', { name: 'PowerShell 2' })).not.toBeInTheDocument();
    expect(await screen.findByTestId('terminal')).toHaveAttribute('data-id', 't-1');
  });

  it('takes the tab away when the shell ends by itself, and does not start another', async () => {
    vi.mocked(api.getTerminals).mockResolvedValue({ terminals: [first], shells });
    const user = userEvent.setup();
    renderPanel();

    await user.click(await screen.findByRole('button', { name: 'shell ends' }));

    expect(screen.queryByRole('tab')).not.toBeInTheDocument();
    expect(screen.getByText('No terminal is open. Press + to start one.')).toBeInTheDocument();
    expect(api.startTerminal).not.toHaveBeenCalled();
    expect(api.closeTerminal).not.toHaveBeenCalled();
  });

  it('says why a terminal could not be started', async () => {
    vi.mocked(api.startTerminal).mockRejectedValue(new Error('8 terminals are open in this project already. Close one first.'));
    const user = userEvent.setup();
    renderPanel();

    await user.click(await screen.findByRole('button', { name: 'New terminal' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('8 terminals are open in this project already. Close one first.');
    expect(screen.getByRole('tab', { name: 'PowerShell 2' })).toBeInTheDocument();
  });

  it('keeps the tab of a server that stopped, so what it printed can be read, and drops it once it is closed elsewhere', async () => {
    vi.mocked(api.getTerminals).mockResolvedValue({ terminals: [{ id: 't-5', name: 'React (frontend)', number: 4, kept: true, ended: false }], shells });
    const user = userEvent.setup();
    renderPanel();

    await user.click(await screen.findByRole('button', { name: 'shell ends' }));

    expect(screen.getByRole('tab', { name: 'React (frontend)' })).toBeInTheDocument();  // known by the server's name, with no number

    await user.click(screen.getByRole('button', { name: 'closed elsewhere' }));

    expect(screen.queryByRole('tab')).not.toBeInTheDocument();
  });

  it('shows a terminal that was started somewhere else on the page', async () => {
    const shown = render(<TerminalPanel projectId="p-1" dark={false} fontSize={14} />);

    await screen.findByRole('tab', { name: 'PowerShell 2' });
    vi.mocked(api.getTerminals).mockResolvedValue({ terminals: [first, second, { id: 't-5', name: 'React (frontend)', number: 3, kept: true, ended: false }], shells });
    shown.rerender(<TerminalPanel projectId="p-1" dark={false} fontSize={14} show={{ id: 't-5' }} />);

    expect(await screen.findByRole('tab', { name: 'React (frontend)' })).toHaveAttribute('aria-selected', 'true');
  });

  it('shows every terminal at once, side by side, when asked, and remembers that', async () => {
    const user = userEvent.setup();
    const shown = render(<TerminalPanel projectId="p-1" dark={false} fontSize={14} />);

    await user.click(await screen.findByRole('button', { name: 'Side by side' }));

    expect((await screen.findAllByTestId('terminal')).map(terminal => terminal.getAttribute('data-id'))).toEqual(['t-1', 't-2']);
    expect(screen.getByRole('group', { name: 'PowerShell 2' })).toHaveClass('active');

    shown.unmount();
    renderPanel();

    expect(await screen.findAllByTestId('terminal')).toHaveLength(2);

    await user.click(screen.getByRole('button', { name: 'Side by side' }));

    expect(screen.getAllByTestId('terminal')).toHaveLength(1);
  });

  it('does not offer side by side with only one terminal', async () => {
    vi.mocked(api.getTerminals).mockResolvedValue({ terminals: [first], shells });
    renderPanel();

    await screen.findByRole('tab', { name: 'PowerShell' });

    expect(screen.queryByRole('button', { name: 'Side by side' })).not.toBeInTheDocument();
  });

  it('finds a command that was run before and puts it at the prompt of the terminal being shown', async () => {
    remember('p-1', { command: 'npm install', code: 0 });
    remember('p-1', { command: 'pytest -q', code: 1 });
    const user = userEvent.setup();
    renderPanel();

    await user.click(await screen.findByRole('button', { name: 'Commands run before' }));

    const options = within(screen.getByRole('dialog', { name: 'Commands run before' })).getAllByRole('option');

    expect(options.map(option => option.textContent)).toEqual(['pytest -q', 'npm install']);  // newest first
    expect(screen.getByRole('img', { name: 'It failed, with code 1' })).toBeInTheDocument();

    await user.type(screen.getByLabelText('Find a command'), 'inst{Enter}');

    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(screen.getByTestId('terminal')).toHaveAttribute('data-put', 'npm install');
    expect(screen.getByTestId('terminal')).toHaveAttribute('data-id', 't-2');
  });

  it('has one more tab, read only, for what is not a terminal', async () => {
    const user = userEvent.setup();
    render(<TerminalPanel projectId="p-1" dark={false} fontSize={13} extra={{ name: 'Atlas (working)', body: <div>what Atlas runs</div> }} />);

    const tab = await screen.findByRole('tab', { name: 'Atlas (working)' });

    expect(screen.queryByText('what Atlas runs')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Close Atlas (working)' })).not.toBeInTheDocument();

    await user.click(tab);

    expect(screen.getByText('what Atlas runs')).toBeInTheDocument();
    expect(tab).toHaveAttribute('aria-selected', 'true');
  });
});
