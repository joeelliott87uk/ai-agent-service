import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import ApprovalCard from './ApprovalCard';

const approval = {
  id: 'a-1',
  tool: 'write_file',
  arguments: { path: 'notes/todo.txt', content: 'line one\nline two', overwrite: false },
};

describe('ApprovalCard', () => {
  it('describes the action and every detail of the call', () => {
    render(<ApprovalCard agentName="MacKenzie" approval={approval} onAnswer={vi.fn()} />);

    expect(screen.getByText('MacKenzie wants to write a file')).toBeInTheDocument();
    expect(screen.getByText('notes/todo.txt')).toBeInTheDocument();
    expect(screen.getByText('Overwrite')).toBeInTheDocument();
    expect(screen.getByText('No')).toBeInTheDocument();
    expect(screen.getByText(/line one/)).toBeInTheDocument();
    expect(screen.queryByText(/replaces the file/)).not.toBeInTheDocument();
  });

  it('names tools it has no wording for', () => {
    render(<ApprovalCard agentName="MacKenzie" approval={{ id: 'a-2', tool: 'order_pizza', arguments: {} }} onAnswer={vi.fn()} />);

    expect(screen.getByText('MacKenzie wants to use order_pizza')).toBeInTheDocument();
  });

  it('explains that a pull request merges nothing', () => {
    const request = {
      id: 'a-3',
      tool: 'open_pull_request',
      arguments: { repo: 'o/r', title: 'Fix docs', branch: 'fix-docs', files: 'docs.md\n--------------------\nhello' },
    };
    render(<ApprovalCard agentName="MacKenzie" approval={request} onAnswer={vi.fn()} />);

    expect(screen.getByText('MacKenzie wants to open a pull request')).toBeInTheDocument();
    expect(screen.getByText('Fix docs')).toBeInTheDocument();
    expect(screen.getByText(/Nothing is merged/)).toBeInTheDocument();
  });

  it('shows what a command can reach', () => {
    const offline = { id: 'a-4', tool: 'run_command', arguments: { command: 'python hello.py', network: false } };
    const { unmount } = render(<ApprovalCard agentName="MacKenzie" approval={offline} onAnswer={vi.fn()} />);

    expect(screen.getByText('MacKenzie wants to run a command')).toBeInTheDocument();
    expect(screen.getByText('python hello.py')).toBeInTheDocument();
    expect(screen.getByText(/no internet/)).toBeInTheDocument();
    unmount();

    render(<ApprovalCard agentName="MacKenzie" approval={{ ...offline, arguments: { command: 'pip install x', network: true } }} onAnswer={vi.fn()} />);

    expect(screen.getByText(/can reach the internet/)).toBeInTheDocument();
  });

  it('reports the answer', async () => {
    const onAnswer = vi.fn();
    const user = userEvent.setup();
    render(<ApprovalCard agentName="MacKenzie" approval={approval} onAnswer={onAnswer} />);

    await user.click(screen.getByRole('button', { name: 'Approve' }));
    await user.click(screen.getByRole('button', { name: 'Deny' }));

    expect(onAnswer).toHaveBeenNthCalledWith(1, approval, true);
    expect(onAnswer).toHaveBeenNthCalledWith(2, approval, false);
  });
});