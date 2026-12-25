import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import GitView from './components/GitView';
import CloneModal from './components/CloneModal';
import * as api from './api';
import type { Project } from './api';

vi.mock('./api', async importOriginal => ({
  ...(await importOriginal<typeof import('./api')>()),
  getGit: vi.fn(), getGitBranches: vi.fn(), getGitHistory: vi.fn(), getPullRequests: vi.fn(), gitCommit: vi.fn(), gitDiscard: vi.fn(), gitDo: vi.fn(), gitMerge: vi.fn(), gitSettle: vi.fn(), gitStage: vi.fn(), gitSwitch: vi.fn(), gitUnstage: vi.fn(), mergePullRequest: vi.fn(), openPullRequest: vi.fn(), searchProject: vi.fn(), replaceInProject: vi.fn(),
  getGitHub: vi.fn(), signInGitHub: vi.fn(), signOutGitHub: vi.fn(), getRepositories: vi.fn(), getProjectRemote: vi.fn(), publishProject: vi.fn(), cloneRepository: vi.fn(), getStacks: vi.fn(),
}));

const out = { host: 'github', title: 'GitHub', installed: true, signed_in: false, login: '', install: 'winget install --id GitHub.cli' };
const signedIn = { ...out, signed_in: true, login: 'joe' };
const project = { id: 'p-1', name: 'heather training', path: 'C:/work/heather', agents: [] } as unknown as Project;
const opened = vi.fn();
const repo = { is_repository: true, branch: 'feature/port', upstream: 'origin/feature/port', ahead: 2, behind: 1, has_remote: true, default_branch: 'main', staged: [{ path: 'src/app.py', state: 'changed' }], changed: [{ path: 'notes.md', state: 'new' }, { path: 'old.txt', state: 'deleted' }], conflicts: [], merging: false };
const onGitHub = { is_repository: true, remote: 'https://github.com/joe/site.git', name: 'joe/site', address: 'https://github.com/joe/site' };

beforeEach(() => {
  vi.mocked(api.getGitHub).mockReset().mockResolvedValue(out);
  vi.mocked(api.signInGitHub).mockReset().mockResolvedValue({ code: 'AB12-CD34', address: 'https://github.com/login/device' });
  vi.mocked(api.signOutGitHub).mockReset().mockResolvedValue(out);
  vi.mocked(api.getProjectRemote).mockReset().mockResolvedValue({ is_repository: false, remote: '', name: '' });
  vi.mocked(api.publishProject).mockReset().mockResolvedValue({ is_repository: true, remote: 'https://github.com/joe/heather-training.git', name: 'joe/heather-training', address: 'https://github.com/joe/heather-training', private: true, kept_out: ['.env'] });
  vi.mocked(api.getRepositories).mockReset().mockResolvedValue([{ name: 'joe/site', private: true, about: 'My site', updated: '', address: '' }, { name: 'joe/tools', private: false, about: '', updated: '', address: '' }]);
  vi.mocked(api.cloneRepository).mockReset().mockResolvedValue({ id: 'p-9', name: 'site', path: 'C:/work/site' });
  vi.mocked(api.getStacks).mockReset().mockResolvedValue({ home: 'C:/work', store: [], stacks: [] });
  vi.mocked(api.getGit).mockReset().mockResolvedValue({ is_repository: false });
  vi.mocked(api.getGitBranches).mockReset().mockResolvedValue([{ name: 'feature/port', current: true, remote: false, when: 'now', subject: 'Port' }, { name: 'main', current: false, remote: false, when: 'a day ago', subject: 'First' }]);
  vi.mocked(api.getGitHistory).mockReset().mockResolvedValue([{ id: 'abc1234abc', short: 'abc1234', who: 'Joe', when: '2 hours ago', subject: 'Listen on 9000', refs: '' }]);
  vi.mocked(api.getPullRequests).mockReset().mockResolvedValue([{ number: 7, title: 'Port', from: 'feature/port', into: 'main', address: 'https://github.com/joe/site/pull/7', draft: false, checks: 'failing', by: 'joe', review: '' }]);
  for (const call of [api.gitCommit, api.gitDiscard, api.gitDo, api.gitMerge, api.gitSettle, api.gitStage, api.gitSwitch, api.gitUnstage]) vi.mocked(call).mockReset().mockResolvedValue(repo);
  vi.mocked(api.mergePullRequest).mockReset().mockResolvedValue([]);
  vi.mocked(api.openPullRequest).mockReset().mockResolvedValue({ address: '' });
  opened.mockReset();
  vi.stubGlobal('open', opened);
});

