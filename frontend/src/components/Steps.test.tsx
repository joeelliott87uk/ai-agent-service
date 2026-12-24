import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import AgentCommands from './AgentCommands';
import StepsView from './StepsView';
import * as api from '../api';
import type { JobStep, ProjectJob } from '../api';

vi.mock('../api', async importOriginal => ({ ...(await importOriginal<typeof import('../api')>()), getJobSteps: vi.fn() }));

const job: ProjectJob = { id: 'j-1', agent_id: '1', agent: 'Atlas', goal: 'Move to port 9000', status: 'finished', working: false, started_at: '2026-12-24T09:00:00+00:00', files: [], waiting: 0 };
const steps: JobStep[] = [
  { kind: 'say', seq: 1, text: 'I will read it first.' },
  { kind: 'tool', seq: 1, id: 'a', tool: 'read_file', detail: 'src/app.py', arguments: { path: 'src/app.py' }, result: 'PORT = 8000', cut: false, status: 'ok', note: null },
  { kind: 'tool', seq: 3, id: 'b', tool: 'run_command', detail: 'pytest -q', arguments: { command: 'pytest -q' }, result: 'Exit code 1.\n1 failed', cut: false, status: 'exited', note: 'exit 1' },
  { kind: 'tool', seq: 3, id: 'c', tool: 'deploy_site', detail: null, arguments: { command: 'npm run build', where: { host: 'example' } }, result: null, cut: false, status: 'running', note: 'still running' },
];

beforeEach(() => {
  vi.mocked(api.getJobSteps).mockReset().mockResolvedValue(steps);
});

describe('every step of a job', () => {
  it('lists what the agent said and did, and opens a step to show what it was given and what came back', async () => {
    const user = userEvent.setup();
    render(<StepsView projectId="p-1" job={job} />);

    expect(await screen.findByText('I will read it first.')).toBeInTheDocument();
    expect(api.getJobSteps).toHaveBeenCalledWith('p-1', 'j-1');
    expect(screen.queryByText('PORT = 8000')).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Step 2: Read src/app.py' }));

    expect(screen.getByText('PORT = 8000')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Step 3: Ran pytest -q, exit 1' }));

    expect(screen.getByText(/1 failed/)).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Step 4: Deploy site, still running' }));  // a tool with no wording of its own still reads as words

    expect(screen.getByText('Nothing yet: it is still running.')).toBeInTheDocument();
    expect(screen.getByText(/"host": "example"/)).toBeInTheDocument();  // what it was given, whole
  });

  it('says so when nothing of the job was saved', async () => {
    vi.mocked(api.getJobSteps).mockResolvedValue([]);
    render(<StepsView projectId="p-1" job={job} />);

    expect(await screen.findByText('Nothing of this job was saved to show.')).toBeInTheDocument();
  });
});

describe('the commands an agent runs', () => {
  it('shows each command with what it printed, whatever tool ran it, and nothing else', async () => {
    render(<AgentCommands projectId="p-1" job={job} />);

    const log = await screen.findByRole('log', { name: 'Commands Atlas ran' });

    expect(await screen.findByText('pytest -q')).toBeInTheDocument();
    expect(screen.getByText('npm run build')).toBeInTheDocument();
    expect(log).toHaveTextContent('exit 1');
    expect(log).toHaveTextContent('1 failed');
    expect(log).not.toHaveTextContent('PORT = 8000');  // a file it read is not a command
  });

  it('says so while an agent has run nothing yet', async () => {
    vi.mocked(api.getJobSteps).mockResolvedValue([steps[1]]);
    render(<AgentCommands projectId="p-1" job={{ ...job, status: 'running', working: true }} />);

    expect(await screen.findByText('Atlas has not run a command yet.')).toBeInTheDocument();
  });
});
