import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import TerminalPanel from './TerminalPanel';
import * as api from '../api';

vi.mock('../api', async importOriginal => ({
  ...(await importOriginal<typeof import('../api')>()),
  getTerminals: vi.fn(),
  startTerminal: vi.fn(),
  closeTerminal: vi.fn(),
}));

// What draws a terminal needs a real browser. This stands in for it, with a button that says its shell ended
vi.mock('./TerminalView', () => ({
  default: ({ id, dark, fontSize, onEnded }: { id: string; dark: boolean; fontSize: number; onEnded: (gone: boolean) => void }) => (
    <div data-testid="terminal" data-id={id} data-dark={dark} data-size={fontSize}><button type="button" onClick={() => onEnded(false)}>shell ends</button><button type="button" onClick={() => onEnded(true)}>closed elsewhere</button></div>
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
});
