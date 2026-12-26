import { useEffect, useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import { ArrowLeft, Folder, FolderOpen, Layers, Plus, GitBranch } from 'lucide-react';
import { closeProject, getAgents, getProjects, openProject } from '../api';
import type { Agent, FolderBrowse, Project } from '../api';
import FolderBrowser from '../components/FolderBrowser';
import CodeWindow from '../components/CodeWindow';
import NewProjectModal from '../components/NewProjectModal';
import StacksModal from '../components/StacksModal';
import CloneModal from '../components/CloneModal';

function count(number: number, word: string) {
    return `${number} ${word}${number === 1 ? '' : 's'}`;
}

function reason(problem: unknown, fallback: string) {
    return problem instanceof Error ? problem.message : fallback;
}

// Where work on code starts: the folders that are open as projects. Opening one fills the window with it
export default function Code() {
    const navigate = useNavigate();
    const { projectId } = useParams();
    const [projects, setProjects] = useState<Project[] | null>(null);
    const [agents, setAgents] = useState<Agent[]>([]);
    const [picking, setPicking] = useState(false);
    const [making, setMaking] = useState(false);
    const [stacks, setStacks] = useState(false);
    const [cloning, setCloning] = useState(false);  // picking a repository to bring down from GitHub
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

    if (project) return <CodeWindow project={project} agents={agents} error={error} onChange={keep} onClose={() => close(project)} />;

    return (
        <div className="codePage">
            <h1 className="pageTitle">Code</h1>

            <div className="tabs">
                <div className="tab">Projects</div>
                <div className="codeStart">
                    <button type="button" className="secondaryButton" onClick={() => setPicking(true)}>
                        <FolderOpen size={16} />
                        Open a folder
                    </button>
                    <button type="button" className="secondaryButton" onClick={() => setCloning(true)}>
                        <GitBranch size={16} />
                        Clone from GitHub
                    </button>
                    <button type="button" className="secondaryButton" onClick={() => setStacks(true)}>
                        <Layers size={16} />
                        Stacks
                    </button>
                    <button type="button" className="primaryButton" onClick={() => setMaking(true)}>
                        <Plus size={16} />
                        New project
                    </button>
                </div>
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
                {projects.length === 0 && <div className="agentEmpty">No projects yet. Start a new one, or open a folder you already have.</div>}
            </div>

            {cloning && <CloneModal onClose={() => setCloning(false)} onMade={id => { setCloning(false); navigate(`/code/${id}`); window.location.reload(); }} />}
            {stacks && <StacksModal onClose={() => setStacks(false)} />}
            {making && (
                <NewProjectModal
                    onClose={() => setMaking(false)}
                    onMade={(made, notice) => {
                        setProjects(prev => [made, ...(prev ?? []).filter(other => other.id !== made.id)]);
                        setMaking(false);
                        if (notice) { setError(notice); return; }  // it stays on this screen so what GitHub said can be read. The project is in the list
                        navigate(`/code/${made.id}`);
                    }}
                />
            )}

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
