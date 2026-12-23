import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import ActivityLine, { WorkList, WorkSummary, costText, phraseFor, plainTool } from './ActivityLine';
import type { RunCost, WorkLog } from '../api';

function cost(changes: Partial<RunCost> = {}): RunCost {
  return { dollars: 0.04, estimate: 0.03, high: 0.05, basis: '3 earlier jobs', over: false, price_is_a_guess: false, ...changes };
}

const worked: WorkLog = {
  seconds: 75, steps: 2,
  events: [{ kind: 'tool', tool: 'read_file', detail: 'a.txt', status: 'ok', note: null, seconds: 1 }],
};

describe('costText', () => {
  it('puts the cost next to the estimate', () => {
    expect(costText(cost())).toBe('cost $0.04 · estimate $0.03');
  });

  it('says when a run went over its high estimate', () => {
    expect(costText(cost({ dollars: 0.12, over: true }))).toBe('cost $0.12 · over the $0.05 estimate');
  });

  it('says when the price is a guess, and copes with no estimate', () => {
    expect(costText(cost({ price_is_a_guess: true, estimate: null, high: null }))).toBe('cost $0.04 (price is a guess)');
  });

  it('names the images and web searches that are part of the cost', () => {
    expect(costText(cost({ dollars: 0.16, extras: { image: 0.1, search: 0.02 } }))).toBe('cost $0.16 (images $0.10, web searches $0.02) · estimate $0.03');
    expect(costText(cost({ extras: { image: 0 } }))).toBe('cost $0.04 · estimate $0.03');
    expect(costText(cost({ dollars: 0.5, extras: { helpers: 0.3 } }))).toBe('cost $0.50 (helper agents $0.30) · estimate $0.03');
  });

  it('shows nothing when the model reported no token counts', () => {
    expect(costText(cost({ dollars: null }))).toBeNull();
    expect(costText(null)).toBeNull();
    expect(costText(undefined)).toBeNull();
  });
});

describe('WorkSummary', () => {
  it('adds the cost to the line that sums up the work', () => {
    render(<WorkSummary log={{ ...worked, cost: cost() }} />);

    expect(screen.getByText(/Worked for .* · cost \$0\.04 · estimate \$0\.03/)).toBeInTheDocument();
  });

  it('reads as before when there is no cost', () => {
    const { container } = render(<WorkSummary log={worked} />);

    expect(container.querySelector('summary')?.textContent).not.toContain('cost');
  });

  it('shows the cost of a reply that used no tools', () => {
    render(<WorkSummary log={{ seconds: 2, steps: 0, events: [], cost: cost() }} />);

    expect(screen.getByText('Cost $0.04 · estimate $0.03')).toBeInTheDocument();
  });

  it('shows nothing for a reply with no tools and no cost', () => {
    const { container } = render(<WorkSummary log={{ seconds: 2, steps: 0, events: [] }} />);

    expect(container).toBeEmptyDOMElement();
  });
});

describe('WorkList', () => {
  it('names delegation and team work in plain words', () => {
    render(<WorkList events={[
      { kind: 'tool', tool: 'recruit_helper', detail: 'reviewer', status: 'ok', note: null, seconds: 4 },
      { kind: 'tool', tool: 'assign_part', detail: 'build-calc', status: 'ok', note: null, seconds: 9 },
      { kind: 'tool', tool: 'order_pizza', detail: null, status: 'ok', note: null, seconds: 1 },
    ]} />);

    expect(screen.getByText('Delegated to')).toBeInTheDocument();
    expect(screen.getByText('Assigned')).toBeInTheDocument();
    expect(screen.getByText('Order pizza')).toBeInTheDocument();
    expect(screen.queryByText(/_/)).not.toBeInTheDocument();
  });

  it('turns a tool name into words', () => {
    expect(plainTool('recruit_helper')).toBe('recruit helper');
  });
});

describe('what the run line says', () => {
    const base = { steps: 0, tool: null, detail: null, seconds: 52 };

    it('says what is being decided, never just that it is thinking', () => {
        const ran = { kind: 'tool' as const, tool: 'run_command', detail: 'npm test', status: 'ok' as const, note: null, seconds: 3 };
        const workflow = { name: 'Ship', phase: 1, phases: 3, finished: false, current: 'Build', names: ['Plan', 'Build', 'Report'], max_changed_lines: null };

        expect(phraseFor({ ...base, asked: 4 })).toBe('Reading the request and deciding where to start');
        expect(phraseFor({ ...base, steps: 1, asked: 4, events: [ran] })).toBe('Deciding what to do next (just ran npm test)');
        expect(phraseFor({ ...base, steps: 1, asked: 4, events: [{ ...ran, status: 'failed' }] })).toBe('Working out why that failed (ran npm test)');
        expect(phraseFor({ ...base, steps: 1, asked: 4, events: [ran], workflow })).toBe('Build: deciding what to do next (just ran npm test)');
    });

    it('times the step in hand apart from the whole job, and shows what the command is', () => {
        render(<ActivityLine activity={{ ...base, steps: 3, tool: 'run_command', detail: 'npm test', seconds: 252, step_seconds: 9 }} onStop={vi.fn()} />);

        expect(screen.getByText('Running a command…')).toBeInTheDocument();
        expect(screen.getByText('npm test')).toBeInTheDocument();
        expect(screen.getByTitle('This step, then the whole job')).toHaveTextContent('9s · 4m 12s in all');
    });

    it('draws what the agent said without raw marks, and names the files a command made', () => {
        const events = [
            { kind: 'say' as const, text: '## Plan\n**Next:** run `npm test` and fix *anything* that fa' },
            { kind: 'tool' as const, tool: 'run_command', detail: 'npm run build', status: 'ok' as const, note: null, seconds: 4, files: { made: 'dist/index.html', changed: 'package.json' } },
        ];
        const { container } = render(<WorkList events={events} />);

        expect(container.querySelector('.workSay')?.textContent).toBe('Plan Next: run npm test and fix anything that fa');
        expect(container.querySelector('.workSay strong')?.textContent).toBe('Next:');
        expect(container.querySelector('.workSay code')?.textContent).toBe('npm test');
        expect(screen.getByText('Made dist/index.html · changed package.json')).toBeInTheDocument();
    });

    it('says it is the model being waited for once it has been slow to answer', () => {
        expect(phraseFor({ ...base, asked: 52 })).toBe('Waiting for the model, which has not answered for 52s');
    });

    it('says a failed request is being tried again, why, and when', () => {
        const waiting = { reason: 'The model provider is having problems (error 503).', attempt: 2, of: 3, retry_in: 14 };

        expect(phraseFor({ ...base, waiting })).toBe('The model did not answer. Trying again in 14s (try 2 of 3): The model provider is having problems (error 503).');
    });

    it('names the tool in use', () => {
        expect(phraseFor({ ...base, tool: 'my_new_tool' })).toBe('Using my new tool');
    });
});

describe('a command that ran but did not end with 0', () => {
  it('is shown plainly with its exit code, not as a failure', () => {
    const events = [{ kind: 'tool' as const, tool: 'run_command', detail: 'grep -c fastapi requirements.txt', status: 'exited' as const, note: 'exit 1', seconds: 0.5 }];
    const { container } = render(<WorkList events={events} />);

    expect(screen.getByText('exit 1')).toBeInTheDocument();
    expect(container.querySelector('.workItem')).toHaveClass('exited');
    expect(container.querySelector('.workItem')).not.toHaveClass('failed');
    expect(screen.getByTitle('Ran, and ended with an exit code other than 0')).toBeInTheDocument();
  });
});
