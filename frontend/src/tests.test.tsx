import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import TestsView from './components/TestsView';
import * as api from './api';
import type { TestSet } from './api';

vi.mock('./api', async importOriginal => ({
  ...(await importOriginal<typeof import('./api')>()),
  getTestTree: vi.fn(), findTests: vi.fn(), runTestTree: vi.fn(),
}));

const set: TestSet = {
  key: 'pytest:backend', runner: 'pytest', title: 'pytest', folder: 'backend', needs: [], ready: true, found: true, running: false, terminal: 't-1', covers_now: true,
  counts: { passed: 1, failed: 1, skipped: 1, none: 1 }, errors: [],
  files: [{ path: 'tests/test_sums.py', tests: [
    { id: 'tests/test_sums.py::test_adds', name: 'test_adds', line: 4, state: 'passed', message: '', at: null, seconds: 0.004 },
    { id: 'tests/test_sums.py::test_takes_away', name: 'test_takes_away', line: 8, state: 'failed', message: 'assert 2 == 3', at: 11, seconds: 1.25 },
    { id: 'tests/test_sums.py::test_later', name: 'test_later', line: 14, state: 'skipped', message: 'not written yet', at: null, seconds: 0 },
    { id: 'tests/test_sums.py::test_new', name: 'test_new', line: 18, state: 'none', message: '', at: null, seconds: null },
  ] }],
};
const terminal = { id: 't-2', name: 'pytest', number: 2, kept: true, ended: false };
const onOpen = vi.fn();
const onTerminal = vi.fn();
const onAsk = vi.fn();

beforeEach(() => {
  for (const mock of [onOpen, onTerminal, onAsk]) mock.mockReset();
  vi.mocked(api.getTestTree).mockReset().mockResolvedValue([set]);
  vi.mocked(api.findTests).mockReset().mockResolvedValue([set]);
  vi.mocked(api.runTestTree).mockReset().mockResolvedValue({ terminal, tests: [{ ...set, running: true, terminal: 't-2' }] });
});

function view(saved = 0) {
  return <TestsView projectId="p-1" saved={saved} onOpen={onOpen} onTerminal={onTerminal} onAsk={onAsk} />;
}

