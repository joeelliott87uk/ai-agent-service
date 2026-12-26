import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import DebugView from './components/DebugView';
import { useDebug } from './debug';
import * as api from './api';
import type { DebugState } from './api';

vi.mock('./api', async importOriginal => ({
  ...(await importOriginal<typeof import('./api')>()),
  getDebug: vi.fn(), startDebug: vi.fn(), debugDo: vi.fn(), setDebugBreakpoints: vi.fn(), getDebugScopes: vi.fn(), getDebugValues: vi.fn(), debugEvaluate: vi.fn(),
}));

const none: DebugState = { status: 'none', files: ['.py'] };
const stopped: DebugState = {
  status: 'stopped', files: ['.py'], name: 'sums.py', code: null, reason: 'breakpoint', text: '', output: [{ kind: 'out', text: 'starting\n' }], output_at: 1,
  frames: [{ id: 7, name: 'total', path: 'sums.py', line: 5, mine: true }, { id: 8, name: '<module>', path: 'sums.py', line: 12, mine: true }, { id: 9, name: 'run', path: '/usr/lib/runpy.py', line: 88, mine: false }],
  breakpoints: { 'sums.py': [{ line: 5, verified: true, message: '' }] },
};
const onStopped = vi.fn();
const onOpen = vi.fn();
const onTerminal = vi.fn();

function Page({ file = 'sums.py' as string | null }) {
  const debug = useDebug('p-1', onStopped, onTerminal);

  return <><DebugView projectId="p-1" debug={debug} file={file} onOpen={onOpen} /><button type="button" onClick={() => debug.toggle('sums.py', 5)}>toggle 5</button></>;
}

beforeEach(() => {
  window.localStorage.clear();
  onStopped.mockReset();
  onOpen.mockReset();
  onTerminal.mockReset();
  vi.mocked(api.getDebug).mockReset().mockResolvedValue(none);
  vi.mocked(api.startDebug).mockReset().mockResolvedValue({ ...stopped, status: 'running', frames: [], output: [] });
  vi.mocked(api.debugDo).mockReset().mockResolvedValue({ ...stopped, output: [] });
  vi.mocked(api.setDebugBreakpoints).mockReset().mockResolvedValue({ ...stopped, output: [] });
  vi.mocked(api.getDebugScopes).mockReset().mockResolvedValue([{ name: 'Locals', ref: 3, expensive: false }, { name: 'Globals', ref: 4, expensive: true }]);
  vi.mocked(api.getDebugValues).mockReset().mockImplementation(async (_id, ref) => (ref === 3 ? [{ name: 'price', value: '2', type: 'int', ref: 0 }, { name: 'prices', value: '[2, 3, 5]', type: 'list', ref: 11 }] : [{ name: '0', value: '2', type: 'int', ref: 0 }]));
  vi.mocked(api.debugEvaluate).mockReset().mockResolvedValue({ result: '10', type: 'int', ref: 0 });
});

