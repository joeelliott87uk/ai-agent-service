import { describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { byFile, countOf, summary } from './intel';
import ProblemsView from './components/ProblemsView';
import type { Problem } from './api';

const at = (path: string, line: number, kind: Problem['kind'], message: string): Problem => ({ path, line, column: 3, end_line: line, end_column: 9, kind, message, source: 'Pyright', code: 'reportMissingImports' });
const problems = [at('backend/config.py', 5, 'error', 'Import "pydantic_settings" could not be resolved'), at('backend/config.py', 9, 'warning', 'x is not used'), at('frontend/src/App.tsx', 12, 'error', "Type 'string' is not assignable to type 'number'")];
const python = { id: 'python', title: 'Python', endings: ['.py'], installed: false, running: false, install: 'npm install -g pyright' };

describe('what is wrong, counted and grouped', () => {
  it('counts each kind and says it in a few words', () => {
    expect(countOf(problems)).toEqual({ errors: 2, warnings: 1 });
    expect(summary(problems)).toBe('2 errors, 1 warning');
    expect(summary([problems[1]])).toBe('1 warning');
    expect(summary([])).toBe('No problems');
  });

  it('groups them by file in the order they came', () => {
    expect(byFile(problems).map(group => [group.path, group.problems.length])).toEqual([['backend/config.py', 2], ['frontend/src/App.tsx', 1]]);
  });
});

describe('the Problems list', () => {
  it('shows each problem under its file with where and why, and opens the file at that line', async () => {
    const user = userEvent.setup();
    const onOpen = vi.fn();
    render(<ProblemsView problems={problems} missing={[]} onOpen={onOpen} onInstall={vi.fn()} />);

    const config = within(screen.getByRole('region', { name: 'backend/config.py' }));

    expect(config.getByText('1 error, 1 warning')).toBeInTheDocument();
    expect(config.getAllByText('Pyright reportMissingImports')).toHaveLength(2);
    expect(config.getByText('Ln 5, Col 3')).toBeInTheDocument();
    expect(config.getByLabelText('error')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /is not assignable to type/ }));

    expect(onOpen).toHaveBeenCalledWith('frontend/src/App.tsx', 12);
  });

  it('says when a language in use is not being checked, and installs its server', async () => {
    const user = userEvent.setup();
    const onInstall = vi.fn();
    render(<ProblemsView problems={[]} missing={[python]} onOpen={vi.fn()} onInstall={onInstall} />);

    expect(screen.getByRole('status')).toHaveTextContent('Python is not being checked: its language server is not on this computer. Install runs npm install -g pyright in a terminal here.');
    expect(screen.queryByText(/No problems found/)).not.toBeInTheDocument();  // nothing was checked, so nothing is claimed

    await user.click(screen.getByRole('button', { name: 'Install' }));

    expect(onInstall).toHaveBeenCalledWith('python');
  });

  it('hands one problem, or all of a file\'s, to an agent to fix', async () => {
    const user = userEvent.setup();
    const onAsk = vi.fn();
    render(<ProblemsView problems={problems} missing={[]} onOpen={vi.fn()} onInstall={vi.fn()} onAsk={onAsk} />);

    await user.click(screen.getByRole('button', { name: 'Ask the agent to fix: x is not used' }));
    expect(onAsk).toHaveBeenLastCalledWith([problems[1]]);

    await user.click(screen.getByRole('button', { name: 'Ask the agent to fix all 2' }));
    expect(onAsk).toHaveBeenLastCalledWith([problems[0], problems[1]]);
    expect(screen.getByRole('button', { name: 'Ask the agent to fix it' })).toBeInTheDocument();
  });

  it('offers no agent when the project has none', () => {
    render(<ProblemsView problems={problems} missing={[]} onOpen={vi.fn()} onInstall={vi.fn()} />);

    expect(screen.queryByRole('button', { name: /Ask/ })).not.toBeInTheDocument();
  });

  it('says so plainly when the open files have nothing wrong', () => {
    render(<ProblemsView problems={[]} missing={[]} onOpen={vi.fn()} onInstall={vi.fn()} />);

    expect(screen.getByText('No problems found in the files you have open.')).toBeInTheDocument();
  });
});
