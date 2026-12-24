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
          { name: 'Plan', instructions: 'Write the site plan.', gate: 'approval', command: '', checks: [], look: false },
          { name: 'Build', instructions: 'Build the pages.', gate: 'command', command: 'npm test', checks: ['npm run build', 'npm run lint'], look: true },
          { name: 'Report', instructions: 'Say what was built.', gate: 'none', command: '', checks: [], look: false },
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
    expect(phases[1]).toHaveTextContent('Must pass: npm run build');
    expect(phases[1]).toHaveTextContent('Must pass: npm run lint');
    expect(phases[1]).toHaveTextContent('The pages must be looked at in the browser');
    expect(phases[0]).not.toHaveTextContent('Must pass');
    expect(phases[2]).not.toHaveTextContent('Then');
    expect(screen.queryByText('Most lines it may change')).not.toBeInTheDocument();  // no limit was proposed
    expect(screen.queryByText(/object Object/)).not.toBeInTheDocument();
    expect(screen.getByText(/It cannot skip a phase, a check or an approval/)).toBeInTheDocument();
  });

  it('makes a push straight to main unmistakable, and offers no yes for the rest of the chat', () => {
    const direct = { id: 'a-30', tool: 'run_command', can_remember: false, arguments: { command: 'git push origin main', network: true, pushes_directly_to: 'main' } };
    const { unmount } = render(<ApprovalCard agentName="Adrian" approval={direct} onAnswer={vi.fn()} />);

    expect(screen.getByText('Adrian wants to push directly to main')).toBeInTheDocument();
    expect(screen.getByText('Direct push')).toBeInTheDocument();
    expect(screen.getByRole('alert')).toHaveTextContent('This pushes straight to main on GitHub, with no pull request and no review.');
    expect(screen.queryByRole('button', { name: /Approve for this chat/ })).not.toBeInTheDocument();
    expect(screen.queryByText('pushes_directly_to')).not.toBeInTheDocument();
    unmount();

    const review = { id: 'a-31', tool: 'run_command', can_remember: true, arguments: { command: 'git push -u origin fix-nav', network: true } };
    render(<ApprovalCard agentName="Adrian" approval={review} onAnswer={vi.fn()} />);

    expect(screen.getByText('Adrian wants to run a command')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Approve for this chat/ })).toBeInTheDocument();
  });

  it('shows what the design starts from and the gates each phase must pass', () => {
    const request = {
      id: 'a-20', tool: 'propose_workflow',
      arguments: {
        name: 'Build the shop', scope: '', max_changed_lines: 0,
        design: JSON.stringify({ basis: 'Pico, oak and cream, Fraunces over Karla', references: ['https://rowanmews.example', 'assets/yours/bench.jpg'] }),
        phases: [
          { name: 'Pages', instructions: 'Build the pages.', gate: 'none', command: '', checks: [], look: true, review: false, handover_command: '', handover_port: 0 },
          { name: 'Accounts', instructions: 'Add sign-in.', gate: 'none', command: '', checks: [], look: false, review: true, handover_command: '', handover_port: 0 },
          { name: 'Hand over', instructions: 'Make it ready.', gate: 'none', command: '', checks: [], look: false, review: false, handover_command: 'npm install && npm start', handover_port: 3000 },
        ],
      },
    };
    render(<ApprovalCard agentName="MacKenzie" approval={request} onAnswer={vi.fn()} />);

    expect(screen.getByText('Pico, oak and cream, Fraunces over Karla')).toBeInTheDocument();
    expect(screen.getByText('https://rowanmews.example, assets/yours/bench.jpg')).toBeInTheDocument();
    const phases = within(screen.getByRole('list', { name: 'Phases' })).getAllByRole('listitem');
    expect(phases[0]).toHaveTextContent('and pass a design critic');
    expect(phases[1]).toHaveTextContent('An independent security review must leave nothing open');
    expect(phases[2]).toHaveTextContent('Must start from a clean folder with: npm install && npm start');
    expect(screen.queryByText(/"basis"/)).not.toBeInTheDocument();
  });

  it('takes the user\'s own photographs and logo on the image card', async () => {
    const sent: unknown[] = [];
    vi.stubGlobal('fetch', vi.fn(async (url: string, options: RequestInit) => {
      sent.push([url, JSON.parse(String(options.body))]);
      return new Response(JSON.stringify({ saved: ['assets/yours/logo.svg'] }), { status: 200 });
    }));
    const request = { id: 'a-21', tool: 'propose_images', arguments: { count: 3, purpose: 'A hero and two portraits.' } };
    render(<ApprovalCard agentName="MacKenzie" approval={request} onAnswer={vi.fn()} />);

    await userEvent.upload(screen.getByLabelText('Add your own photographs and logo'), new File(['<svg/>'], 'logo.svg', { type: 'image/svg+xml' }));

    expect(await screen.findByLabelText('Your pictures')).toHaveTextContent('Added: logo.svg');
    expect(sent).toHaveLength(1);
    expect((sent[0] as [string, { files: { name: string; data: string }[] }])[0]).toBe('/api/approvals/a-21/pictures');
    expect((sent[0] as [string, { files: { name: string; data: string }[] }])[1].files[0].name).toBe('logo.svg');
    expect((sent[0] as [string, { files: { name: string; data: string }[] }])[1].files[0].data).toMatch(/^data:image\/svg\+xml;base64,/);
    vi.unstubAllGlobals();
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

describe('who is asking and how many are waiting', () => {
  const card = { id: 'a-9', tool: 'run_command', can_remember: true, arguments: { command: 'npm test', network: false } };

  it('carries the name of the helper that asked, not the lead', () => {
    render(<ApprovalCard agentName="MacKenzie" approval={{ ...card, worker: "MacKenzie's tester" }} onAnswer={vi.fn()} />);

    expect(screen.getByText("MacKenzie's tester wants to run a command")).toBeInTheDocument();
  });

  it('says how many are waiting when there is more than one', () => {
    const { rerender } = render(<ApprovalCard agentName="MacKenzie" approval={card} onAnswer={vi.fn()} waiting={3} />);

    expect(screen.getByText('1 of 3 waiting')).toBeInTheDocument();

    rerender(<ApprovalCard agentName="MacKenzie" approval={card} onAnswer={vi.fn()} />);

    expect(screen.queryByText(/waiting$/)).not.toBeInTheDocument();
  });

  it('offers to allow that kind of action for the whole chat', () => {
    render(<ApprovalCard agentName="MacKenzie" approval={card} onAnswer={vi.fn()} />);

    expect(screen.getByRole('button', { name: 'Approve for this chat' })).toBeInTheDocument();
  });
});

it('says plainly on the card when a command is for the live server', () => {
  render(<ApprovalCard agentName="MacKenzie" approval={{ id: 's1', tool: 'server_command', arguments: { command: 'docker compose up -d', timeout_seconds: 0 } } as never} onAnswer={() => undefined} />);

  expect(screen.getByText('Live server')).toBeInTheDocument();
  expect(screen.getByText(/runs on your own server over SSH, not in the sandbox/)).toBeInTheDocument();
  expect(screen.getByText(/run a command on your live server/)).toBeInTheDocument();
});

describe('a plan or a finished step, sent back or changed', () => {
  const plan = {
    id: 'a-20', tool: 'propose_workflow',
    arguments: {
      name: 'Build the site', scope: 'Only files in this project.', max_changed_lines: 0,
      phases: [
        { name: 'Plan', instructions: 'Write the site plan.', gate: 'none', command: '', checks: [], look: false },
        { name: 'Build', instructions: 'Build the pages.', gate: 'approval', command: '', checks: [], look: false },
        { name: 'Report', instructions: 'Say what was built.', gate: 'none', command: '', checks: [], look: false },
      ],
    },
  };

  it('asks what should change before a plan is sent back, and sends the reason', async () => {
    const user = userEvent.setup();
    const onAnswer = vi.fn();
    render(<ApprovalCard agentName="MacKenzie" approval={plan} onAnswer={onAnswer} />);

    await user.click(screen.getByRole('button', { name: 'Deny' }));

    expect(onAnswer).not.toHaveBeenCalled();

    await user.type(screen.getByRole('textbox', { name: 'Why not' }), 'One phase is enough.');
    await user.click(screen.getByRole('button', { name: 'Send back' }));

    expect(onAnswer).toHaveBeenCalledWith(plan, false, false, { reason: 'One phase is enough.' });
  });

  it('sends a plain no when no reason is written', async () => {
    const user = userEvent.setup();
    const onAnswer = vi.fn();
    render(<ApprovalCard agentName="MacKenzie" approval={{ id: 'a-21', tool: 'complete_phase', arguments: { phase: 'Build', summary: 'Built.' } }} onAnswer={onAnswer} />);

    await user.click(screen.getByRole('button', { name: 'Deny' }));
    await user.click(screen.getByRole('button', { name: 'Send back' }));

    expect(onAnswer).toHaveBeenCalledWith(expect.objectContaining({ id: 'a-21' }), false);
  });

  it('changes the phases of a plan as it is approved: a review stop, new words, one taken out', async () => {
    const user = userEvent.setup();
    const onAnswer = vi.fn();
    render(<ApprovalCard agentName="MacKenzie" approval={plan} onAnswer={onAnswer} />);

    const phases = within(screen.getByRole('list', { name: 'Phases' })).getAllByRole('listitem');

    expect(within(phases[1]).getByRole('checkbox', { name: 'Stop here for my review' })).toBeChecked();
    expect(within(phases[0]).getByRole('checkbox', { name: 'Stop here for my review' })).not.toBeChecked();

    await user.click(within(phases[0]).getByRole('checkbox', { name: 'Stop here for my review' }));

    expect(phases[0]).toHaveTextContent('Then waits for your approval');

    await user.click(within(phases[1]).getByRole('button', { name: 'Edit' }));
    await user.clear(screen.getByRole('textbox', { name: 'Instructions of phase 2' }));
    await user.type(screen.getByRole('textbox', { name: 'Instructions of phase 2' }), 'Build the pages, with a header.');
    await user.click(within(phases[1]).getByRole('button', { name: 'Done' }));
    await user.click(screen.getByRole('button', { name: 'Remove phase 3' }));
    await user.click(screen.getByRole('button', { name: 'Approve with my changes' }));

    expect(onAnswer).toHaveBeenCalledWith(plan, true, false, { edits: [
      { index: 0, review: true }, { index: 1, instructions: 'Build the pages, with a header.' }, { index: 2, remove: true },
    ] });
  });

  it('approves a plan as it was proposed when nothing really changed', async () => {
    const user = userEvent.setup();
    const onAnswer = vi.fn();
    render(<ApprovalCard agentName="MacKenzie" approval={plan} onAnswer={onAnswer} />);

    const first = within(screen.getByRole('list', { name: 'Phases' })).getAllByRole('listitem')[0];

    await user.click(within(first).getByRole('checkbox', { name: 'Stop here for my review' }));
    await user.click(within(first).getByRole('checkbox', { name: 'Stop here for my review' }));  // on and off again
    await user.click(screen.getByRole('button', { name: 'Approve' }));

    expect(onAnswer).toHaveBeenCalledWith(plan, true);
  });

  it('offers the changes to look at from a finished step, when it is in a project', async () => {
    const user = userEvent.setup();
    const onReview = vi.fn();
    render(<ApprovalCard agentName="MacKenzie" approval={{ id: 'a-22', tool: 'complete_phase', arguments: { phase: 'Build', summary: 'Built.' } }} onAnswer={vi.fn()} onReview={onReview} />);

    await user.click(screen.getByRole('button', { name: 'Review the changes' }));

    expect(onReview).toHaveBeenCalledTimes(1);
  });
});
