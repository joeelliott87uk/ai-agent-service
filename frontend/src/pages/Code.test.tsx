import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import Code from './Code';
import * as api from '../api';
import type { Agent, FolderBrowse, Project, ProjectFolder, ProjectJob } from '../api';

vi.mock('../api', async importOriginal => ({
  ...(await importOriginal<typeof import('../api')>()),
  getProjects: vi.fn(),
  getAgents: vi.fn(),
  openProject: vi.fn(),
  closeProject: vi.fn(),
  setProjectAgent: vi.fn(),
  setProjectLocks: vi.fn(),
  getProjectFiles: vi.fn(),
  getProjectFile: vi.fn(),
  getTerminals: vi.fn(),
  getServers: vi.fn(),
  getProjectJobs: vi.fn(),
  getFileMarks: vi.fn(),
  getJobSteps: vi.fn(),
  acceptJobFiles: vi.fn(),
  startTerminal: vi.fn(),
  browseFolders: vi.fn(),
}));

function agent(id: string, name: string): Agent {
  return { id, name, description: '', gender: 'female', model_id: `model-of-${name.toLowerCase()}`, voice_id: null, headshot: '', system_prompt: 'x', tools: [] };
}

const luna = agent('1', 'Luna');
const miles = agent('2', 'Miles');
const lab: Project = {
  id: 'p-1', name: 'lab', path: 'C:\\Work\\lab', missing: false, opened_at: '2026-12-23T15:00:00+00:00',
  locked: [{ path: 'models', missing: false }], agents: [{ id: '1', in_use: true }],
};
const site: Project = { id: 'p-2', name: 'site', path: 'C:\\Work\\site', missing: false, opened_at: '2026-12-22T15:00:00+00:00', locked: [], agents: [] };
const top: ProjectFolder = {
  path: '', more: false,
  entries: [
    { name: 'data', path: 'data', kind: 'folder', size: null, locked_by: null },
    { name: 'models', path: 'models', kind: 'folder', size: null, locked_by: 'models' },
    { name: 'src', path: 'src', kind: 'folder', size: null, locked_by: null },
  ],
};
const dataFolder: ProjectFolder = {
  path: 'data', more: false,
  entries: [
    { name: 'frozen', path: 'data/frozen', kind: 'folder', size: null, locked_by: null },
    { name: 'scratch.txt', path: 'data/scratch.txt', kind: 'file', size: 1536, locked_by: null },
  ],
};
const work: FolderBrowse = { path: 'C:\\Work', name: 'Work', parent: 'C:\\', folders: [{ name: 'shop', path: 'C:\\Work\\shop' }], roots: [{ name: 'C:\\', path: 'C:\\' }] };
const shopFolder: FolderBrowse = { path: 'C:\\Work\\shop', name: 'shop', parent: work.path, folders: [], roots: work.roots };

// The editor itself is the browser's business. Here it is enough that the page reaches it
vi.mock('../components/CodeEditor', () => ({
  default: ({ file, marks, onChange }: { file: { path: string; content: string }; marks?: { lines: [number, number][] } | null; onChange: (path: string, content: string) => void }) => (
    <textarea aria-label="Editor text" data-testid="codeEditor" data-marks={JSON.stringify(marks?.lines ?? null)} value={file.content} onChange={e => onChange(file.path, e.target.value)} />
  ),
}));

// The side-by-side view is the editor's too. Here it is enough that the window opens it on the right file
vi.mock('../components/DiffView', () => ({
  default: ({ path, onAccept, onSkip }: { path: string; onAccept: () => void; onSkip: (() => void) | null }) => (
    <div data-testid="diff" data-path={path}>
      <button type="button" onClick={onAccept}>Accept in the view</button>
      {onSkip && <button type="button" onClick={onSkip}>Skip in the view</button>}
    </div>
  ),
}));

const job: ProjectJob = {
  id: 'j-1', agent_id: '1', agent: 'Luna', goal: 'Move to port 9000', status: 'finished', working: false, started_at: '2026-12-24T09:00:00+00:00', waiting: 2,
  files: [
    { path: 'src/app.py', state: 'changed', added: 2, removed: 1, text: true, accepted: false, changed_since: false, locked_by: null },
    { path: 'src/routes.py', state: 'added', added: 12, removed: 0, text: true, accepted: false, changed_since: false, locked_by: null },
  ],
};

