import { useEffect, useState } from 'react';
import { ArrowDown, ArrowLeft, ArrowUp, GripVertical, Pencil, Plus, Trash2 } from 'lucide-react';
import { deleteWorkflow, saveWorkflow } from '../api';
import type { Gate, NewWorkflow, Phase, Workflow } from '../api';

const MAX_PHASES = 20;
const LIMIT_MAX = 2000;  // the top of the change-limit slider. 0 on the slider means no limit
const LIMIT_STEP = 50;

type Props = {
    workflows: Workflow[];
    onChange: (workflows: Workflow[]) => void;
    onClose: () => void;
};

// What the form is doing: nothing (the list is showing), making a new workflow, or changing the one with this id
type Editing = null | 'new' | string;

function blankPhase(): Phase {
    return { name: '', instructions: '', gate: 'none', command: null };
}

function blank(): NewWorkflow {
    return { name: '', description: '', scope: null, phases: [blankPhase()], max_changed_lines: null };
}

const GATES: Record<Gate, string> = {
    none: 'No gate (proceed immediately)',
    approval: 'User approval required',
    command: 'Run verification command (must pass)',
};

export default function WorkflowsModal({ workflows, onChange, onClose }: Props) {
    const [editing, setEditing] = useState<Editing>(workflows.length === 0 ? 'new' : null);
    const [draft, setDraft] = useState<NewWorkflow>(blank());
    const [dragging, setDragging] = useState<number | null>(null);
    const [error, setError] = useState('');
    const [saving, setSaving] = useState(false);

    useEffect(() => {
        function handleKey(e: KeyboardEvent) {
            if (e.key === 'Escape') onClose();
        }
        window.addEventListener('keydown', handleKey);
        return () => window.removeEventListener('keydown', handleKey);
    }, [onClose]);

    function open(workflow: Workflow | null) {
        setEditing(workflow ? workflow.id : 'new');
        setDraft(workflow ?? blank());
        setError('');
    }

    function backToList() {
        setEditing(null);
        setError('');
    }

    function setPhase(index: number, changes: Partial<Phase>) {
        setDraft(prev => ({ ...prev, phases: prev.phases.map((phase, i) => (i === index ? { ...phase, ...changes } : phase)) }));
    }

    function movePhase(from: number, to: number) {
        if (from === to || to < 0 || to >= draft.phases.length) return;

        setDraft(prev => {
            const phases = [...prev.phases];
            const [moved] = phases.splice(from, 1);
            phases.splice(to, 0, moved);
            return { ...prev, phases };
        });
    }

    async function handleSave(e: React.FormEvent) {
        e.preventDefault();
        setSaving(true);
        setError('');

        try {
            const id = editing !== 'new' && editing !== null ? editing : undefined;
            const saved = await saveWorkflow({ ...draft, scope: draft.scope?.trim() || null, max_changed_lines: draft.max_changed_lines || null }, id);
            onChange(id ? workflows.map(w => (w.id === saved.id ? saved : w)) : [...workflows, saved]);
            setEditing(null);
        } catch (problem) {
            setError(problem instanceof Error ? problem.message : 'Could not save the workflow');
        } finally {
            setSaving(false);
        }
    }

    async function handleDelete(workflow: Workflow) {
        setError('');

        try {
            await deleteWorkflow(workflow.id);
            onChange(workflows.filter(w => w.id !== workflow.id));
        } catch (problem) {
            setError(problem instanceof Error ? problem.message : 'Could not delete the workflow');
        }
    }

    if (editing === null) {
        return (
            <div className="modalOverlay" onMouseDown={e => { if (e.target === e.currentTarget) onClose(); }}>
                <div className="modal wide" role="dialog" aria-modal="true" aria-label="Workflows">
                    <div className="modalTitleRow">
                        <h2>Workflows</h2>
                        <button type="button" className="primaryButton" onClick={() => open(null)}><Plus size={14} /> New workflow</button>
                    </div>
                    <p className="headshotHint">
                        A workflow is the structure an agent follows: phases done in order, one at a time, with a gate before the next where you want one.
                    </p>

                    {error && <div className="agentError">{error}</div>}

                    <ul className="workflowList">
                        {workflows.map(workflow => (
                            <li key={workflow.id} className="workflowRow">
                                <div className="workflowRowText">
                                    <strong>{workflow.name}</strong>
                                    <span className="headshotHint">
                                        {workflow.phases.length} phase{workflow.phases.length === 1 ? '' : 's'}: {workflow.phases.map(phase => phase.name).join(' → ')}
                                    </span>
                                </div>
                                <button type="button" className="iconButton" aria-label={`Edit ${workflow.name}`} onClick={() => open(workflow)}><Pencil size={16} /></button>
                                <button type="button" className="iconButton" aria-label={`Delete ${workflow.name}`} onClick={() => handleDelete(workflow)}><Trash2 size={16} /></button>
                            </li>
                        ))}
                    </ul>

                    <div className="modalActions">
                        <button type="button" className="secondaryButton" onClick={onClose}>Close</button>
                    </div>
                </div>
            </div>
        );
    }

    const title = editing === 'new' ? 'Create workflow' : 'Edit workflow';

    return (
        <div className="modalOverlay" onMouseDown={e => { if (e.target === e.currentTarget) onClose(); }}>
            <div className="modal wide workflowModal" role="dialog" aria-modal="true" aria-label={title}>
                <div className="modalTitleRow">
                    <h2>{title}</h2>
                    {workflows.length > 0 && (
                        <button type="button" className="secondaryButton" onClick={backToList}><ArrowLeft size={14} /> All workflows</button>
                    )}
                </div>

                <form className="agentForm workflowForm" onSubmit={handleSave}>
                    <div className="workflowScroll">
                        <label>
                            Name
                            <input value={draft.name} maxLength={80} onChange={e => setDraft({ ...draft, name: e.target.value })} required />
                        </label>
                        <label>
                            Scope (optional)
                            <input
                                value={draft.scope ?? ''}
                                maxLength={2000}
                                placeholder="What the job may and may not touch, for example: only files under app/"
                                onChange={e => setDraft({ ...draft, scope: e.target.value })}
                            />
                        </label>

                        <label>
                            Change limit: {draft.max_changed_lines ? `${draft.max_changed_lines} lines` : 'no limit'}
                            <input
                                type="range"
                                className="limitSlider"
                                min={0}
                                max={LIMIT_MAX}
                                step={LIMIT_STEP}
                                value={Math.min(draft.max_changed_lines ?? 0, LIMIT_MAX)}
                                aria-label="Change limit"
                                onChange={e => setDraft({ ...draft, max_changed_lines: Number(e.target.value) || null })}
                            />
                            <span className="headshotHint">
                                The most lines a job may add and remove in total, so a small fix cannot turn into a rewrite. It can be changed for one job from the message box.
                            </span>
                        </label>

                        {draft.phases.map((phase, index) => (
                            <section
                                key={index}
                                role="group"
                                aria-label={`Phase ${index + 1}`}
                                className={`phaseCard ${dragging === index ? 'dragging' : ''}`}
                                draggable
                                onDragStart={() => setDragging(index)}
                                onDragOver={e => e.preventDefault()}
                                onDrop={e => {
                                    e.preventDefault();
                                    if (dragging !== null) movePhase(dragging, index);
                                    setDragging(null);
                                }}
                                onDragEnd={() => setDragging(null)}
                            >
                                <header className="phaseCardHeader">
                                    <GripVertical size={14} className="phaseGrip" aria-hidden="true" />
                                    <span className="phaseBadge">Phase {index + 1}</span>
                                    <span className="phaseCardButtons">
                                        <button type="button" className="iconButton" aria-label={`Move phase ${index + 1} up`} disabled={index === 0} onClick={() => movePhase(index, index - 1)}>
                                            <ArrowUp size={16} />
                                        </button>
                                        <button type="button" className="iconButton" aria-label={`Move phase ${index + 1} down`} disabled={index === draft.phases.length - 1} onClick={() => movePhase(index, index + 1)}>
                                            <ArrowDown size={16} />
                                        </button>
                                        <button
                                            type="button"
                                            className="iconButton"
                                            aria-label={`Remove phase ${index + 1}`}
                                            disabled={draft.phases.length === 1}
                                            onClick={() => setDraft({ ...draft, phases: draft.phases.filter((_, i) => i !== index) })}
                                        >
                                            <Trash2 size={16} />
                                        </button>
                                    </span>
                                </header>
                                <label>
                                    Phase name
                                    <input value={phase.name} maxLength={80} placeholder="Plan" onChange={e => setPhase(index, { name: e.target.value })} required />
                                </label>
                                <label>
                                    Instructions
                                    <textarea
                                        value={phase.instructions}
                                        maxLength={4000}
                                        placeholder="What the agent should do in this phase"
                                        onChange={e => setPhase(index, { instructions: e.target.value })}
                                        required
                                    />
                                </label>
                                <label>
                                    Gate before the next phase
                                    <select value={phase.gate} onChange={e => setPhase(index, { gate: e.target.value as Gate, command: e.target.value === 'command' ? phase.command ?? '' : null })}>
                                        {(Object.keys(GATES) as Gate[]).map(gate => <option key={gate} value={gate}>{GATES[gate]}</option>)}
                                    </select>
                                </label>
                                {phase.gate === 'command' && (
                                    <label>
                                        Verification command (runs in the sandbox, must exit with code 0)
                                        <input value={phase.command ?? ''} maxLength={2000} placeholder="python3 -m pytest" onChange={e => setPhase(index, { command: e.target.value })} required />
                                    </label>
                                )}
                            </section>
                        ))}

                        <button
                            type="button"
                            className="secondaryButton"
                            disabled={draft.phases.length >= MAX_PHASES}
                            onClick={() => setDraft({ ...draft, phases: [...draft.phases, blankPhase()] })}
                        >
                            <Plus size={14} /> Add a phase
                        </button>
                    </div>

                    <div className="workflowFooter">
                        {error && <div className="agentError">{error}</div>}
                        <div className="modalActions">
                            <button type="button" className="secondaryButton" onClick={onClose}>Close</button>
                            <button type="submit" className="primaryButton" disabled={saving}>{editing === 'new' ? 'Create workflow' : 'Save changes'}</button>
                        </div>
                    </div>
                </form>
            </div>
        </div>
    );
}