describe('the debugger', () => {
  it('starts the open file with the breakpoints that are set and which errors to stop on', async () => {
    const user = userEvent.setup();
    render(<Page />);

    await user.click(screen.getByRole('button', { name: 'toggle 5' }));
    expect(within(screen.getByRole('region', { name: 'Breakpoints' })).getByRole('button', { name: 'sums.py:5' })).toBeInTheDocument();
    expect(JSON.parse(window.localStorage.getItem('breakpoints p-1')!)).toEqual({ 'sums.py': [{ line: 5 }] });  // kept for next time

    await user.selectOptions(screen.getByRole('combobox', { name: 'Stop on' }), 'all');
    await user.click(await screen.findByRole('button', { name: 'Debug sums.py' }));

    expect(api.startDebug).toHaveBeenCalledWith('p-1', { file: 'sums.py' }, { 'sums.py': [{ line: 5 }] }, 'all');
    expect(await screen.findByRole('status')).toHaveTextContent('sums.py is running…');
    expect(screen.getByRole('button', { name: 'Step over' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Pause' })).toBeEnabled();
  });

  it('does not offer to debug a kind of file there is no debugger for', async () => {
    render(<Page file="notes.md" />);

    await vi.waitFor(() => expect(api.getDebug).toHaveBeenCalled());
    expect(screen.getByRole('button', { name: 'Debug the open file' })).toBeDisabled();
  });

  it('shows where it stopped, the calls that led there and the values, and takes the editor to the line once', async () => {
    vi.mocked(api.getDebug).mockResolvedValue(stopped);
    const user = userEvent.setup();
    render(<Page />);

    expect(await screen.findByRole('status')).toHaveTextContent('Stopped in total, sums.py:5 (breakpoint)');
    expect(onStopped).toHaveBeenCalledWith('sums.py', 5);

    const locals = within(await screen.findByRole('region', { name: 'Locals' }));

    expect(await locals.findByText('[2, 3, 5]')).toBeInTheDocument();
    expect(api.getDebugValues).toHaveBeenCalledWith('p-1', 3, 7);
    expect(screen.queryByRole('region', { name: 'Globals' })).not.toBeInTheDocument();  // only asked for when wanted: it is a slow one

    await user.click(locals.getByRole('button', { name: 'Open prices' }));
    expect(api.getDebugValues).toHaveBeenLastCalledWith('p-1', 11, 7);

    await user.click(within(screen.getByRole('region', { name: 'Call stack' })).getByRole('button', { name: /<module>/ }));
    expect(onOpen).toHaveBeenLastCalledWith('sums.py', 12);
    await vi.waitFor(() => expect(api.getDebugScopes).toHaveBeenLastCalledWith('p-1', 8));

    await user.click(screen.getByRole('button', { name: /^run/ }));
    expect(onOpen).toHaveBeenCalledTimes(1);  // a file outside the project is not opened
  });

  it('steps, carries on and stops', async () => {
    vi.mocked(api.getDebug).mockResolvedValue(stopped);
    const user = userEvent.setup();
    render(<Page />);

    for (const [name, what] of [['Step over', 'over'], ['Step into', 'into'], ['Step out', 'out'], ['Continue', 'continue'], ['Stop', 'stop']]) {
      await user.click(await screen.findByRole('button', { name }));
      expect(api.debugDo).toHaveBeenLastCalledWith('p-1', what);
    }
  });

  it('watches expressions, works one out in the console, and says why one could not be', async () => {
    vi.mocked(api.getDebug).mockResolvedValue(stopped);
    const user = userEvent.setup();
    render(<Page />);

    await user.type(await screen.findByRole('textbox', { name: 'Watch an expression' }), 'sum(prices){Enter}');

    expect(await within(screen.getByRole('region', { name: 'Watch' })).findByText('10')).toBeInTheDocument();
    expect(api.debugEvaluate).toHaveBeenCalledWith('p-1', 'sum(prices)', 7, true);

    vi.mocked(api.debugEvaluate).mockRejectedValueOnce(new Error("name 'nope' is not defined"));
    await user.type(screen.getByRole('textbox', { name: 'Work out an expression' }), 'nope{Enter}');

    const console = screen.getByLabelText('What the program printed');

    expect(await within(console).findByText(/name 'nope' is not defined/)).toBeInTheDocument();
    expect(console).toHaveTextContent('> nope');
  });

  it('gives a breakpoint a condition, tells a program that is running, and removes one', async () => {
    vi.mocked(api.getDebug).mockResolvedValue(stopped);
    window.localStorage.setItem('breakpoints p-1', JSON.stringify({ 'sums.py': [{ line: 5 }] }));
    const user = userEvent.setup();
    render(<Page />);

    await user.click(await screen.findByRole('button', { name: 'if…' }));
    await user.type(screen.getByRole('textbox', { name: 'Condition for sums.py:5' }), 'price == 5{Enter}');

    expect(api.setDebugBreakpoints).toHaveBeenCalledWith('p-1', 'sums.py', [{ line: 5, condition: 'price == 5' }]);
    expect(await screen.findByRole('button', { name: 'if price == 5' })).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Remove the breakpoint at sums.py:5' }));

    expect(api.setDebugBreakpoints).toHaveBeenLastCalledWith('p-1', 'sums.py', []);
    expect(screen.getByText(/None yet/)).toBeInTheDocument();
  });

  it('says why the debugger could not start', async () => {
    vi.mocked(api.startDebug).mockRejectedValue(new Error('The Python debugger is not installed in this app\'s Python yet.'));
    const user = userEvent.setup();
    render(<Page />);

    await user.click(await screen.findByRole('button', { name: 'Debug sums.py' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('The Python debugger is not installed');
  });

  it('starts a server under the debugger, and brings its terminal forward once', async () => {
    vi.mocked(api.getDebug).mockResolvedValue({ ...none, servers: [{ key: 'FastAPI:backend', name: 'FastAPI (backend)' }] });
    vi.mocked(api.startDebug).mockResolvedValue({ ...stopped, status: 'running', frames: [], output: [], terminal: 't-9' });
    const user = userEvent.setup();
    render(<Page file={null} />);

    await user.click(await screen.findByRole('button', { name: 'Debug the FastAPI (backend) server' }));

    expect(api.startDebug).toHaveBeenCalledWith('p-1', { server: 'FastAPI:backend' }, {}, 'uncaught');
    await vi.waitFor(() => expect(onTerminal).toHaveBeenCalledWith('t-9'));
    expect(onTerminal).toHaveBeenCalledTimes(1);
    expect(screen.getByLabelText('What the program printed')).toHaveTextContent('prints in its own terminal tab');
  });
});