// A terminal is drawn by the browser. Here it is enough that the window puts one in its panel
vi.mock('../components/TerminalView', () => ({ default: ({ id }: { id: string }) => <div data-testid="terminal" data-id={id} /> }));

// The chat with an agent is Home's own, and is tested there. Here it is enough that the window puts it in its panel
vi.mock('./Home', () => ({ default: ({ place }: { place: { agentIds: string[]; looking: { path: string } | null } }) => <div data-testid="chat" data-agents={place.agentIds.join(',')} data-looking={place.looking?.path ?? ''} /> }));

// A project opens on its files. Who is let in and what is locked are views in the same panel, opened from the strip
async function view(user: ReturnType<typeof userEvent.setup>, name: 'Files' | 'Changes' | 'Locked files' | 'Agents in this project') {
  await user.click(await screen.findByRole('button', { name }));
}

function renderCode(path = '/code') {
  render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/code" element={<Code />} />
        <Route path="/code/:projectId" element={<Code />} />
      </Routes>
    </MemoryRouter>,
  );
}

beforeEach(() => {
  window.localStorage.clear();
  vi.mocked(api.getTerminals).mockReset().mockResolvedValue({ terminals: [{ id: 't-1', name: 'PowerShell', number: 1, kept: false, ended: false }], shells: ['PowerShell'] });
  vi.mocked(api.startTerminal).mockReset();
  vi.mocked(api.getServers).mockReset().mockResolvedValue([]);
  vi.mocked(api.getProjectJobs).mockReset().mockResolvedValue([]);
  vi.mocked(api.getFileMarks).mockReset().mockResolvedValue(null);
  vi.mocked(api.getJobSteps).mockReset().mockResolvedValue([]);
  vi.mocked(api.acceptJobFiles).mockReset();
  vi.mocked(api.getProjects).mockReset().mockResolvedValue([lab, site]);
  vi.mocked(api.getAgents).mockReset().mockResolvedValue([luna, miles]);
  vi.mocked(api.browseFolders).mockReset().mockImplementation(async path => (path === shopFolder.path ? shopFolder : work));
  vi.mocked(api.openProject).mockReset();
  vi.mocked(api.closeProject).mockReset();
  vi.mocked(api.setProjectAgent).mockReset();
  vi.mocked(api.setProjectLocks).mockReset();
  vi.mocked(api.getProjectFiles).mockReset().mockResolvedValue(top);
});

