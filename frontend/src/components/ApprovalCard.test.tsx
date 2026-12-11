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

  it('names tools it has no wording for in plain words', () => {
    render(<ApprovalCard agentName="MacKenzie" approval={{ id: 'a-2', tool: 'order_pizza', arguments: {} }} onAnswer={vi.fn()} />);

    expect(screen.getByText('MacKenzie wants to use order pizza')).toBeInTheDocument();
    expect(screen.queryByText(/order_pizza/)).not.toBeInTheDocument();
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

  it('asks about a helper in plain words and leaves out a model nobody chose', () => {
    const request = { id: 'a-5', tool: 'recruit_helper', arguments: { role: 'reviewer', task: 'Check tiny/calc.py', model: '' } };
    render(<ApprovalCard agentName="Scratch" approval={request} onAnswer={vi.fn()} />);

    expect(screen.getByText('Scratch wants to delegate a task')).toBeInTheDocument();
    expect(screen.getByText('Specialist')).toBeInTheDocument();
    expect(screen.getByText('reviewer')).toBeInTheDocument();
    expect(screen.queryByText('Model')).not.toBeInTheDocument();
    expect(screen.queryByText(/recruit/i)).not.toBeInTheDocument();
  });

  it('shows a model that was chosen', () => {
    const request = { id: 'a-6', tool: 'recruit_helper', arguments: { role: 'reviewer', task: 'Check it', model: 'gemini-3.8-flash' } };
    render(<ApprovalCard agentName="Scratch" approval={request} onAnswer={vi.fn()} />);

    expect(screen.getByText('Model')).toBeInTheDocument();
    expect(screen.getByText('gemini-3.8-flash')).toBeInTheDocument();
  });

  it('lists the files of a part and skips an empty check', () => {
    const request = { id: 'a-7', tool: 'assign_part', arguments: { name: 'build-calc', task: 'Write add', files: ['tiny/calc.py', 'tiny/test_calc.py'], model: '', check: '' } };
    render(<ApprovalCard agentName="Scratch" approval={request} onAnswer={vi.fn()} />);

    expect(screen.getByText('Scratch wants to assign a part to a builder')).toBeInTheDocument();
    expect(screen.getByText('Part')).toBeInTheDocument();
    expect(screen.getByText('tiny/calc.py, tiny/test_calc.py')).toBeInTheDocument();
    expect(screen.queryByText('Check command')).not.toBeInTheDocument();
    expect(screen.queryByText('Model')).not.toBeInTheDocument();
  });

  it('carries the agent and a badge in its header', () => {
    render(<ApprovalCard agentName="MacKenzie" approval={approval} onAnswer={vi.fn()} />);

    const card = screen.getByRole('group', { name: 'Approval needed' });
    expect(card.querySelector('.approvalHeader .avatar')).not.toBeNull();
    expect(screen.getByText('Needs approval')).toBeInTheDocument();
  });

  it('asks whether a job may keep spending, in plain words', () => {
    const request = { id: 'a-8', tool: 'keep_spending', arguments: { spent_so_far: '$2.40', asked_every: '$1.00' } };
    render(<ApprovalCard agentName="Scratch" approval={request} onAnswer={vi.fn()} />);

    expect(screen.getByText('Scratch wants to keep spending on this job')).toBeInTheDocument();
    expect(screen.getByText('Spent so far')).toBeInTheDocument();
    expect(screen.getByText('$2.40')).toBeInTheDocument();
    expect(screen.getByText('Deny stops the job here. Its work is saved, so it can be resumed later.')).toBeInTheDocument();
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
