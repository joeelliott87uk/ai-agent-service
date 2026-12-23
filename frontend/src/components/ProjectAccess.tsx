import { useState } from 'react';
import { Lock } from 'lucide-react';
import { setProjectAgent, setProjectLocks, type Agent, type Project } from '../api';
import Avatar from './Avatar';
import LockPicker from './LockPicker';

type AccessProps = {
    project: Project;
    onChange: (project: Project) => void;
};

function reason(problem: unknown, fallback: string) {
    return problem instanceof Error ? problem.message : fallback;
}

// Does one change to a project and hands back the project as it now is, or says why it could not be done
function useChange(onChange: (project: Project) => void) {
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState('');

    async function act(work: () => Promise<Project>, fallback: string) {
        setBusy(true);
        setError('');

        try {
            onChange(await work());
        } catch (problem) {
            setError(reason(problem, fallback));
        } finally {
            setBusy(false);
        }
    }

    return { busy, error, act };
}

// Which agents are let into a project. Letting one in asks first and says what it will be able to do
export function ProjectAgents({ project, agents, onChange }: AccessProps & { agents: Agent[] }) {
    const [asking, setAsking] = useState<Agent | null>(null);  // the agent the "let it in?" question is about
    const { busy, error, act } = useChange(onChange);
    const inside = new Set(project.agents.map(agent => agent.id));

    return (
        <section className="accessView" aria-label="Agents in this project">
            <p className="codeHint">An agent that is let in works on the real files in this folder. It can reach nothing outside it.</p>
            {error && <div className="agentError" role="alert">{error}</div>}
            <div className="accessList">
                {agents.map(agent => (
                    <div key={agent.id} className="accessRow">
                        <Avatar name={agent.name} headshot={agent.headshot} size={1.75} />
                        <div className="accessText">
                            <div className="accessName">{agent.name}</div>
                            <div className="accessNote">{inside.has(agent.id) ? 'In this project' : agent.model_id}</div>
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
                {agents.length === 0 && <div className="codeNone">No agents yet. Create one on the Agents page.</div>}
            </div>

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
        </section>
    );
}

// What no agent may change in a project
export function ProjectLocks({ project, onChange }: AccessProps) {
    const [choosing, setChoosing] = useState(false);
    const { busy, error, act } = useChange(onChange);

    return (
        <section className="accessView" aria-label="Locked files">
            <p className="codeHint">Agents can read what is locked. They can never change, move or delete it, with any tool or command.</p>
            <button type="button" className="primaryButton" disabled={project.missing} onClick={() => setChoosing(true)}>
                <Lock size={16} />
                Choose what to lock
            </button>
            {error && <div className="agentError" role="alert">{error}</div>}
            <div className="accessList">
                {project.locked.map(item => (
                    <div key={item.path} className="accessRow">
                        <Lock size={14} />
                        <div className="accessText">
                            <div className="accessName path" title={item.path}>{item.path}</div>
                            {item.missing && <div className="accessNote">Missing</div>}
                        </div>
                        <button
                            type="button" className="secondaryButton" disabled={busy} aria-label={`Unlock ${item.path}`}
                            onClick={() => act(() => setProjectLocks(project.id, project.locked.filter(other => other.path !== item.path).map(other => other.path)), 'Could not change what is locked.')}
                        >
                            Unlock
                        </button>
                    </div>
                ))}
                {project.locked.length === 0 && <div className="codeNone">Nothing is locked.</div>}
            </div>

            {choosing && <LockPicker project={project} onChange={onChange} onClose={() => setChoosing(false)} />}
        </section>
    );
}