describe('Code', () => {
  it('lists the open projects with how many agents and locks each has', async () => {
    renderCode();

    expect(await screen.findByText('lab')).toBeInTheDocument();
    expect(screen.getByText('C:\\Work\\lab')).toBeInTheDocument();
    expect(screen.getByText('1 agent · 1 locked')).toBeInTheDocument();
    expect(screen.getByText('0 agents · 0 locked')).toBeInTheDocument();
  });

  it('says so when no project is open yet', async () => {
    vi.mocked(api.getProjects).mockResolvedValue([]);
    renderCode();

    expect(await screen.findByText('No projects yet. Start a new one, or open a folder you already have.')).toBeInTheDocument();
  });

  it('opens a folder as a project and goes straight into it', async () => {
    const shop: Project = { ...site, id: 'p-3', name: 'shop', path: shopFolder.path };
    vi.mocked(api.openProject).mockResolvedValue(shop);
    const user = userEvent.setup();
    renderCode();

    await user.click(await screen.findByRole('button', { name: 'Open a folder' }));
    await user.click(await screen.findByRole('button', { name: 'shop' }));
    await user.click(await screen.findByRole('button', { name: 'Open shop' }));

    expect(api.openProject).toHaveBeenCalledWith(shopFolder.path);
    expect(await screen.findByRole('heading', { name: 'shop', level: 1 })).toBeInTheDocument();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('shows why a folder could not be opened and stays where it was', async () => {
    vi.mocked(api.openProject).mockRejectedValue(new Error('Your home folder is too much to trust. Choose the folder of one project inside it.'));
    const user = userEvent.setup();
    renderCode();

    await user.click(await screen.findByRole('button', { name: 'Open a folder' }));
    await user.click(await screen.findByRole('button', { name: 'Open Work' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('Your home folder is too much to trust.');
    expect(screen.getByRole('dialog', { name: 'Open a folder' })).toBeInTheDocument();
  });

  it('closes a project only after a yes, and says the folder is not touched', async () => {
    vi.mocked(api.closeProject).mockResolvedValue(undefined);
    const confirm = vi.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true);
    const user = userEvent.setup();
    renderCode();

    const close = (await screen.findAllByRole('button', { name: 'Close' }))[0];
    await user.click(close);

    expect(api.closeProject).not.toHaveBeenCalled();
    expect(confirm.mock.calls[0][0]).toContain('The folder and everything in it stay exactly as they are.');

    await user.click(close);

    expect(api.closeProject).toHaveBeenCalledWith('p-1');
    await vi.waitFor(() => expect(screen.queryByText('lab')).not.toBeInTheDocument());
    expect(screen.getByText('site')).toBeInTheDocument();
  });

  it('shows who is in a project and what is locked', async () => {
    const user = userEvent.setup();
    renderCode('/code/p-1');
    expect(await screen.findByRole('heading', { name: 'lab', level: 1 })).toBeInTheDocument();

    await view(user, 'Agents in this project');

    const agents = within(await screen.findByRole('region', { name: 'Agents in this project' }));

    expect(agents.getByText('In this project')).toBeInTheDocument();
    expect(agents.getByRole('button', { name: 'Take Luna out' })).toBeInTheDocument();
    expect(agents.getByRole('button', { name: 'Let Miles in' })).toBeInTheDocument();

    await view(user, 'Locked files');

    expect(within(screen.getByRole('region', { name: 'Locked files' })).getByText('models')).toBeInTheDocument();
  });

  it('lets an agent in only after a yes that says what it will be able to do', async () => {
    vi.mocked(api.setProjectAgent).mockResolvedValue({ ...lab, agents: [...lab.agents, { id: '2', in_use: true }] });
    const user = userEvent.setup();
    renderCode('/code/p-1');
    await view(user, 'Agents in this project');

    await user.click(await screen.findByRole('button', { name: 'Let Miles in' }));

    expect(screen.getByRole('heading', { name: 'Let Miles into lab?' })).toBeInTheDocument();
    expect(screen.getByText('Miles can read, change and delete the files inside it, and run commands there.')).toBeInTheDocument();
    expect(api.setProjectAgent).not.toHaveBeenCalled();

    await user.click(screen.getByRole('button', { name: 'No, go back' }));

    expect(api.setProjectAgent).not.toHaveBeenCalled();

    await user.click(screen.getByRole('button', { name: 'Let Miles in' }));
    await user.click(screen.getByRole('button', { name: 'Yes, let Miles in' }));

    expect(api.setProjectAgent).toHaveBeenCalledWith('p-1', '2', true);
    expect(await screen.findByRole('button', { name: 'Take Miles out' })).toBeInTheDocument();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('takes an agent out without asking, since that only removes access', async () => {
    vi.mocked(api.setProjectAgent).mockResolvedValue({ ...lab, agents: [] });
    const user = userEvent.setup();
    renderCode('/code/p-1');
    await view(user, 'Agents in this project');

    await user.click(await screen.findByRole('button', { name: 'Take Luna out' }));

    expect(api.setProjectAgent).toHaveBeenCalledWith('p-1', '1', false);
    expect(await screen.findByRole('button', { name: 'Let Luna in' })).toBeInTheDocument();
  });

  it('locks what is ticked in the picker, on top of what is already locked', async () => {
    vi.mocked(api.getProjectFiles).mockImplementation(async (_id, path) => (path === 'data' ? dataFolder : top));
    vi.mocked(api.setProjectLocks).mockResolvedValue({ ...lab, locked: [{ path: 'data/frozen', missing: false }, { path: 'src', missing: false }, ...lab.locked] });
    const user = userEvent.setup();
    renderCode('/code/p-1');
    await view(user, 'Locked files');

    await user.click(await screen.findByRole('button', { name: 'Choose what to lock' }));

    const picker = within(await screen.findByRole('dialog', { name: 'Choose what to lock' }));

    expect(await picker.findByRole('checkbox', { name: 'Lock models' })).toBeChecked();
    expect(picker.getByRole('checkbox', { name: 'Lock models' })).toBeDisabled();  // locked already
    expect(picker.getByRole('button', { name: 'Lock' })).toBeDisabled();

    await user.click(picker.getByRole('checkbox', { name: 'Lock src' }));
    await user.click(picker.getByRole('button', { name: 'data' }));
    await user.click(await picker.findByRole('checkbox', { name: 'Lock data/frozen' }));

    expect(picker.getByText('lab / data')).toBeInTheDocument();
    expect(picker.getByText('1.5 KB')).toBeInTheDocument();

    await user.click(picker.getByRole('button', { name: 'Lock 2 items' }));

    expect(api.setProjectLocks).toHaveBeenCalledWith('p-1', ['models', 'src', 'data/frozen']);
    expect(await screen.findByRole('button', { name: 'Unlock data/frozen' })).toBeInTheDocument();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('ticking a folder covers what was ticked inside it', async () => {
    vi.mocked(api.getProjectFiles).mockImplementation(async (_id, path) => (path === 'data' ? dataFolder : top));
    vi.mocked(api.setProjectLocks).mockResolvedValue(lab);
    const user = userEvent.setup();
    renderCode('/code/p-1');
    await view(user, 'Locked files');

    await user.click(await screen.findByRole('button', { name: 'Choose what to lock' }));
    await user.click(await screen.findByRole('button', { name: 'data' }));
    await user.click(await screen.findByRole('checkbox', { name: 'Lock data/frozen' }));
    await user.click(screen.getByRole('button', { name: 'Up one folder' }));
    await user.click(await screen.findByRole('checkbox', { name: 'Lock data' }));
    await user.click(screen.getByRole('button', { name: 'data' }));

    expect(await screen.findByRole('checkbox', { name: 'Lock data/frozen' })).toBeDisabled();
    expect(screen.getAllByText('In data')).toHaveLength(2);

    await user.click(screen.getByRole('button', { name: 'Lock 1 item' }));

    expect(api.setProjectLocks).toHaveBeenCalledWith('p-1', ['models', 'data']);
  });

  it('keeps the picker open and says why when something cannot be locked', async () => {
    vi.mocked(api.getProjectFiles).mockResolvedValue(top);
    vi.mocked(api.setProjectLocks).mockRejectedValue(new Error('src is not in the project. Check the name, or make it first and then lock it.'));
    const user = userEvent.setup();
    renderCode('/code/p-1');
    await view(user, 'Locked files');

    await user.click(await screen.findByRole('button', { name: 'Choose what to lock' }));
    await user.click(await screen.findByRole('checkbox', { name: 'Lock src' }));
    await user.click(screen.getByRole('button', { name: 'Lock 1 item' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('src is not in the project.');
    expect(screen.getByRole('dialog', { name: 'Choose what to lock' })).toBeInTheDocument();
    expect(screen.getByRole('checkbox', { name: 'Lock src' })).toBeChecked();
  });

  it('unlocks one path and leaves the others locked', async () => {
    const both = { ...lab, locked: [{ path: 'data/frozen', missing: false }, { path: 'models', missing: false }] };
    vi.mocked(api.getProjects).mockResolvedValue([both]);
    vi.mocked(api.setProjectLocks).mockResolvedValue({ ...lab, locked: [{ path: 'data/frozen', missing: false }] });
    const user = userEvent.setup();
    renderCode('/code/p-1');
    await view(user, 'Locked files');

    await user.click(await screen.findByRole('button', { name: 'Unlock models' }));

    expect(api.setProjectLocks).toHaveBeenCalledWith('p-1', ['data/frozen']);
    await vi.waitFor(() => expect(screen.queryByRole('button', { name: 'Unlock models' })).not.toBeInTheDocument());
    expect(screen.getByRole('button', { name: 'Unlock data/frozen' })).toBeInTheDocument();
  });

  it('will not let an agent into a project whose folder has gone', async () => {
    vi.mocked(api.getProjects).mockResolvedValue([{ ...site, missing: true }]);
    const user = userEvent.setup();
    renderCode('/code/p-2');
    await view(user, 'Agents in this project');

    expect(await screen.findByText("This project's folder is no longer on this computer.")).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Let Luna in' })).toBeDisabled();
  });

  it('opens a project as one window: its files, the terminal under the code, and its agents down the right', async () => {
    renderCode('/code/p-1');

    expect(await screen.findByRole('tree', { name: 'Files in lab' })).toBeInTheDocument();
    expect(await within(screen.getByRole('region', { name: 'Terminal' })).findByRole('tab', { name: 'PowerShell' })).toBeInTheDocument();
    expect(within(screen.getByRole('complementary', { name: 'Agents' })).getByTestId('chat')).toHaveAttribute('data-agents', '1');
    expect(screen.getByText('1 agent in this project')).toBeInTheDocument();
  });

  it('shows one view at a time down the left, and keeps the tree as it was while another is looked at', async () => {
    const user = userEvent.setup();
    renderCode('/code/p-1');

    expect(await screen.findByRole('tree', { name: 'Files in lab' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Files' })).toHaveAttribute('aria-pressed', 'true');

    await view(user, 'Agents in this project');

    expect(screen.getByRole('region', { name: 'Agents in this project' })).toBeInTheDocument();
    expect(screen.queryByRole('tree')).not.toBeInTheDocument();

    await view(user, 'Files');

    expect(screen.getByRole('tree', { name: 'Files in lab' })).toBeInTheDocument();
    expect(api.getProjectFiles).toHaveBeenCalledTimes(1);  // the same tree, not one read all over again
  });

  it('closes and opens each panel, from its button and from the keyboard', async () => {
    const user = userEvent.setup();
    renderCode('/code/p-1');
    await screen.findByRole('tree');

    await user.click(screen.getByRole('button', { name: 'Agents panel' }));
    expect(screen.queryByRole('complementary', { name: 'Agents' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Agents panel' })).toHaveAttribute('aria-pressed', 'false');

    await user.click(screen.getByRole('button', { name: 'Terminal panel' }));
    expect(screen.queryByRole('region', { name: 'Terminal' })).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Files' }));  // the view that is showing: pressing it again closes the panel
    expect(screen.queryByRole('tree')).not.toBeInTheDocument();

    await user.keyboard('{Control>}b{/Control}');
    expect(screen.getByRole('tree')).toBeInTheDocument();

    await user.keyboard('{Control>}j{/Control}');
    expect(screen.getByRole('region', { name: 'Terminal' })).toBeInTheDocument();

    await user.keyboard('{Control>}{Alt>}b{/Alt}{/Control}');
    expect(screen.getByRole('complementary', { name: 'Agents' })).toBeInTheDocument();
  });

  it('opens the way it was left: which panels were open, which view, and how wide', async () => {
    const user = userEvent.setup();
    const first = render(
      <MemoryRouter initialEntries={['/code/p-1']}><Routes><Route path="/code/:projectId" element={<Code />} /></Routes></MemoryRouter>,
    );

    await view(user, 'Locked files');
    await user.click(screen.getByRole('button', { name: 'Terminal panel' }));
    screen.getByRole('separator', { name: 'Width of the left panel' }).focus();
    await user.keyboard('{ArrowRight}{ArrowRight}');
    first.unmount();

    renderCode('/code/p-1');

    const locks = await screen.findByRole('region', { name: 'Locked files' });

    expect(screen.queryByRole('region', { name: 'Terminal' })).not.toBeInTheDocument();
    expect(screen.getByRole('complementary', { name: 'Agents' })).toBeInTheDocument();
    expect(locks.parentElement).toHaveStyle({ width: '288px' });
  });

  it('never makes a panel smaller or bigger than it can be used at', async () => {
    const user = userEvent.setup();
    renderCode('/code/p-1');
    await screen.findByRole('tree');

    screen.getByRole('separator', { name: 'Width of the left panel' }).focus();
    await user.keyboard('{ArrowLeft}'.repeat(12));

    expect(screen.getByRole('tree').closest('.ideSide')).toHaveStyle({ width: '176px' });
  });

  it('has the logo and the pages across the top, and goes back to the projects from there', async () => {
    const user = userEvent.setup();
    renderCode('/code/p-1');

    const pages = within(await screen.findByRole('navigation', { name: 'Pages' }));

    expect(screen.getByRole('img', { name: 'AI Agent Service' })).toBeInTheDocument();
    expect(pages.getAllByRole('link').map(link => link.textContent)).toEqual(['Home', 'Agents', 'Code']);
    expect(pages.getByRole('link', { name: 'Code' })).toHaveClass('active');

    await user.click(pages.getByRole('link', { name: 'Code' }));

    expect(await screen.findByRole('heading', { name: 'Code' })).toBeInTheDocument();
    expect(screen.getByText('C:\\Work\\site')).toBeInTheDocument();
  });

  it('asks before leaving a project with work that is not saved, and stays when the answer is no', async () => {
    vi.mocked(api.getProjectFiles).mockResolvedValue({ path: '', more: false, entries: [{ name: 'notes.md', path: 'notes.md', kind: 'file', size: 2, locked_by: null }] });
    vi.mocked(api.getProjectFile).mockResolvedValue({ path: 'notes.md', name: 'notes.md', content: 'a\n', version: 'v1', bom: false, locked_by: null });
    const ask = vi.spyOn(window, 'confirm').mockReturnValue(false);
    const user = userEvent.setup();
    renderCode('/code/p-1');

    await user.click(await screen.findByRole('treeitem', { name: 'notes.md' }));
    await user.type(await screen.findByLabelText('Editor text'), 'more');
    await user.click(screen.getByRole('link', { name: 'Home' }));

    expect(ask).toHaveBeenCalledWith('Leave lab? What you changed in notes.md and have not saved will be lost.');
    expect(screen.getByRole('tree', { name: 'Files in lab' })).toBeInTheDocument();
    ask.mockRestore();
  });

  it('counts what waits to be reviewed on the Changes icon, and moves on to the next file once one is accepted', async () => {
    const user = userEvent.setup();
    vi.mocked(api.getProjectJobs).mockResolvedValue([job]);
    vi.mocked(api.acceptJobFiles)
      .mockResolvedValueOnce({ ...job, waiting: 1, files: [{ ...job.files[0], accepted: true }, job.files[1]] })
      .mockResolvedValueOnce({ ...job, waiting: 0, files: job.files.map(file => ({ ...file, accepted: true })) });
    renderCode('/code/p-1');

    expect(await screen.findByLabelText('2 to review')).toBeInTheDocument();

    await view(user, 'Changes');
    await user.click(screen.getByRole('button', { name: 'Review next' }));

    expect(await screen.findByRole('tab', { name: 'app.py (changes)', selected: true })).toBeInTheDocument();
    expect(await screen.findByTestId('diff')).toHaveAttribute('data-path', 'src/app.py');

    await user.click(screen.getByRole('button', { name: 'Accept in the view' }));

    expect(api.acceptJobFiles).toHaveBeenCalledWith('p-1', 'j-1', ['src/app.py']);
    expect(await screen.findByRole('tab', { name: 'routes.py (changes)', selected: true })).toBeInTheDocument();
    expect(screen.getByTestId('diff')).toHaveAttribute('data-path', 'src/routes.py');
    expect(screen.getByLabelText('1 to review')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Accept in the view' }));

    await vi.waitFor(() => expect(screen.queryByTestId('diff')).not.toBeInTheDocument());  // nothing left, so the tab closes
    expect(screen.queryByLabelText(/to review$/)).not.toBeInTheDocument();
    expect(screen.getByText('Nothing to review. When an agent finishes a job, what it changed shows here.')).toBeInTheDocument();
  });

  it('skips a change without deciding, and counts a change being reviewed as the open file for an agent', async () => {
    const user = userEvent.setup();
    vi.mocked(api.getProjectJobs).mockResolvedValue([job]);
    renderCode('/code/p-1');

    await view(user, 'Changes');
    await user.click(await screen.findByRole('button', { name: 'Show src/app.py, changed' }));
    await user.click(await screen.findByRole('button', { name: 'Skip in the view' }));

    expect(await screen.findByTestId('diff')).toHaveAttribute('data-path', 'src/routes.py');
    expect(api.acceptJobFiles).not.toHaveBeenCalled();
    await vi.waitFor(() => expect(screen.getByTestId('chat')).toHaveAttribute('data-looking', 'src/routes.py'));
  });

  it('marks what an agent changed in the tree and down the side of the editor, and shows its commands and steps', async () => {
    const user = userEvent.setup();
    const working: ProjectJob = { ...job, status: 'running', working: true, files: [{ ...job.files[0], path: 'notes.md' }, job.files[1]] };
    vi.mocked(api.getProjectFiles).mockImplementation(async (_id, path) => (path === 'src'
      ? { path: 'src', more: false, entries: [{ name: 'routes.py', path: 'src/routes.py', kind: 'file', size: 2, locked_by: null }] }
      : { path: '', more: false, entries: [{ name: 'src', path: 'src', kind: 'folder', size: null, locked_by: null }, { name: 'notes.md', path: 'notes.md', kind: 'file', size: 2, locked_by: null }] }));
    vi.mocked(api.getProjectFile).mockResolvedValue({ path: 'notes.md', name: 'notes.md', content: 'a\nb\n', version: 'v1', bom: false, locked_by: null });
    vi.mocked(api.getProjectJobs).mockResolvedValue([working]);
    vi.mocked(api.getFileMarks).mockResolvedValue({ job_id: 'j-1', agent: 'Luna', working: true, lines: [[2, 2]], removed_after: [] });
    vi.mocked(api.getJobSteps).mockResolvedValue([{ kind: 'tool', seq: 1, id: 'a', tool: 'run_command', detail: 'pytest -q', arguments: { command: 'pytest -q' }, result: '3 passed', cut: false, status: 'ok', note: null }]);
    renderCode('/code/p-1');

    const file = await screen.findByRole('treeitem', { name: /notes\.md/ });

    expect(await within(file).findByLabelText('Changed by an agent')).toHaveTextContent('M');
    expect(within(screen.getByRole('treeitem', { name: /^src/ })).getByLabelText('An agent changed something in here')).toBeInTheDocument();

    await user.click(file);

    await vi.waitFor(() => expect(screen.getByLabelText('Editor text')).toHaveAttribute('data-marks', '[[2,2]]'));
    expect(api.getFileMarks).toHaveBeenCalledWith('p-1', 'notes.md');

    await user.click(screen.getByRole('tab', { name: 'Luna (working)' }));  // in the terminal panel, read only

    expect(await screen.findByRole('log', { name: 'Commands Luna ran' })).toHaveTextContent('pytest -q');
    expect(screen.getByRole('log', { name: 'Commands Luna ran' })).toHaveTextContent('3 passed');

    await view(user, 'Changes');
    await user.click(screen.getByRole('button', { name: 'History' }));
    await user.click(screen.getByRole('button', { name: 'Show the steps of this job' }));

    expect(await screen.findByRole('tab', { name: 'Steps: Luna', selected: true })).toBeInTheDocument();
    expect(await screen.findByRole('list', { name: 'Steps of the job' })).toHaveTextContent('Ran');
  });

  it('shows what is on disk again when a file with nothing typed in it changes there, and leaves one being typed in alone', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    vi.mocked(api.getProjectFiles).mockResolvedValue({ path: '', more: false, entries: [{ name: 'notes.md', path: 'notes.md', kind: 'file', size: 2, locked_by: null }] });
    vi.mocked(api.getProjectFile).mockResolvedValue({ path: 'notes.md', name: 'notes.md', content: 'first\n', version: 'v1', bom: false, locked_by: null });
    renderCode('/code/p-1');

    await user.click(await screen.findByRole('treeitem', { name: 'notes.md' }));

    expect(await screen.findByLabelText('Editor text')).toHaveValue('first\n');

    vi.mocked(api.getProjectFile).mockResolvedValue({ path: 'notes.md', name: 'notes.md', content: 'by an agent\n', version: 'v2', bom: false, locked_by: null });
    await act(() => vi.advanceTimersByTimeAsync(3100));

    expect(screen.getByLabelText('Editor text')).toHaveValue('by an agent\n');

    await user.type(screen.getByLabelText('Editor text'), 'mine');
    vi.mocked(api.getProjectFile).mockResolvedValue({ path: 'notes.md', name: 'notes.md', content: 'again\n', version: 'v3', bom: false, locked_by: null });
    await act(() => vi.advanceTimersByTimeAsync(3100));

    expect((screen.getByLabelText('Editor text') as HTMLTextAreaElement).value).toContain('mine');  // what is being typed is never replaced
    vi.useRealTimers();
  });

  it('says so when the address is of a project that is no longer open', async () => {
    renderCode('/code/gone');

    expect(await screen.findByText('That project is not open any more.')).toBeInTheDocument();
  });
});
