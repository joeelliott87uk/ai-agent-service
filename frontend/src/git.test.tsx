import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import GitView from './components/GitView';
import CloneModal from './components/CloneModal';
import * as api from './api';
import type { Project } from './api';

vi.mock('./api', async importOriginal => ({
  ...(await importOriginal<typeof import('./api')>()),
  getGitHub: vi.fn(), signInGitHub: vi.fn(), signOutGitHub: vi.fn(), getRepositories: vi.fn(), getProjectRemote: vi.fn(), publishProject: vi.fn(), cloneRepository: vi.fn(), getStacks: vi.fn(),
}));

const out = { host: 'github', title: 'GitHub', installed: true, signed_in: false, login: '', install: 'winget install --id GitHub.cli' };
const signedIn = { ...out, signed_in: true, login: 'joe' };
const project = { id: 'p-1', name: 'heather training', path: 'C:/work/heather', agents: [] } as unknown as Project;
const opened = vi.fn();

beforeEach(() => {
  vi.mocked(api.getGitHub).mockReset().mockResolvedValue(out);
  vi.mocked(api.signInGitHub).mockReset().mockResolvedValue({ code: 'AB12-CD34', address: 'https://github.com/login/device' });
  vi.mocked(api.signOutGitHub).mockReset().mockResolvedValue(out);
  vi.mocked(api.getProjectRemote).mockReset().mockResolvedValue({ is_repository: false, remote: '', name: '' });
  vi.mocked(api.publishProject).mockReset().mockResolvedValue({ is_repository: true, remote: 'https://github.com/joe/heather-training.git', name: 'joe/heather-training', address: 'https://github.com/joe/heather-training', private: true, kept_out: ['.env'] });
  vi.mocked(api.getRepositories).mockReset().mockResolvedValue([{ name: 'joe/site', private: true, about: 'My site', updated: '', address: '' }, { name: 'joe/tools', private: false, about: '', updated: '', address: '' }]);
  vi.mocked(api.cloneRepository).mockReset().mockResolvedValue({ id: 'p-9', name: 'site', path: 'C:/work/site' });
  vi.mocked(api.getStacks).mockReset().mockResolvedValue({ home: 'C:/work', stacks: [] });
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
