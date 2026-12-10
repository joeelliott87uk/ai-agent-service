import { useEffect, useState } from 'react';
import { ArrowLeft, GitBranch, X } from 'lucide-react';
import { forkRun, getAgentRuns, getRunSteps, type Agent, type RunStep, type RunSummary } from '../api';
import { ago } from './MessageActions';

type RunsModalProps = {
    agent: Agent;
    agents: Agent[];
    onClose: () => void;
    onForked: (result: { agentId: string }) => void;
};

const STATUS_NAMES: Record<string, string> = {
    running: 'Running', paused: 'Paused', done: 'Finished', failed: 'Failed', stopped: 'Stopped',
};

// A step is shown as the model's move plus its results, so a branch always keeps whole moves
export type Move = { index: number; cut: number; text: string; tools: string[]; role: 'user' | 'assistant' };

export function movesOf(steps: RunStep[]): Move[] {
    const moves: Move[] = [];

    steps.forEach((step, i) => {
        if (step.role === 'tool') return;

        let cut = i;
        while (cut + 1 < steps.length && steps[cut + 1].role === 'tool') cut += 1;

        moves.push({ index: i, cut: steps[cut].step, text: step.text, tools: step.tools, role: step.role as 'user' | 'assistant' });
    });

    return moves;
}

export default function RunsModal({ agent, agents, onClose, onForked }: RunsModalProps) {
    const [runs, setRuns] = useState<RunSummary[] | null>(null);
    const [run, setRun] = useState<RunSummary | null>(null);
    const [steps, setSteps] = useState<RunStep[] | null>(null);
    const [cut, setCut] = useState<number | null>(null);
    const [targetId, setTargetId] = useState(agent.id);
    const [restoreFiles, setRestoreFiles] = useState(true);
    const [instruction, setInstruction] = useState('');
    const [error, setError] = useState('');
    const [busy, setBusy] = useState(false);
    const [done, setDone] = useState<{ files: string | null; agentName: string } | null>(null);

    const sameModel = agents.filter(a => a.model_id === agent.model_id);

    useEffect(() => {
        getAgentRuns(agent.id).then(setRuns).catch(() => setError('Could not load the runs.'));
    }, [agent.id]);

    useEffect(() => {
        function onKey(e: KeyboardEvent) {
            if (e.key === 'Escape') onClose();
        }

        document.addEventListener('keydown', onKey);
        return () => document.removeEventListener('keydown', onKey);
    }, [onClose]);

    async function open(item: RunSummary) {
        setRun(item);
        setSteps(null);
        setCut(null);
        setError('');

        try {
            setSteps(await getRunSteps(item.id));
        } catch {
            setError('Could not load the steps of that run.');
        }
    }

    async function branch() {
        if (!run || cut === null) return;

        setBusy(true);
        setError('');

        try {
            const result = await forkRun(run.id, { from_step: cut, agent_id: targetId, instruction: instruction.trim(), restore_files: restoreFiles });
            const target = agents.find(a => a.id === result.agent_id);
            setDone({ files: result.files, agentName: target?.name ?? 'the agent' });
            onForked({ agentId: result.agent_id });
        } catch (problem) {
            setError(problem instanceof Error ? problem.message : 'Could not create the branch.');
        } finally {
            setBusy(false);
        }
    }

    const moves = steps ? movesOf(steps) : [];

    return (
        <div className="modalOverlay" onMouseDown={e => { if (e.target === e.currentTarget) onClose(); }}>
            <div className="modal wide" role="dialog" aria-modal="true" aria-label={`${agent.name}'s runs`}>
                <div className="modalTitleRow">
                    <h2>
                        {run && !done && (
                            <button type="button" className="iconButton" aria-label="Back to runs" onClick={() => { setRun(null); setSteps(null); setError(''); }}>
                                <ArrowLeft size={16} />
                            </button>
                        )}
                        {done ? 'Branch created' : run ? 'Choose where to branch' : `${agent.name}'s runs`}
                    </h2>
                    <button type="button" className="iconButton" aria-label="Close" onClick={onClose}><X size={16} /></button>
                </div>

                {error && <p className="agentError">{error}</p>}

                {done && (
                    <div className="runBranchDone">
                        <p>A new attempt is saved as a paused run for {done.agentName}. Press Resume on its card to start it. The original run is unchanged.</p>
                        {done.files && <p className="agentMuted">{done.files}</p>}
                        <div className="modalActions">
                            <button type="button" className="primaryButton" onClick={onClose}>Done</button>
                        </div>
                    </div>
                )}

                {!done && !run && (
                    <ul className="runList">
                        {runs === null && !error && <li className="agentMuted">Loading…</li>}
                        {runs?.length === 0 && <li className="agentMuted">No runs yet. Every message you send starts one.</li>}
                        {runs?.map(item => (
                            <li key={item.id}>
                                <button type="button" className="runItem" onClick={() => open(item)}>
                                    <span className="runGoal">{item.goal}</span>
                                    <span className="runMeta">
                                        <span className="runStatus">{STATUS_NAMES[item.status] ?? item.status}</span>
                                        <span>{ago(item.updated_at, Date.now())}</span>
                                    </span>
                                </button>
                            </li>
                        ))}
                    </ul>
                )}

                {!done && run && (
                    <>
                        <p className="runHint">Pick the last step to keep. Everything after it is left behind in the original run.</p>
                        <ol className="stepList">
                            {steps === null && !error && <li className="agentMuted">Loading…</li>}
                            {moves.map(move => (
                                <li key={move.index}>
                                    <button
                                        type="button"
                                        className={`stepItem ${move.role}${cut === move.cut ? ' selected' : ''}`}
                                        aria-pressed={cut === move.cut}
                                        onClick={() => setCut(move.cut)}
                                    >
                                        <span className="stepWho">{move.role === 'user' ? 'You' : agent.name}</span>
                                        <span className="stepText">{move.text || (move.tools.length ? '' : '(no text)')}</span>
                                        {move.tools.length > 0 && <span className="stepTools">{move.tools.join(', ')}</span>}
                                    </button>
                                </li>
                            ))}
                        </ol>

                        <div className="agentForm runForm">
                            {sameModel.length > 1 && (
                                <label>
                                    Give the branch to
                                    <select value={targetId} onChange={e => setTargetId(e.target.value)}>
                                        {sameModel.map(a => <option key={a.id} value={a.id}>{a.name}{a.id === agent.id ? ' (same agent)' : ''}</option>)}
                                    </select>
                                </label>
                            )}
                            <label className="checkRow">
                                <input type="checkbox" checked={restoreFiles} onChange={e => setRestoreFiles(e.target.checked)} />
                                Put the files back as they were at that step
                            </label>
                            <label>
                                What should be done differently? (optional)
                                <textarea value={instruction} onChange={e => setInstruction(e.target.value)} placeholder="Try a simpler approach, use a different library…" />
                            </label>
                            <div className="modalActions">
                                <button type="button" className="secondaryButton" onClick={onClose}>Cancel</button>
                                <button type="button" className="primaryButton" disabled={cut === null || busy} onClick={branch}>
                                    <GitBranch size={16} /> {busy ? 'Creating…' : 'Create branch'}
                                </button>
                            </div>
                        </div>
                    </>
                )}
            </div>
        </div>
    );
}