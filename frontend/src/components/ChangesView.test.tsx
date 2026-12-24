import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import ChangesView from './ChangesView';
import { useChanges } from '../changes';
import * as api from '../api';
import type { JobFile, ProjectJob } from '../api';

vi.mock('../api', async importOriginal => ({
  ...(await importOriginal<typeof import('../api')>()),
  getProjectJobs: vi.fn(),
  acceptJobFiles: vi.fn(),
  rejectJobFiles: vi.fn(),
  undoProjectJob: vi.fn(),
}));

function file(path: string, change: Partial<JobFile> = {}): JobFile {
  return { path, state: 'changed', added: 2, removed: 1, text: true, accepted: false, changed_since: false, locked_by: null, ...change };
}

function job(id: string, goal: string, files: JobFile[], change: Partial<ProjectJob> = {}): ProjectJob {
  const waiting = files.filter(found => found.state !== 'put back' && !found.accepted).length;

  return { id, agent_id: '1', agent: 'Atlas', goal, status: 'finished', working: false, started_at: '2026-12-24T09:00:00+00:00', files, waiting, ...change };
}

const port = job('j-2', 'Move to port 9000', [file('src/app.py'), file('src/routes.py', { state: 'added', added: 12, removed: 0 }), file('src/old.py', { state: 'deleted', added: 0, removed: 4 })]);
const readme = job('j-1', 'Write the readme', [file('README.md', { accepted: true }), file('logo.bin', { text: false, added: null, removed: null, locked_by: 'logo.bin' })]);
const shown = vi.fn();

function View({ open = null }: { open?: { jobId: string; path: string } | null }) {
  const changes = useChanges('p-1', true);

  return <ChangesView changes={changes} shown={open} onShow={shown} />;
}

function card(name: string) {
  return within(screen.getByRole('group', { name }));
}

// A job's card, once the list has been read
async function loaded(name: string) {
  return within(await screen.findByRole('group', { name }));
}

beforeEach(() => {
  shown.mockReset();
  vi.mocked(api.getProjectJobs).mockReset().mockResolvedValue([port, readme]);
  vi.mocked(api.acceptJobFiles).mockReset();
  vi.mocked(api.rejectJobFiles).mockReset();
  vi.mocked(api.undoProjectJob).mockReset();
  vi.spyOn(window, 'confirm').mockReturnValue(true);
});