describe('the Tests view', () => {
  it('shows every test under its file with how it ended, and opens one where it starts or where it failed', async () => {
    const user = userEvent.setup();
    render(view());

    const tests = within(await screen.findByRole('region', { name: 'pytest in backend' }));

    expect(tests.getByRole('status')).toHaveTextContent('4 tests: 1 passed, 1 failed, 1 skipped, 1 not run.');
    expect(tests.getAllByRole('img').map(light => light.getAttribute('aria-label'))).toEqual(['Passed', 'Failed', 'Skipped', 'Not run yet']);
    expect(tests.getByText('1 failed')).toBeInTheDocument();  // beside the file
    expect(tests.getByText('4 ms')).toBeInTheDocument();
    expect(tests.getByText('1.3 s')).toBeInTheDocument();

    await user.click(tests.getByRole('button', { name: 'test_adds' }));
    expect(onOpen).toHaveBeenLastCalledWith('backend/tests/test_sums.py', 4);

    await user.click(tests.getByRole('button', { name: 'test_takes_away' }));
    expect(onOpen).toHaveBeenLastCalledWith('backend/tests/test_sums.py', 11);  // the line it stopped on

    await user.click(tests.getByRole('button', { name: 'Hide the tests in tests/test_sums.py' }));
    expect(tests.queryByRole('button', { name: 'test_adds' })).not.toBeInTheDocument();
  });

  it('runs one test, one file, everything, or only what failed, and shows the terminal', async () => {
    const user = userEvent.setup();
    render(view());

    await user.click(await screen.findByRole('button', { name: 'Run test_adds' }));
    expect(api.runTestTree).toHaveBeenLastCalledWith('p-1', 'pytest:backend', { tests: ['tests/test_sums.py::test_adds'] });
    expect(onTerminal).toHaveBeenCalledWith('t-2');
    expect(await screen.findByRole('button', { name: 'Running… show' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Run all' })).toBeDisabled();  // not twice at once

    vi.mocked(api.runTestTree).mockResolvedValue({ terminal, tests: [set] });
    await user.click(screen.getByRole('button', { name: 'Running… show' }));
    expect(onTerminal).toHaveBeenLastCalledWith('t-2');
  });

  it('runs a file, everything and what failed', async () => {
    vi.mocked(api.runTestTree).mockResolvedValue({ terminal, tests: [set] });
    const user = userEvent.setup();
    render(view());

    await user.click(await screen.findByRole('button', { name: 'Run the tests in tests/test_sums.py' }));
    expect(api.runTestTree).toHaveBeenLastCalledWith('p-1', 'pytest:backend', { files: ['tests/test_sums.py'] });

    await user.click(screen.getByRole('button', { name: 'Run all' }));
    expect(api.runTestTree).toHaveBeenLastCalledWith('p-1', 'pytest:backend', {});

    await user.click(screen.getByRole('button', { name: 'Run failed' }));
    expect(api.runTestTree).toHaveBeenLastCalledWith('p-1', 'pytest:backend', { failed: true });
  });

  it('shows why a test failed and hands it to an agent with the test, the file and the error', async () => {
    const user = userEvent.setup();
    render(view());

    await user.click(await screen.findByRole('button', { name: 'Why' }));
    expect(screen.getByText('assert 2 == 3')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Ask agent to fix' }));

    expect(onAsk).toHaveBeenCalledWith(expect.stringContaining('This test is failing: test_takes_away in backend/tests/test_sums.py, at line 11.'), ['backend/tests/test_sums.py']);
    expect(onAsk.mock.calls[0][0]).toContain('assert 2 == 3');
    expect(onAsk.mock.calls[0][0]).toContain('its id is tests/test_sums.py::test_takes_away');
  });

  it('looks for the tests of a set once when it has never been looked through, and again on Refresh', async () => {
    vi.mocked(api.getTestTree).mockResolvedValue([{ ...set, found: false, files: [], counts: { passed: 0, failed: 0, skipped: 0, none: 0 }, terminal: null }]);
    const user = userEvent.setup();
    render(view());

    expect(await screen.findByRole('button', { name: 'test_adds' })).toBeInTheDocument();
    expect(api.findTests).toHaveBeenCalledTimes(1);

    await user.click(screen.getByRole('button', { name: 'Refresh' }));
    expect(api.findTests).toHaveBeenCalledTimes(2);
  });

  it('says when results are from before the last change, what could not be read, and why a run was refused', async () => {
    vi.mocked(api.getTestTree).mockResolvedValue([{ ...set, covers_now: false, errors: [{ file: 'tests/test_broken.py', message: "ModuleNotFoundError: No module named 'x'" }] }]);
    vi.mocked(api.runTestTree).mockRejectedValue(new Error('These tests are running already.'));
    const user = userEvent.setup();
    render(view());

    expect(await screen.findByText(/Files have changed since\./)).toBeInTheDocument();
    expect(screen.getByText(/No module named 'x'/)).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'tests/test_broken.py' }));
    expect(onOpen).toHaveBeenLastCalledWith('backend/tests/test_broken.py');

    await user.click(screen.getByRole('button', { name: 'Run all' }));
    expect(await screen.findByText('These tests are running already.')).toBeInTheDocument();
  });

  it('runs what failed again when a file is saved, only when asked to, and without taking the terminal over', async () => {
    vi.mocked(api.runTestTree).mockResolvedValue({ terminal, tests: [set] });
    const user = userEvent.setup();
    const shown = render(view(0));

    await screen.findByRole('button', { name: 'Run all' });
    shown.rerender(view(1));
    expect(api.runTestTree).not.toHaveBeenCalled();

    await user.click(screen.getByRole('checkbox', { name: 'Run again when a file is saved' }));
    shown.rerender(view(2));

    await vi.waitFor(() => expect(api.runTestTree).toHaveBeenCalledWith('p-1', 'pytest:backend', { failed: true }));
    expect(onTerminal).not.toHaveBeenCalled();
  });

  it('says so when the project has no tests, and what a set still needs', async () => {
    vi.mocked(api.getTestTree).mockResolvedValue([]);
    const shown = render(view());

    expect(await screen.findByText(/No tests were found in this project/)).toBeInTheDocument();
    shown.unmount();

    vi.mocked(api.getTestTree).mockResolvedValue([{ ...set, ready: false, found: false, needs: [{ name: 'Its packages are installed', met: false, fix: null }], files: [] }]);
    render(view());

    expect(await screen.findByText('Cannot run yet: its packages are installed is not so.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Run all' })).toBeDisabled();
    expect(api.findTests).not.toHaveBeenCalled();
  });
});
