import { describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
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

  it('asks for a number of images, and says the number is a ceiling', () => {
    const request = { id: 'a-9', tool: 'propose_images', arguments: { count: 12, purpose: 'Hero, three services, about, contact.' } };
    render(<ApprovalCard agentName="MacKenzie" approval={request} onAnswer={vi.fn()} />);

    expect(screen.getByText('MacKenzie wants to generate images for this job')).toBeInTheDocument();
    expect(screen.getByText('Up to')).toBeInTheDocument();
    expect(screen.getByText('12')).toBeInTheDocument();
    expect(screen.getByText('Hero, three services, about, contact.')).toBeInTheDocument();
    expect(screen.getByText(/up to that number and never past it/)).toBeInTheDocument();
  });

  it('lays out a proposed workflow phase by phase, with its gates', () => {
    const request = {
      id: 'a-10', tool: 'propose_workflow',
      arguments: {
        name: 'Build the site', scope: 'Only files in this project.', max_changed_lines: 0,
        phases: [
          { name: 'Plan', instructions: 'Write the site plan.', gate: 'approval', command: '' },
          { name: 'Build', instructions: 'Build the pages.', gate: 'command', command: 'npm test' },
          { name: 'Report', instructions: 'Say what was built.', gate: 'none', command: '' },
        ],
      },
    };
    render(<ApprovalCard agentName="MacKenzie" approval={request} onAnswer={vi.fn()} />);

    expect(screen.getByText('MacKenzie wants to follow this workflow for the job')).toBeInTheDocument();
    expect(screen.getByText('Build the site')).toBeInTheDocument();
    const phases = within(screen.getByRole('list', { name: 'Phases' })).getAllByRole('listitem');
    expect(phases).toHaveLength(3);
    expect(phases[0]).toHaveTextContent('Plan');
    expect(phases[0]).toHaveTextContent('Then waits for your approval');
    expect(phases[1]).toHaveTextContent('Then this must succeed: npm test');
    expect(phases[2]).not.toHaveTextContent('Then');
    expect(screen.queryByText('Most lines it may change')).not.toBeInTheDocument();  // no limit was proposed
    expect(screen.queryByText(/object Object/)).not.toBeInTheDocument();
    expect(screen.getByText(/It cannot skip a phase, a check or an approval/)).toBeInTheDocument();
  });

  it('draws the phases when the server sends them as text, which is how they really arrive', () => {
    const asText = [
      { name: 'Plan', instructions: 'Write the site plan.', gate: 'approval', command: '' },
      { name: 'Build', instructions: 'Build the pages. Use {braces} and\n\nblank lines freely.', gate: 'none', command: '' },
    ].map(phase => JSON.stringify(phase, null, 2)).join('\n\n');
    const request = { id: 'a-11', tool: 'propose_workflow', arguments: { name: 'Build the site', scope: 'Only this folder.', phases: asText, max_changed_lines: 0 } };
    render(<ApprovalCard agentName="MacKenzie" approval={request} onAnswer={vi.fn()} />);

    const phases = within(screen.getByRole('list', { name: 'Phases' })).getAllByRole('listitem');
    expect(phases).toHaveLength(2);
    expect(phases[0]).toHaveTextContent('Plan');
    expect(phases[0]).toHaveTextContent('Then waits for your approval');
    expect(phases[1]).toHaveTextContent('Use {braces} and');
  });

  it('shows the phases as they came when they cannot be read, and never hides them', () => {
    const request = { id: 'a-12', tool: 'propose_workflow', arguments: { name: 'Build the site', scope: '', phases: '{ "name": "Plan", "instructions": "Write… (900 more characters)', max_changed_lines: 0 } };
    render(<ApprovalCard agentName="MacKenzie" approval={request} onAnswer={vi.fn()} />);

    expect(screen.queryByRole('list', { name: 'Phases' })).not.toBeInTheDocument();
    expect(screen.getByText('Phases')).toBeInTheDocument();
    expect(screen.getByText(/"name": "Plan"/)).toBeInTheDocument();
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
describe('ApprovalCard for a phase', () => {
  const phase = {
    id: 'p-1',
    tool: 'complete_phase',
    // The server sends a list as text with a blank line between items
    arguments: { phase: 'Art direction', summary: 'Plan written and portrait made.', made: 'PLAN.md\n\nart-direction/greg reference.jpg' },
  };

  it('shows the files and pictures the phase made, each opening the real file', () => {
    render(<ApprovalCard agentName="MacKenzie" agentId="agent-7" approval={phase} onAnswer={vi.fn()} />);

    expect(screen.getByText('MacKenzie wants to finish a phase')).toBeInTheDocument();
    expect(screen.getByText('What was done')).toBeInTheDocument();

    const made = screen.getByLabelText('Made in this phase');
    const picture = within(made).getByRole('img', { name: 'art-direction/greg reference.jpg' });

    expect(picture).toHaveAttribute('src', '/api/agents/agent-7/files/download?path=art-direction/greg%20reference.jpg');
    expect(within(made).getByRole('link', { name: 'PLAN.md' })).toHaveAttribute('href', '/api/agents/agent-7/files/download?path=PLAN.md');
    expect(screen.getByText(/Look at what was made before you approve/)).toBeInTheDocument();
    expect(screen.queryByText('Made')).not.toBeInTheDocument();
  });

  it('still lists the files when it does not know which agent they belong to', () => {
    render(<ApprovalCard agentName="MacKenzie" approval={phase} onAnswer={vi.fn()} />);

    const made = screen.getByLabelText('Made in this phase');

    expect(within(made).getByText('PLAN.md')).toBeInTheDocument();
    expect(within(made).getByText('art-direction/greg reference.jpg')).toBeInTheDocument();
    expect(within(made).queryByRole('img')).not.toBeInTheDocument();
  });

  it('shows what a proposed workflow is assuming, apart from the other details', () => {
    const proposal = {
      id: 'w-9',
      tool: 'propose_workflow',
      arguments: { name: 'Site', scope: '', phases: '', max_changed_lines: 0, assumptions: 'Greg is a real client.\n\nThe site is a draft for review.' },
    };
    render(<ApprovalCard agentName="MacKenzie" approval={proposal} onAnswer={vi.fn()} />);

    const note = screen.getByRole('note', { name: 'Assumptions' });

    expect(within(note).getAllByRole('listitem').map(item => item.textContent)).toEqual(['Greg is a real client.', 'The site is a draft for review.']);
    expect(screen.queryByText('Assumptions')).not.toBeInTheDocument();
  });
});