describe('signing in to GitHub for the whole app', () => {
  it('shows a short code to approve on GitHub, and is signed in once that is done', async () => {
    const user = userEvent.setup();
    render(<GitView project={project} />);

    await user.click(await screen.findByRole('button', { name: 'Connect GitHub' }));

    expect(await screen.findByLabelText('Code to enter on GitHub')).toHaveTextContent('AB12-CD34');
    expect(screen.getByRole('button', { name: 'Publish to GitHub' })).toBeDisabled();  // not until signed in

    vi.mocked(api.getGitHub).mockResolvedValue(signedIn);  // approved on GitHub
    await user.click(screen.getByRole('button', { name: 'Copy the code and open GitHub' }));

    expect(opened).toHaveBeenCalledWith('https://github.com/login/device', '_blank', 'noopener');
    expect(await screen.findByText('joe', {}, { timeout: 4000 })).toBeInTheDocument();
    expect(screen.queryByLabelText('Code to enter on GitHub')).not.toBeInTheDocument();
    expect(api.getGitHub).toHaveBeenCalledWith(true);
  });

  it('says how to install the program the sign-in needs when it is not on this computer', async () => {
    vi.mocked(api.getGitHub).mockResolvedValue({ ...out, installed: false });
    render(<GitView project={project} />);

    expect(await screen.findByText('winget install --id GitHub.cli')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Connect GitHub' })).not.toBeInTheDocument();
  });
});

describe('putting a project on GitHub', () => {
  it('publishes it private under a name made from the project, and says what was kept out', async () => {
    const user = userEvent.setup();
    vi.mocked(api.getGitHub).mockResolvedValue(signedIn);
    render(<GitView project={project} />);

    const form = within(await screen.findByRole('form', { name: 'Publish to GitHub' }));

    expect(form.getByLabelText('Repository name')).toHaveValue('heather-training');
    expect(form.getByRole('checkbox', { name: 'Private' })).toBeChecked();

    await user.click(await form.findByRole('button', { name: 'Publish to GitHub' }));

    expect(api.publishProject).toHaveBeenCalledWith('p-1', 'heather-training', true);
    expect(await screen.findByRole('link', { name: 'joe/heather-training' })).toHaveAttribute('href', 'https://github.com/joe/heather-training');
    expect(screen.getByText(/Kept out because they hold secrets: .env/)).toBeInTheDocument();
    expect(screen.queryByRole('form', { name: 'Publish to GitHub' })).not.toBeInTheDocument();
  });

  it('says why GitHub would not make it', async () => {
    const user = userEvent.setup();
    vi.mocked(api.getGitHub).mockResolvedValue(signedIn);
    vi.mocked(api.publishProject).mockRejectedValue(new Error('GitHub would not make the repository: Name already exists on this account'));
    render(<GitView project={project} />);

    await user.click(await screen.findByRole('button', { name: 'Publish to GitHub' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('Name already exists on this account');
  });
});

describe('bringing a repository down', () => {
  it('lists your repositories, finds one by name, and opens it as a project in the folder new projects go in', async () => {
    const user = userEvent.setup();
    const onMade = vi.fn();
    vi.mocked(api.getGitHub).mockResolvedValue(signedIn);
    render(<CloneModal onMade={onMade} onClose={vi.fn()} />);

    expect(await screen.findByText('Private. My site')).toBeInTheDocument();
    expect(await screen.findByDisplayValue('C:/work')).toBeInTheDocument();

    await user.type(screen.getByLabelText('Find a repository'), 'tool');

    expect(screen.queryByText('joe/site')).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Clone joe/tools' }));

    expect(api.cloneRepository).toHaveBeenCalledWith('joe/tools', 'C:/work');
    await vi.waitFor(() => expect(onMade).toHaveBeenCalledWith('p-9'));
  });
});

describe('the Git panel', () => {
  beforeEach(() => {
    vi.mocked(api.getGitHub).mockResolvedValue(signedIn);
    vi.mocked(api.getProjectRemote).mockResolvedValue(onGitHub);
    vi.mocked(api.getGit).mockResolvedValue(repo);
  });

  it('shows the branch, what is to send and fetch, and what changed, and commits what is ready', async () => {
    const user = userEvent.setup();
    const onShow = vi.fn();
    render(<GitView project={project} onShow={onShow} />);

    expect(await screen.findByText('2 to send, 1 to fetch')).toBeInTheDocument();
    expect(screen.getByRole('combobox', { name: 'Branch' })).toHaveValue('feature/port');
    expect(within(screen.getByRole('region', { name: 'Ready to commit' })).getByText('app.py')).toBeInTheDocument();
    expect(within(screen.getByRole('region', { name: 'Changes' })).getByText('notes.md')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Commit 1 file' })).toBeDisabled();  // not without a message

    await user.click(screen.getByTitle('src/app.py: changed. Show the change'));
    expect(onShow).toHaveBeenCalledWith('src/app.py', true);

    await user.type(screen.getByRole('textbox', { name: 'Commit message' }), 'Listen on 9000');
    await user.click(screen.getByRole('button', { name: 'Commit 1 file' }));

    expect(api.gitCommit).toHaveBeenCalledWith('p-1', 'Listen on 9000');
    expect(await screen.findByText('Committed.')).toBeInTheDocument();
    await vi.waitFor(() => expect(screen.getByRole('textbox', { name: 'Commit message' })).toHaveValue(''));
  });

  it('adds and takes out files, sends and fetches, and throws changes away only on a second press', async () => {
    const user = userEvent.setup();
    render(<GitView project={project} />);

    await user.click(await screen.findByRole('button', { name: 'Add notes.md to the commit' }));
    expect(api.gitStage).toHaveBeenCalledWith('p-1', ['notes.md']);

    await user.click(screen.getByRole('button', { name: 'Take src/app.py out of the commit' }));
    expect(api.gitUnstage).toHaveBeenCalledWith('p-1', ['src/app.py']);

    await user.click(screen.getByRole('button', { name: 'Add all' }));
    expect(api.gitStage).toHaveBeenLastCalledWith('p-1', ['notes.md', 'old.txt']);

    await user.click(screen.getByRole('button', { name: 'Sync' }));
    expect(api.gitDo).toHaveBeenCalledWith('p-1', 'sync');

    await user.click(screen.getByRole('button', { name: 'Throw away the changes to notes.md' }));
    expect(api.gitDiscard).not.toHaveBeenCalled();

    await user.click(screen.getByRole('button', { name: 'Yes, throw away the changes to notes.md' }));
    expect(api.gitDiscard).toHaveBeenCalledWith('p-1', ['notes.md']);
  });

  it('says why git said no', async () => {
    const user = userEvent.setup();
    vi.mocked(api.gitDo).mockRejectedValue(new Error('Updates were rejected because the remote contains work that you do not have.'));
    render(<GitView project={project} />);

    await user.click(await screen.findByRole('button', { name: 'Push' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('the remote contains work that you do not have');
  });

  it('moves to a branch, makes one, and merges one in on a second press', async () => {
    const user = userEvent.setup();
    render(<GitView project={project} />);

    await user.selectOptions(await screen.findByRole('combobox', { name: 'Branch' }), 'main');
    expect(api.gitSwitch).toHaveBeenCalledWith('p-1', 'main');

    await user.type(screen.getByRole('textbox', { name: 'Name of a new branch' }), 'fix/typo{Enter}');
    expect(api.gitSwitch).toHaveBeenLastCalledWith('p-1', 'fix/typo', true);

    await user.click(await screen.findByRole('button', { name: 'Merge in' }));
    expect(api.gitMerge).not.toHaveBeenCalled();

    await user.click(screen.getByRole('button', { name: 'Yes, merge into feature/port' }));
    expect(api.gitMerge).toHaveBeenCalledWith('p-1', 'main');
  });

  it('settles a conflict by a side, by the file as put right, or by asking an agent, then finishes the merge', async () => {
    const user = userEvent.setup();
    const onAsk = vi.fn();
    const onOpen = vi.fn();
    vi.mocked(api.getGit).mockResolvedValue({ ...repo, staged: [], changed: [], conflicts: [{ path: 'src/app.py', state: 'conflict' }], merging: true });
    render(<GitView project={project} onAsk={onAsk} onOpen={onOpen} />);

    const conflicts = within(await screen.findByRole('region', { name: 'Conflicts' }));

    expect(conflicts.getByRole('button', { name: 'Finish merge' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Commit everything' })).toBeDisabled();

    await user.click(conflicts.getByRole('button', { name: /app.py/ }));
    expect(onOpen).toHaveBeenCalledWith('src/app.py');

    await user.click(conflicts.getByRole('button', { name: 'Ask agent' }));
    expect(onAsk).toHaveBeenCalledWith(expect.stringContaining('Resolve the merge conflict in src/app.py'), ['src/app.py']);

    vi.mocked(api.gitSettle).mockResolvedValue({ ...repo, staged: [], changed: [], conflicts: [], merging: true });
    await user.click(conflicts.getByRole('button', { name: 'Theirs' }));

    expect(api.gitSettle).toHaveBeenCalledWith('p-1', 'src/app.py', 'theirs');

    await user.click(await conflicts.findByRole('button', { name: 'Finish merge' }));
    expect(api.gitDo).toHaveBeenCalledWith('p-1', 'finish-merge');
  });

  it('lists pull requests with their checks, opens one from a branch, and merges only on a second press', async () => {
    const user = userEvent.setup();
    render(<GitView project={project} />);

    const pulls = within(await screen.findByRole('region', { name: 'Pull requests' }));

    expect(await pulls.findByRole('link', { name: '#7 Port' })).toHaveAttribute('href', 'https://github.com/joe/site/pull/7');
    expect(pulls.getByText('Checks failing')).toBeInTheDocument();

    await user.type(pulls.getByRole('textbox', { name: 'Title of a new pull request' }), 'Listen on 9000{Enter}');
    expect(api.openPullRequest).toHaveBeenCalledWith('p-1', 'Listen on 9000');

    await user.click(await pulls.findByRole('button', { name: 'Merge' }));
    expect(api.mergePullRequest).not.toHaveBeenCalled();

    await user.click(pulls.getByRole('button', { name: 'Yes, merge into main' }));
    expect(api.mergePullRequest).toHaveBeenCalledWith('p-1', 7);
  });

  it('shows the history', async () => {
    render(<GitView project={project} />);

    expect(await within(await screen.findByRole('region', { name: 'History' })).findByText('Listen on 9000')).toBeInTheDocument();
    expect(screen.getByText('Joe, 2 hours ago')).toBeInTheDocument();
  });
});

describe('searching the project', () => {
  const found = { count: 3, cut: false, files: [{ path: 'config.py', lines: [{ line: 2, text: 'PORT = 2', hits: [[0, 4]] as [number, number][] }] }, { path: 'src/app.py', lines: [{ line: 1, text: '    PORT = 8000', hits: [[4, 8]] as [number, number][] }, { line: 9, text: 'print(PORT)', hits: [[6, 10]] as [number, number][] }] }] };

  beforeEach(() => {
    vi.mocked(api.searchProject).mockReset().mockResolvedValue(found);
    vi.mocked(api.replaceInProject).mockReset().mockResolvedValue({ changed: ['config.py', 'src/app.py'], count: 3 });
  });

  it('lists every line found, file by file, and opens one at its line', async () => {
    const user = userEvent.setup();
    const onOpen = vi.fn();
    const SearchView = (await import('./components/SearchView')).default;
    render(<SearchView projectId="p-1" onOpen={onOpen} />);

    await user.type(screen.getByRole('textbox', { name: 'Search for' }), 'PORT');
    await user.click(screen.getByRole('checkbox', { name: 'Match case' }));
    await user.click(screen.getByRole('button', { name: 'Search' }));

    expect(api.searchProject).toHaveBeenCalledWith('p-1', 'PORT', { regex: false, case: true, word: false, only: '' });
    expect(await screen.findByText('3 in 2 files')).toBeInTheDocument();

    await user.click(within(screen.getByRole('region', { name: 'src/app.py' })).getByTitle('src/app.py, line 9'));

    expect(onOpen).toHaveBeenCalledWith('src/app.py', 9);
  });

  it('replaces everything listed only on a second press, and says how much', async () => {
    const user = userEvent.setup();
    const onMoved = vi.fn();
    const SearchView = (await import('./components/SearchView')).default;
    render(<SearchView projectId="p-1" onOpen={vi.fn()} onMoved={onMoved} />);

    await user.type(screen.getByRole('textbox', { name: 'Search for' }), 'PORT{Enter}');
    await user.type(screen.getByRole('textbox', { name: 'Replace with' }), 'LISTEN');
    await user.click(await screen.findByRole('button', { name: 'Replace all' }));

    expect(api.replaceInProject).not.toHaveBeenCalled();

    await user.click(screen.getByRole('button', { name: 'Yes, replace all 3' }));

    expect(api.replaceInProject).toHaveBeenCalledWith('p-1', 'PORT', 'LISTEN', { regex: false, case: false, word: false, only: '' });
    expect(await screen.findByText('Replaced 3 in 2 files.')).toBeInTheDocument();
    expect(onMoved).toHaveBeenCalled();
  });

  it('will not replace when there were too many to list, and says why a search failed', async () => {
    const user = userEvent.setup();
    const SearchView = (await import('./components/SearchView')).default;
    vi.mocked(api.searchProject).mockResolvedValueOnce({ ...found, count: 2000, cut: true }).mockRejectedValueOnce(new Error('That pattern cannot be used: missing )'));
    render(<SearchView projectId="p-1" onOpen={vi.fn()} />);

    await user.type(screen.getByRole('textbox', { name: 'Search for' }), 'a{Enter}');

    expect(await screen.findByText(/too many to list, so replacing is off/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Replace all' })).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Search' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('That pattern cannot be used');
  });
});
