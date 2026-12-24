import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import ChangesView from './ChangesView';
import { following, queue, useChanges } from '../changes';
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

async function history(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole('button', { name: 'History' }));
}

beforeEach(() => {
  shown.mockReset();
  vi.mocked(api.getProjectJobs).mockReset().mockResolvedValue([port, readme]);
  vi.mocked(api.acceptJobFiles).mockReset();
  vi.mocked(api.rejectJobFiles).mockReset();
  vi.mocked(api.undoProjectJob).mockReset();
  vi.spyOn(window, 'confirm').mockReturnValue(true);
});

describe('working through what agents changed', () => {
  it('shows only what still waits, from the job that finished first', async () => {
    render(<View />);

    await loaded('Atlas: Write the readme');

    const cards = screen.getAllByRole('group', { name: /^Atlas: / }).map(found => found.getAttribute('aria-label'));

    expect(cards).toEqual(['Atlas: Write the readme', 'Atlas: Move to port 9000']);
    expect(screen.getByRole('button', { name: 'To review (4)' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.queryByRole('button', { name: 'Show README.md, changed' })).not.toBeInTheDocument();  // accepted already
    expect(screen.getByRole('button', { name: 'Show logo.bin, changed' })).toBeInTheDocument();
  });

  it('starts at the first file that waits when Review next is pressed', async () => {
    const user = userEvent.setup();
    render(<View />);

    await user.click(await screen.findByRole('button', { name: 'Review next' }));

    expect(shown).toHaveBeenCalledWith('j-1', 'logo.bin');
  });

  it('takes a file off the list once it is accepted', async () => {
    const user = userEvent.setup();
    vi.mocked(api.acceptJobFiles).mockResolvedValue(job('j-2', port.goal, [file('src/app.py', { accepted: true }), port.files[1], port.files[2]]));
    render(<View />);

    await user.click(await screen.findByRole('button', { name: 'Accept src/app.py' }));

    expect(api.acceptJobFiles).toHaveBeenCalledWith('p-1', 'j-2', ['src/app.py']);
    expect(await screen.findByRole('button', { name: 'To review (3)' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Accept src/app.py' })).not.toBeInTheDocument();
    expect(card('Atlas: Move to port 9000').getByText('Atlas, 2 files to review')).toBeInTheDocument();
  });

  it('takes a file off the list once it is put back', async () => {
    const user = userEvent.setup();
    vi.mocked(api.rejectJobFiles).mockResolvedValue(job('j-2', port.goal, [file('src/app.py', { state: 'put back', added: 0, removed: 0 }), port.files[1], port.files[2]]));
    render(<View />);

    await user.click(await screen.findByRole('button', { name: 'Put back src/app.py' }));

    expect(api.rejectJobFiles).toHaveBeenCalledWith('p-1', 'j-2', ['src/app.py']);
    expect(await screen.findByRole('button', { name: 'To review (3)' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Put back src/app.py' })).not.toBeInTheDocument();
  });

  it('accepts everything that waits, job after job, only after a yes', async () => {
    const user = userEvent.setup();
    vi.mocked(window.confirm).mockReturnValueOnce(false);
    vi.mocked(api.acceptJobFiles).mockImplementation(async (_, jobId) => (jobId === 'j-1'
      ? job('j-1', readme.goal, readme.files.map(found => ({ ...found, accepted: true })))
      : job('j-2', port.goal, port.files.map(found => ({ ...found, accepted: true })))));
    render(<View />);

    await user.click(await screen.findByRole('button', { name: 'Accept all' }));

    expect(api.acceptJobFiles).not.toHaveBeenCalled();

    await user.click(screen.getByRole('button', { name: 'Accept all' }));

    expect(await screen.findByText('Nothing to review. When an agent finishes a job, what it changed shows here.')).toBeInTheDocument();
    expect(vi.mocked(api.acceptJobFiles).mock.calls).toEqual([['p-1', 'j-1', ['logo.bin']], ['p-1', 'j-2', ['src/app.py', 'src/routes.py', 'src/old.py']]]);
    expect(screen.getByRole('button', { name: 'To review' })).toBeInTheDocument();
  });

  it('leaves a job that is still working out of the list, and says it is coming', async () => {
    vi.mocked(api.getProjectJobs).mockResolvedValue([job('j-3', 'Still at it', [file('src/app.py'), file('src/new.py')], { status: 'running', working: true }), readme]);
    render(<View />);

    expect(await screen.findByRole('status')).toHaveTextContent('Atlas is still working: 2 files changed so far. It joins this list when the job stops.');
    expect(screen.getByRole('button', { name: 'To review (1)' })).toBeInTheDocument();
    expect(screen.queryByRole('group', { name: 'Atlas: Still at it' })).not.toBeInTheDocument();
  });

  it('says why when something could not be done', async () => {
    const user = userEvent.setup();
    vi.mocked(api.rejectJobFiles).mockRejectedValue(new Error('That job did not change src/app.py.'));
    render(<View />);

    await user.click(await screen.findByRole('button', { name: 'Put back src/app.py' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('That job did not change src/app.py.');
  });
});

describe('the history of what agents changed', () => {
  it('lists every job, newest first, with its files and how each stands', async () => {
    const user = userEvent.setup();
    render(<View />);
    await history(user);

    const first = card('Atlas: Move to port 9000');

    expect(screen.getAllByRole('group', { name: /^Atlas: / })[0]).toHaveAttribute('aria-label', 'Atlas: Move to port 9000');
    expect(first.getByText('Atlas, 3 files to review')).toBeInTheDocument();
    expect(first.getByRole('button', { name: 'Show src/app.py, changed' })).toHaveTextContent('Mapp.pysrc');
    expect(first.getByRole('button', { name: 'Show src/routes.py, added' })).toHaveTextContent('A');
    expect(first.getByRole('button', { name: 'Show src/old.py, deleted' })).toHaveTextContent('D');
    expect(first.getByText('+12')).toBeInTheDocument();
    expect(card('Atlas: Write the readme').getByRole('button', { name: 'Accept README.md' })).toHaveAttribute('aria-pressed', 'true');
  });

  it('says so when no agent has changed anything', async () => {
    const user = userEvent.setup();
    vi.mocked(api.getProjectJobs).mockResolvedValue([]);
    render(<View />);
    await history(user);

    expect(screen.getByText('No agent has changed anything in this project yet.')).toBeInTheDocument();
  });

  it('opens a file side by side when its row is pressed, and marks the one that is open', async () => {
    const user = userEvent.setup();
    render(<View open={{ jobId: 'j-2', path: 'src/routes.py' }} />);
    await history(user);

    await user.click(screen.getByRole('button', { name: 'Show src/app.py, changed' }));

    expect(shown).toHaveBeenCalledWith('j-2', 'src/app.py');
    expect(screen.getByRole('button', { name: 'Show src/routes.py, added' }).closest('li')).toHaveClass('active');
  });

  it('keeps a file that was put back in the list, marked as put back', async () => {
    const user = userEvent.setup();
    vi.mocked(api.rejectJobFiles).mockResolvedValue(job('j-2', port.goal, [file('src/app.py', { state: 'put back', added: 0, removed: 0 }), port.files[1], port.files[2]]));
    render(<View />);
    await history(user);

    await user.click(screen.getByRole('button', { name: 'Put back src/app.py' }));

    expect(await screen.findByRole('button', { name: 'Show src/app.py, put back as it was' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Put back src/app.py' })).toBeDisabled();
  });

  it('never offers to put back a file that is locked', async () => {
    const user = userEvent.setup();
    render(<View />);
    await history(user);

    expect(screen.getByRole('button', { name: 'Put back logo.bin' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Put back README.md' })).toBeEnabled();
  });

  it('undoes a whole job only after a yes', async () => {
    const user = userEvent.setup();
    vi.mocked(window.confirm).mockReturnValueOnce(false);
    vi.mocked(api.undoProjectJob).mockResolvedValue(job('j-2', port.goal, port.files.map(found => ({ ...found, state: 'put back' as const }))));
    render(<View />);
    await history(user);

    await user.click(card('Atlas: Move to port 9000').getByRole('button', { name: 'Undo this job' }));

    expect(api.undoProjectJob).not.toHaveBeenCalled();

    await user.click(card('Atlas: Move to port 9000').getByRole('button', { name: 'Undo this job' }));

    expect(api.undoProjectJob).toHaveBeenCalledWith('p-1', 'j-2');
    expect(await card('Atlas: Move to port 9000').findByText('Atlas, all reviewed')).toBeInTheDocument();
    expect(card('Atlas: Move to port 9000').getByRole('button', { name: 'Undo this job' })).toBeDisabled();
  });

  it('will not undo or accept a job that is still working', async () => {
    const user = userEvent.setup();
    vi.mocked(api.getProjectJobs).mockResolvedValue([job('j-3', 'Still at it', [file('src/app.py')], { status: 'running', working: true })]);
    render(<View />);
    await history(user);

    expect((await loaded('Atlas: Still at it')).getByText('Atlas, working')).toBeInTheDocument();
    expect(card('Atlas: Still at it').getByRole('button', { name: 'Undo this job' })).toBeDisabled();
    expect(card('Atlas: Still at it').getByRole('button', { name: 'Accept every file of this job' })).toBeDisabled();
  });
});

describe('the order things are reviewed in', () => {
  const working = job('j-3', 'Still at it', [file('src/late.py')], { status: 'running', working: true });

  it('is the job that finished first, file by file, and never a job still working', () => {
    expect(queue([working, port, readme])).toEqual([
      { jobId: 'j-1', path: 'logo.bin' }, { jobId: 'j-2', path: 'src/app.py' }, { jobId: 'j-2', path: 'src/routes.py' }, { jobId: 'j-2', path: 'src/old.py' },
    ]);
  });

  it('goes on to the next one, round to the first again, and stops when no other waits', () => {
    expect(following([port, readme], { jobId: 'j-2', path: 'src/app.py' })).toEqual({ jobId: 'j-2', path: 'src/routes.py' });
    expect(following([port, readme], { jobId: 'j-2', path: 'src/old.py' })).toEqual({ jobId: 'j-1', path: 'logo.bin' });
    expect(following([port, readme], { jobId: 'j-1', path: 'README.md' })).toEqual({ jobId: 'j-1', path: 'logo.bin' });  // settled already, so from the top
    expect(following([readme], { jobId: 'j-1', path: 'logo.bin' })).toBeNull();
  });
});

describe('tests and comments beside the review', () => {
  const run = vi.fn();
  const unit = { key: 'Python tests:backend', name: 'Python tests', folder: 'backend', command: 'python -m pytest -q', needs: [], ready: true, state: 'failed' as const, code: 1, terminal: 't-7', covers_now: true };
  const note = { id: 'n-1', path: 'src/app.py', line: 2, end_line: 2, text: 'DEBUG should come from the environment.', author: 'Atlas', created_at: '2026-12-24T09:00:00+00:00' };

  function Whole({ onReviewMine }: { onReviewMine?: (() => void) | null }) {
    const changes = useChanges('p-1', true);

    return (
      <ChangesView
        changes={changes} shown={null} onShow={shown} onTerminal={shown} onNote={found => shown('note', found.path)} onReviewMine={onReviewMine}
        tests={{ tests: [unit], error: '', busy: false, run }} notes={{ notes: [note], resolve: run }}
      />
    );
  }

  beforeEach(() => run.mockReset());

  it('shows how the tests last ended, opens what they printed and runs them again', async () => {
    const user = userEvent.setup();
    render(<Whole />);

    const strip = within(await screen.findByRole('group', { name: 'Tests' }));

    expect(strip.getByText('Python tests (backend)')).toBeInTheDocument();

    await user.click(strip.getByRole('button', { name: 'Failed (code 1), on the files as they are now' }));

    expect(shown).toHaveBeenCalledWith('t-7');

    await user.click(strip.getByRole('button', { name: 'Run Python tests (backend)' }));

    expect(run).toHaveBeenCalledWith('Python tests:backend');
  });

  it('lists the comments agents left, goes to one and resolves it', async () => {
    const user = userEvent.setup();
    render(<Whole onReviewMine={null} />);

    const mine = within(await screen.findByRole('group', { name: 'Your code' }));

    expect(mine.getByText('Your code: 1 comment')).toBeInTheDocument();
    expect(mine.getByRole('button', { name: 'Ask for a review of my changes' })).toBeDisabled();  // no agent is in the project

    await user.click(mine.getByText('DEBUG should come from the environment.'));

    expect(shown).toHaveBeenCalledWith('note', 'src/app.py');

    await user.click(mine.getByRole('button', { name: 'Resolve the comment on src/app.py, line 2' }));

    expect(run).toHaveBeenCalledWith('n-1');
  });

  it('asks an agent to review the owner\'s own changes', async () => {
    const user = userEvent.setup();
    const review = vi.fn();
    render(<Whole onReviewMine={review} />);

    await user.click(await screen.findByRole('button', { name: 'Ask for a review of my changes' }));

    expect(review).toHaveBeenCalledTimes(1);
  });
});
