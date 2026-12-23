import { useEffect, useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import { ArrowLeft, Folder, FolderOpen, Lock } from 'lucide-react';
import { closeProject, getAgents, getProjects, openProject, setProjectAgent, setProjectLocks } from '../api';
import type { Agent, FolderBrowse, Project } from '../api';
import Avatar from '../components/Avatar';
import FolderBrowser from '../components/FolderBrowser';
import LockPicker from '../components/LockPicker';
import ProjectFiles from '../components/ProjectFiles';

function count(number: number, word: string) {
    return `${number} ${word}${number === 1 ? '' : 's'}`;
}

function reason(problem: unknown, fallback: string) {
    return problem instanceof Error ? problem.message : fallback;
}

// Where work on code starts: the folders that are open as projects, and for each one which agents are let in and
// which files no agent may change
export default function Code() {
    const navigate = useNavigate();
    const { projectId } = useParams();
    const [projects, setProjects] = useState<Project[] | null>(null);
    const [agents, setAgents] = useState<Agent[]>([]);
    const [picking, setPicking] = useState(false);
    const [error, setError] = useState('');

    useEffect(() => {
        getProjects().then(setProjects).catch(() => { setProjects([]); setError('Could not load the projects.'); });
        getAgents().then(setAgents).catch(() => setError('Could not load the agents.'));
    }, []);

    useEffect(() => { setError(''); }, [projectId]);

    function keep(changed: Project) {
        setProjects(prev => (prev ?? []).map(project => (project.id === changed.id ? changed : project)));
    }

    async function close(project: Project) {
        if (!window.confirm(`Close ${project.name}? The folder and everything in it stay exactly as they are. Agents that were let in lose their way in.`)) return;

        try {
            await closeProject(project.id);
            setProjects(prev => (prev ?? []).filter(other => other.id !== project.id));
            if (projectId === project.id) navigate('/code');
        } catch (problem) {
            setError(reason(problem, 'Could not close the project.'));
        }
    }

    if (projects === null) return <div className="codePage" />;

    const project = projectId ? projects.find(found => found.id === projectId) : undefined;

    if (projectId && !project) {
        return (
            <div className="codePage">
                <button type="button" className="codeBack" onClick={() => navigate('/code')}><ArrowLeft size={16} />Projects</button>
                <div className="agentEmpty">That project is not open any more.</div>
            </div>
        );
    }

    if (project) {
        return (
            <ProjectView
                project={project} agents={agents} error={error} onError={setError} onChange={keep}
                onBack={() => navigate('/code')} onClose={() => close(project)}
            />
        );
    }

    return (
        <div className="codePage">
            <h1 className="pageTitle">Code</h1>

            <div className="tabs">
                <div className="tab">Projects</div>
                <button type="button" className="primaryButton" onClick={() => setPicking(true)}>
                    <FolderOpen size={16} />
                    Open a folder
                </button>
            </div>

            {error && <div className="agentError" role="alert">{error}</div>}

            <div className="codeList">
                {projects.map(found => (
                    <div key={found.id} className="codeRow">
                        <Folder size={18} />
                        <button type="button" className="codeRowMain" onClick={() => navigate(`/code/${found.id}`)}>
                            <span className="folderRowName">{found.name}{found.missing && <span className="folderTag">Missing</span>}</span>
                            <span className="folderRowPath" title={found.path}>{found.path}</span>
                        </button>
                        <span className="codeRowMeta">{count(found.agents.length, 'agent')} · {found.locked.length} locked</span>
                        <button type="button" className="linkButton" title="Closes the project. The folder and its files are not touched" onClick={() => close(found)}>Close</button>
                    </div>
                ))}
                {projects.length === 0 && <div className="agentEmpty">No projects yet. Open a folder to start.</div>}
            </div>

            {picking && (
                <OpenFolderModal
                    onClose={() => setPicking(false)}
                    onOpened={opened => {
                        setProjects(prev => [opened, ...(prev ?? []).filter(other => other.id !== opened.id)]);
                        setPicking(false);
                        navigate(`/code/${opened.id}`);
                    }}
                />
            )}
        </div>
    );
}

type ProjectViewProps = {
    project: Project;
    agents: Agent[];
    error: string;
    onError: (message: string) => void;
    onChange: (project: Project) => void;
    onBack: () => void;
    onClose: () => void;
};

function ProjectView({ project, agents, error, onError, onChange, onBack, onClose }: ProjectViewProps) {
    const [asking, setAsking] = useState<Agent | null>(null);  // the agent the "let it in?" question is about
    const [choosing, setChoosing] = useState(false);
    const [view, setView] = useState<'files' | 'access'>('files');
    const [busy, setBusy] = useState(false);
    const inside = new Set(project.agents.map(agent => agent.id));

    async function act(work: () => Promise<Project>, fallback: string, done?: () => void) {
        setBusy(true);
        onError('');

        try {
            onChange(await work());
            done?.();
        } catch (problem) {
            onError(reason(problem, fallback));
        } finally {
            setBusy(false);
        }
    }

    function lock(paths: string[]) {
        return act(() => setProjectLocks(project.id, paths), 'Could not change what is locked.');
    }

    return (
        <div className="codePage wide">
            <button type="button" className="codeBack" onClick={onBack}><ArrowLeft size={16} />Projects</button>

            <div className="codeTitle">
                <h1 className="pageTitle">{project.name}{project.missing && <span className="folderTag">Missing</span>}</h1>
                <button type="button" className="secondaryButton" title="Closes the project. The folder and its files are not touched" onClick={onClose}>Close project</button>
            </div>
            <div className="folderRowPath codePath">{project.path}</div>

            <div className="tabs codeViews" role="tablist" aria-label="Project">
                <button type="button" role="tab" aria-selected={view === 'files'} className={`tab ${view === 'files' ? '' : 'off'}`} onClick={() => setView('files')}>Files</button>
                <button type="button" role="tab" aria-selected={view === 'access'} className={`tab ${view === 'access' ? '' : 'off'}`} onClick={() => setView('access')}>Access</button>
            </div>

            {error && <div className="agentError" role="alert">{error}</div>}

            {/* The files stay in place while Access is looked at, so nothing that was typed is lost by going there */}
            <div className="codeFiles" hidden={view !== 'files'}>
                {project.missing ? <div className="agentEmpty">This project's folder is no longer on this computer.</div> : <ProjectFiles project={project} onProject={onChange} />}
            </div>

            <div className="codeAccess" hidden={view !== 'access'}>
            <section className="codeSection" aria-label="Agents">
                <h2 className="codeHeading">Agents</h2>
                <p className="codeHint">An agent that is let in works on the real files in this folder. It can reach nothing outside it.</p>
                <div className="codeList">
                    {agents.map(agent => (
                        <div key={agent.id} className="codeRow agents">
                            <Avatar name={agent.name} headshot={agent.headshot} />
                            <div className="agentText">
                                <div className="folderRowName">{agent.name}{inside.has(agent.id) && <span className="folderTag">In this project</span>}</div>
                                <div className="agentDescription">{agent.model_id}</div>
                            </div>
                            {inside.has(agent.id) ? (
                                <button type="button" className="secondaryButton" disabled={busy} aria-label={`Take ${agent.name} out`} onClick={() => act(() => setProjectAgent(project.id, agent.id, false), 'Could not take the agent out.')}>
                                    Take out
                                </button>
                            ) : (
                                <button type="button" className="secondaryButton" disabled={busy || project.missing} aria-label={`Let ${agent.name} in`} onClick={() => setAsking(agent)}>
                                    Let in
                                </button>
                            )}
                        </div>
                    ))}
                    {agents.length === 0 && <div className="agentEmpty">No agents yet. Create one on the Agents page.</div>}
                </div>
            </section>

            <section className="codeSection" aria-label="Locked files">
                <div className="codeHeading">
                    <h2>Locked files</h2>
                    <button type="button" className="primaryButton" disabled={project.missing} onClick={() => setChoosing(true)}>
                        <Lock size={16} />
                        Choose what to lock
                    </button>
                </div>
                <p className="codeHint">Agents can read what is locked. They can never change, move or delete it, with any tool or command.</p>
                <div className="codeList">
                    {project.locked.map(item => (
                        <div key={item.path} className="codeRow locks">
                            <Lock size={16} />
                            <div className="folderRowName codeLockPath">{item.path}{item.missing && <span className="folderTag">Missing</span>}</div>
                            <button type="button" className="secondaryButton" disabled={busy} aria-label={`Unlock ${item.path}`} onClick={() => lock(project.locked.filter(other => other.path !== item.path).map(other => other.path))}>
                                Unlock
                            </button>
                        </div>
                    ))}
                    {project.locked.length === 0 && <div className="codeNone">Nothing is locked.</div>}
                </div>
            </section>
            </div>

            {choosing && <LockPicker project={project} onChange={onChange} onClose={() => setChoosing(false)} />}

            {asking && (
                <div className="modalOverlay">
                    <div className="modal" role="dialog" aria-modal="true" aria-label="Let this agent in">
                        <h2>Let {asking.name} into {project.name}?</h2>
                        <div className="folderPath">{project.path}</div>
                        <ul className="folderTerms">
                            <li>{asking.name} can read, change and delete the files inside it, and run commands there.</li>
                            <li>{asking.name} cannot reach anything outside it, and cannot change what you have locked.</li>
                            <li>The folder itself can never be deleted, and you can take {asking.name} out at any time.</li>
                        </ul>
                        <div className="modalActions">
                            <button type="button" className="secondaryButton" onClick={() => setAsking(null)}>No, go back</button>
                            <button type="button" className="primaryButton" disabled={busy} onClick={() => act(() => setProjectAgent(project.id, asking.id, true), 'Could not let the agent in.').then(() => setAsking(null))}>
                                Yes, let {asking.name} in
                            </button>
                        </div>
                    </div>
                </div>
            )}
        </div>
    );
}

function OpenFolderModal({ onOpened, onClose }: { onOpened: (project: Project) => void; onClose: () => void }) {
    const [place, setPlace] = useState<FolderBrowse | null>(null);
    const [error, setError] = useState('');
    const [busy, setBusy] = useState(false);

    useEffect(() => {
        function handleKey(e: KeyboardEvent) {
            if (e.key === 'Escape') onClose();
        }
        window.addEventListener('keydown', handleKey);
        return () => window.removeEventListener('keydown', handleKey);
    }, [onClose]);

    async function open() {
        if (!place) return;

        setBusy(true);
        setError('');

        try {
            onOpened(await openProject(place.path));
        } catch (problem) {
            setError(reason(problem, 'Could not open that folder.'));
            setBusy(false);
        }
    }

    return (
        <div className="modalOverlay" onMouseDown={e => e.target === e.currentTarget && onClose()}>
            <div className="modal folderModal" role="dialog" aria-modal="true" aria-label="Open a folder">
                <h2>Open a folder</h2>
                <p className="headshotHint">Choose the folder of one project. Opening it changes nothing in it, and no agent can work there until you let one in.</p>
                <FolderBrowser onPlace={setPlace} onError={setError} />
                {error && <div className="agentError" role="alert">{error}</div>}
                <div className="modalActions">
                    <button type="button" className="secondaryButton" onClick={onClose}>Close</button>
                    <button type="button" className="primaryButton" disabled={!place || busy} onClick={open}>
                        Open {place ? place.name : 'this folder'}
                    </button>
                </div>
            </div>
        </div>
    );
}
