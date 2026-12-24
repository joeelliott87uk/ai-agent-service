import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { SEND_TO_CHAT, sendToChat, terminalBlock } from './sendToChat';
import ContextMenu from './components/ContextMenu';
import ToolSetup from './components/ToolSetup';
import * as api from './api';

vi.mock('./api', async importOriginal => ({ ...(await importOriginal<typeof import('./api')>()), getToolChoices: vi.fn(), saveToolChoices: vi.fn() }));

describe('sending a block to the chat', () => {
  it('makes what was selected in a terminal something to point an agent at, tidied and named', () => {
    const block = terminalBlock('t-1', 'PowerShell', 'Traceback (most recent call last):   \r\n  File "main.py", line 7\r\nModuleNotFoundError: No module named \'backend\'\r\n\r\n');

    expect(block).toEqual({
      kind: 'terminal', terminal: 't-1', label: 'PowerShell: Traceback (most recent call … (+2 lines)',
      text: 'Traceback (most recent call last):\n  File "main.py", line 7\nModuleNotFoundError: No module named \'backend\'',
    });
    expect(terminalBlock('t-1', 'PowerShell', '   \n ')).toBeNull();
    expect(terminalBlock('t-1', 'bash', 'ls')?.label).toBe('bash: ls');
  });

  it('keeps the end of a very long selection, where the error is', () => {
    const block = terminalBlock('t-1', 'bash', `${'x'.repeat(9000)}\nthe error`);

    expect(block?.text?.length).toBe(8000);
    expect(block?.text?.endsWith('the error')).toBe(true);
  });

  it('tells the Code window, which is what puts it with the next message', () => {
    const heard = vi.fn();
    window.addEventListener(SEND_TO_CHAT, event => heard((event as CustomEvent).detail));

    sendToChat({ kind: 'terminal', label: 'bash: ls', terminal: 't-1', text: 'ls' });

    expect(heard).toHaveBeenCalledWith({ kind: 'terminal', label: 'bash: ls', terminal: 't-1', text: 'ls' });
  });
});

describe('the menu on a right click', () => {
  it('runs a choice and closes, leaves a greyed one alone, and closes on Escape', async () => {
    const user = userEvent.setup();
    const send = vi.fn();
    const copy = vi.fn();
    const onClose = vi.fn();
    render(<ContextMenu at={{ x: 10, y: 10 }} onClose={onClose} items={[{ name: 'Send to chat', keys: 'Ctrl+Shift+L', run: send }, { name: 'Copy', disabled: true, run: copy }]} />);

    expect(screen.getByRole('menuitem', { name: /Send to chat/ })).toHaveTextContent('Ctrl+Shift+L');

    await user.click(screen.getByRole('menuitem', { name: 'Copy' }));
    expect(copy).not.toHaveBeenCalled();

    await user.click(screen.getByRole('menuitem', { name: /Send to chat/ }));
    expect(send).toHaveBeenCalled();
    expect(onClose).toHaveBeenCalledTimes(1);

    await user.keyboard('{Escape}');
    expect(onClose).toHaveBeenCalledTimes(2);
  });
});

const claude = { id: 'claude', title: 'Claude Code', installed: false, asks_first: true, where: '', said: '', install: 'npm install -g @anthropic-ai/claude-code', own: false };
const codex = { id: 'codex', title: 'Codex', installed: true, asks_first: false, where: 'C:\\Users\\joe\\AppData\\Roaming\\npm\\codex.cmd', said: '', install: 'npm install -g @openai/codex', own: false, can_sign_in: true };

describe('setting up the coding tools', () => {
  beforeEach(() => {
    vi.mocked(api.getToolChoices).mockReset().mockResolvedValue({ tools: [claude, codex], paths: {}, added: [] });
    vi.mocked(api.saveToolChoices).mockReset().mockResolvedValue({ tools: [{ ...claude, installed: true, where: 'C:\\tools\\claude.exe', said: 'C:\\tools\\claude.exe' }, codex], paths: { claude: 'C:\\tools\\claude.exe' }, added: [] });
  });

  it('says what was found, installs one that was not, and runs one that was', async () => {
    const user = userEvent.setup();
    const onInstall = vi.fn();
    const onRun = vi.fn();
    const onSignIn = vi.fn();
    render(<ToolSetup onInstall={onInstall} onSignIn={onSignIn} onRun={onRun} onClose={vi.fn()} />);

    expect(await screen.findByText('Not found on this computer')).toBeInTheDocument();
    expect(screen.getByText('Found at C:\\Users\\joe\\AppData\\Roaming\\npm\\codex.cmd')).toBeInTheDocument();
    expect(screen.getByText('npm install -g @anthropic-ai/claude-code')).toBeInTheDocument();
    expect(screen.getByText(/Press Sign in once for each/)).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Sign in' }));
    expect(onSignIn).toHaveBeenCalledWith('codex');

    await user.click(screen.getByRole('button', { name: 'Install' }));
    expect(onInstall).toHaveBeenCalledWith('claude');

    await user.click(screen.getByRole('button', { name: 'Run' }));
    expect(onRun).toHaveBeenCalledWith('codex');
  });

  it('takes where a tool already is, and then shows it as found', async () => {
    const user = userEvent.setup();
    render(<ToolSetup onInstall={vi.fn()} onSignIn={vi.fn()} onRun={vi.fn()} onClose={vi.fn()} />);

    await user.type(await screen.findByRole('textbox', { name: 'Where Claude Code is' }), 'C:\\tools\\claude.exe{Enter}');

    expect(api.saveToolChoices).toHaveBeenCalledWith({ claude: 'C:\\tools\\claude.exe' }, [], undefined);
    expect(await screen.findByText('Found at C:\\tools\\claude.exe')).toBeInTheDocument();
    expect(screen.queryByRole('textbox', { name: 'Where Claude Code is' })).not.toBeInTheDocument();
  });

  it('lists the models to choose between for a tool that is here', async () => {
    const user = userEvent.setup();
    vi.mocked(api.getToolChoices).mockResolvedValue({ tools: [{ ...codex, takes_models: true, models: ['one'] }], paths: {}, added: [], models: { codex: ['one'] } });
    render(<ToolSetup onInstall={vi.fn()} onSignIn={vi.fn()} onRun={vi.fn()} onClose={vi.fn()} />);

    const box = await screen.findByRole('textbox', { name: 'Models to choose between for Codex' });

    expect(box).toHaveValue('one');

    await user.clear(box);
    await user.type(box, 'big, small ,{Enter}');

    expect(api.saveToolChoices).toHaveBeenCalledWith({}, [], { codex: ['big', 'small'] });
  });

  it('adds a tool of your own', async () => {
    const user = userEvent.setup();
    render(<ToolSetup onInstall={vi.fn()} onSignIn={vi.fn()} onRun={vi.fn()} onClose={vi.fn()} />);

    await screen.findByText('Not found on this computer');
    await user.type(screen.getByLabelText('Name'), 'My tool');
    await user.type(screen.getByLabelText('Command that starts it'), 'mytool --mcp {{mcp_url}');
    await user.click(screen.getByRole('button', { name: 'Add' }));

    expect(api.saveToolChoices).toHaveBeenCalledWith({}, [{ title: 'My tool', line: 'mytool --mcp {mcp_url}' }], undefined);
  });
});