describe('what agents changed in a project', () => {
  it('lists each job with its files, how each stands and how many still wait', async () => {
    render(<View />);

    await screen.findByRole('group', { name: 'Atlas: Move to port 9000' });

    const first = card('Atlas: Move to port 9000');

    expect(first.getByText('Atlas, 3 files to review')).toBeInTheDocument();
    expect(first.getByRole('button', { name: 'Show src/app.py, changed' })).toHaveTextContent('Mapp.pysrc');
    expect(first.getByRole('button', { name: 'Show src/routes.py, added' })).toHaveTextContent('A');
    expect(first.getByRole('button', { name: 'Show src/old.py, deleted' })).toHaveTextContent('D');
    expect(first.getByText('+12')).toBeInTheDocument();
    expect(card('Atlas: Write the readme').getByText('Atlas, 1 file to review')).toBeInTheDocument();
  });

  it('says so when no agent has changed anything', async () => {
    vi.mocked(api.getProjectJobs).mockResolvedValue([]);
    render(<View />);

    expect(await screen.findByText('No agent has changed anything in this project yet.')).toBeInTheDocument();
  });

  it('opens a file side by side when its row is pressed, and marks the one that is open', async () => {
    const user = userEvent.setup();
    render(<View open={{ jobId: 'j-2', path: 'src/routes.py' }} />);

    await user.click(await screen.findByRole('button', { name: 'Show src/app.py, changed' }));

    expect(shown).toHaveBeenCalledWith('j-2', 'src/app.py');
    expect(screen.getByRole('button', { name: 'Show src/routes.py, added' }).closest('li')).toHaveClass('active');
  });

  it('accepts one file, and the count goes down', async () => {
    const user = userEvent.setup();
    vi.mocked(api.acceptJobFiles).mockResolvedValue(job('j-2', port.goal, [file('src/app.py', { accepted: true }), port.files[1], port.files[2]]));
    render(<View />);

    await user.click(await screen.findByRole('button', { name: 'Accept src/app.py' }));

    expect(api.acceptJobFiles).toHaveBeenCalledWith('p-1', 'j-2', ['src/app.py']);
    expect(await card('Atlas: Move to port 9000').findByText('Atlas, 2 files to review')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Accept src/app.py' })).toBeDisabled();
  });

  it('accepts every file of a job that still waits, with one button', async () => {
    const user = userEvent.setup();
    vi.mocked(api.acceptJobFiles).mockResolvedValue(job('j-2', port.goal, port.files.map(found => ({ ...found, accepted: true }))));
    render(<View />);

    await user.click((await loaded('Atlas: Move to port 9000')).getByRole('button', { name: 'Accept every file of this job' }));

    expect(api.acceptJobFiles).toHaveBeenCalledWith('p-1', 'j-2', ['src/app.py', 'src/routes.py', 'src/old.py']);
    expect(await card('Atlas: Move to port 9000').findByText('Atlas, all reviewed')).toBeInTheDocument();
  });

  it('puts one file back, and shows it as put back', async () => {
    const user = userEvent.setup();
    vi.mocked(api.rejectJobFiles).mockResolvedValue(job('j-2', port.goal, [file('src/app.py', { state: 'put back', added: 0, removed: 0 }), port.files[1], port.files[2]]));
    render(<View />);

    await user.click(await screen.findByRole('button', { name: 'Put back src/app.py' }));

    expect(api.rejectJobFiles).toHaveBeenCalledWith('p-1', 'j-2', ['src/app.py']);
    expect(await card('Atlas: Move to port 9000').findByRole('button', { name: 'Show src/app.py, put back as it was' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Put back src/app.py' })).toBeDisabled();
  });

  it('never offers to put back a file that is locked', async () => {
    render(<View />);

    expect(await screen.findByRole('button', { name: 'Put back logo.bin' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Put back README.md' })).toBeEnabled();
  });

  it('undoes a whole job only after a yes', async () => {
    const user = userEvent.setup();
    vi.mocked(window.confirm).mockReturnValueOnce(false);
    vi.mocked(api.undoProjectJob).mockResolvedValue(job('j-2', port.goal, port.files.map(found => ({ ...found, state: 'put back' as const }))));
    render(<View />);

    await user.click((await loaded('Atlas: Move to port 9000')).getByRole('button', { name: 'Undo this job' }));

    expect(api.undoProjectJob).not.toHaveBeenCalled();

    await user.click(card('Atlas: Move to port 9000').getByRole('button', { name: 'Undo this job' }));

    expect(api.undoProjectJob).toHaveBeenCalledWith('p-1', 'j-2');
    expect(await card('Atlas: Move to port 9000').findByText('Atlas, all reviewed')).toBeInTheDocument();
    expect(card('Atlas: Move to port 9000').getByRole('button', { name: 'Undo this job' })).toBeDisabled();
  });

  it('will not undo a job that is still working', async () => {
    vi.mocked(api.getProjectJobs).mockResolvedValue([job('j-3', 'Still at it', [file('src/app.py')], { status: 'running', working: true })]);
    render(<View />);

    expect((await loaded('Atlas: Still at it')).getByText('Atlas, working')).toBeInTheDocument();
    expect(card('Atlas: Still at it').getByRole('button', { name: 'Undo this job' })).toBeDisabled();
  });

  it('says why when something could not be done', async () => {
    const user = userEvent.setup();
    vi.mocked(api.rejectJobFiles).mockRejectedValue(new Error('That job did not change src/app.py.'));
    render(<View />);

    await user.click(await screen.findByRole('button', { name: 'Put back src/app.py' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('That job did not change src/app.py.');
  });
});
