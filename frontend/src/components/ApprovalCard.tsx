import { useState } from 'react';
import { Check, X } from 'lucide-react';
import { givePictures } from '../api';
import type { Approval, PhaseEdit } from '../api';
import Avatar from './Avatar';
import { plainTool } from './ActivityLine';

type Value = Approval['arguments'][string];

const ACTIONS: Record<string, string> = {
    write_file: 'write a file',
    open_pull_request: 'open a pull request',
    run_command: 'run a command',
    server_command: 'run a command on your live server',
    recruit_helper: 'delegate a task',
    assign_part: 'assign a part to a builder',
    keep_spending: 'keep spending on this job',
    propose_images: 'generate images for this job',
    propose_workflow: 'follow this workflow for the job',
    complete_phase: 'finish a phase',
    ask_owner: 'go ahead with this',
    run_project_tests: 'run the project\'s tests',
    close_with_findings: 'close a phase with findings still open',
};

// What each detail of a call is called on the card, where the plain name would not say enough
const FIELDS: Record<string, Record<string, string>> = {
    recruit_helper: { role: 'Specialist' },
    assign_part: { name: 'Part', check: 'Check command' },
    keep_spending: { spent_so_far: 'Spent so far', asked_every: 'You asked to be asked every' },
    propose_images: { count: 'Up to', purpose: 'What for' },
    propose_workflow: { name: 'Workflow', max_changed_lines: 'Most lines it may change' },
    complete_phase: { summary: 'What was done', phase: 'Phase' },
    ask_owner: { what: 'What', why: 'Why' },
};

type ApprovalCardProps = {
    agentName: string;
    agentId?: string;
    headshot?: string;
    approval: Approval;
    onAnswer: (approval: Approval, approved: boolean, remember?: boolean, more?: { reason?: string; edits?: PhaseEdit[] }) => void;
    onReview?: () => void;  // opens what the agent changed, for a card that asks for a phase's work to be approved
    waiting?: number;  // how many cards are waiting in all, this one included. The page shows them one at a time
};

function label(tool: string, key: string) {
    const text = FIELDS[tool]?.[key] ?? key.replace(/_/g, ' ');
    return text.charAt(0).toUpperCase() + text.slice(1);
}

const GATES: Record<string, string> = {
    approval: 'Then waits for your approval',
    command: 'Then this must succeed:',
};

type ProposedPhase = { name?: string; instructions?: string; gate?: string; command?: string; checks?: string[]; look?: boolean; review?: boolean; handover_command?: string | null; handover_port?: number | null };

// The phases of a proposed workflow. The server may send them as a list, or as text: one block of JSON per phase.
// Returns null when they cannot be read, and then the card shows the text as it came, so nothing is ever hidden
function phasesOf(value: Value): ProposedPhase[] | null {
    if (Array.isArray(value)) return value.every(item => typeof item === 'object') ? value as ProposedPhase[] : null;
    if (typeof value !== 'string') return null;

    try {
        const parsed = JSON.parse(`[${value.replace(/\}\s*\n\s*\n\s*\{/g, '},{')}]`);
        return Array.isArray(parsed) && parsed.every(item => item && typeof item === 'object') ? parsed : null;
    } catch {
        return null;
    }
}

// What a proposed job's look is built from. The server sends it as an object or as that object in text
function designOf(value: Value): { basis: string; references: string[] } | null {
    let design: unknown = value;

    if (typeof value === 'string') {
        try { design = JSON.parse(value); } catch { return value.trim() ? { basis: value.trim(), references: [] } : null; }
    }

    if (!design || typeof design !== 'object' || Array.isArray(design)) return null;

    const { basis, references } = design as { basis?: unknown; references?: unknown };
    const found = { basis: typeof basis === 'string' ? basis.trim() : '', references: Array.isArray(references) ? references.filter((item): item is string => typeof item === 'string' && item.trim() !== '') : [] };

    return found.basis || found.references.length ? found : null;
}

// A picture file as the text the server takes
function asData(file: File): Promise<{ name: string; data: string }> {
    return new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve({ name: file.name, data: String(reader.result) });
        reader.onerror = () => reject(new Error(`Could not read ${file.name}`));
        reader.readAsDataURL(file);
    });
}

// A list the server sent as a real list, or as text with a blank line between items
function listOf(value: Value): string[] {
    if (Array.isArray(value)) return value.filter((item): item is string => typeof item === 'string' && item.trim() !== '');
    if (typeof value !== 'string') return [];
    return value.split(/\n\s*\n/).map(item => item.trim()).filter(Boolean);
}

const PICTURE = /\.(png|jpe?g|webp|gif|svg)$/i;

function fileLink(agentId: string, path: string) {
    return `/api/agents/${agentId}/files/download?path=${encodeURIComponent(path).replace(/%2F/g, '/')}`;
}

function shown(value: Value) {
    if (Array.isArray(value)) return value.filter(item => typeof item === 'string').join(', ');
    if (typeof value === 'boolean') return value ? 'Yes' : 'No';
    return value === null || value === undefined ? '' : String(value).trim();
}

function isLong(text: string) {
    return text.length > 80 || text.includes('\n');
}

export default function ApprovalCard({ agentName, agentId = '', headshot = '', approval, onAnswer, onReview, waiting = 1 }: ApprovalCardProps) {
    const who = approval.worker || agentName;  // a helper's or builder's card carries its own name
    const [given, setGiven] = useState<string[]>([]);  // the user's own pictures added on this card
    const [giving, setGiving] = useState(false);
    const [giveError, setGiveError] = useState('');
    const [over, setOver] = useState(false);
    const [denying, setDenying] = useState(false);  // the reason for a no is being written
    const [reason, setReason] = useState('');
    const [edits, setEdits] = useState<Record<number, PhaseEdit>>({});  // the user's changes to a proposed workflow's phases, by phase
    const [editing, setEditing] = useState<number | null>(null);  // the phase whose name and instructions are being rewritten
    const pushesTo = approval.tool === 'run_command' && typeof approval.arguments.pushes_directly_to === 'string' ? approval.arguments.pushes_directly_to : '';
    const onServer = approval.tool === 'server_command';
    const action = pushesTo ? `push directly to ${pushesTo}` : ACTIONS[approval.tool] ?? `use ${plainTool(approval.tool)}`;
    const replaces = approval.tool === 'write_file' && approval.arguments.overwrite === true;
    const proposed = approval.tool === 'propose_workflow';
    const phases = (proposed && phasesOf(approval.arguments.phases)) || [];
    const assumptions = proposed ? listOf(approval.arguments.assumptions) : [];
    const made = approval.tool === 'complete_phase' ? listOf(approval.arguments.made) : [];
    const pictures = made.filter(path => PICTURE.test(path));
    const files = made.filter(path => !PICTURE.test(path));
    const hidden = proposed
        ? [...(phases.length > 0 ? ['phases'] : []), ...(Number(approval.arguments.max_changed_lines) > 0 ? [] : ['max_changed_lines']), 'assumptions', 'design']
        : ['made', 'pushes_directly_to'];
    const details = Object.entries(approval.arguments)
        .filter(([key]) => !hidden.includes(key))
        .map(([key, value]) => ({ key, text: shown(value) }))
        .filter(detail => detail.text !== '');

    const design = proposed ? designOf(approval.arguments.design) : null;
    // Only what really differs from what was proposed is sent: a phase taken out, a new name or instructions, or a
    // review stop turned on or off
    const changed = Object.values(edits).filter(edit => {
        const phase = phases[edit.index];

        return phase && (edit.remove
            || (edit.name !== undefined && edit.name.trim() !== '' && edit.name.trim() !== phase.name)
            || (edit.instructions !== undefined && edit.instructions.trim() !== '' && edit.instructions.trim() !== phase.instructions)
            || (edit.review !== undefined && edit.review !== (phase.gate === 'approval')));
    });

    const reasoned = proposed || approval.tool === 'complete_phase';  // a plan or a finished step: a no to one of these is asked what should change, since the agent goes back to it

    function change(index: number, next: Partial<PhaseEdit>) {
        setEdits(now => ({ ...now, [index]: { ...now[index], index, ...next } }));
    }

    async function give(list: FileList | File[] | null) {
        const chosen = Array.from(list ?? []).filter(file => file.type.startsWith('image/'));

        if (chosen.length === 0) return;

        setGiving(true);
        setGiveError('');

        try {
            const saved = await givePictures(approval.id, await Promise.all(chosen.map(asData)));
            setGiven(before => [...before, ...saved]);
        } catch (error) {
            setGiveError(error instanceof Error ? error.message : 'Could not add those pictures');
        } finally {
            setGiving(false);
        }
    }

    return (
        <div className="approvalCard" role="group" aria-label="Approval needed">
            <div className="approvalHeader">
                <Avatar name={agentName} headshot={headshot} size={2} />
                <div className="approvalTitle">{who} wants to {action}</div>
                {waiting > 1 && <span className="approvalQueue">1 of {waiting} waiting</span>}
                <span className={`approvalBadge ${pushesTo || onServer ? 'danger' : ''}`}>{pushesTo ? 'Direct push' : onServer ? 'Live server' : 'Needs approval'}</span>
            </div>

            {approval.tool === 'close_with_findings' && (
                <div className="approvalNote">
                    The checks on this phase still have these open. Approve to close the phase anyway: they are kept in the findings document as a job of their own.
                    Deny to have them fixed first.
                </div>
            )}

            {pushesTo && (
                <div className="approvalWarning" role="alert">
                    This pushes straight to <strong>{pushesTo}</strong> on GitHub, with no pull request and no review. Whatever is served from it changes as soon as you approve.
                    Deny, and ask for a pull request, if that is not what you want.
                </div>
            )}

            {details.length > 0 && (
                <div className="approvalDetails">
                    {details.map(({ key, text }) => (
                        <div key={key} className={`approvalDetail ${isLong(text) ? 'long' : ''}`}>
                            <div className="approvalKey">{label(approval.tool, key)}</div>
                            {isLong(text)
                                ? <pre className="approvalPre">{text}</pre>
                                : <div className="approvalValue">{text}</div>}
                        </div>
                    ))}
                </div>
            )}

            {design && (
                <div className="approvalDetails" aria-label="Design">
                    {design.basis && (
                        <div className="approvalDetail long">
                            <div className="approvalKey">Design starts from</div>
                            <div className="approvalValue">{design.basis}</div>
                        </div>
                    )}
                    {design.references.length > 0 && (
                        <div className="approvalDetail long">
                            <div className="approvalKey">References it follows</div>
                            <div className="approvalValue">{design.references.join(', ')}</div>
                        </div>
                    )}
                </div>
            )}

            {assumptions.length > 0 && (
                <div className="approvalAssumptions" role="note" aria-label="Assumptions">
                    <div className="approvalAssumptionsTitle">It is assuming this. Deny if any of it is wrong.</div>
                    <ul>
                        {assumptions.map((text, index) => <li key={index}>{text}</li>)}
                    </ul>
                </div>
            )}

            {made.length > 0 && (
                <div className="approvalMade" aria-label="Made in this phase">
                    <div className="approvalKey">Made in this phase</div>
                    {agentId && pictures.length > 0 && (
                        <div className="approvalPictures">
                            {pictures.map(path => (
                                <a key={path} href={fileLink(agentId, path)} target="_blank" rel="noreferrer" title={path}>
                                    <img src={fileLink(agentId, path)} alt={path} loading="lazy" />
                                    <span>{path}</span>
                                </a>
                            ))}
                        </div>
                    )}
                    <ul className="approvalFiles">
                        {(agentId ? files : made).map(path => (
                            <li key={path}>
                                {agentId ? <a href={fileLink(agentId, path)} target="_blank" rel="noreferrer">{path}</a> : path}
                            </li>
                        ))}
                    </ul>
                </div>
            )}
            {approval.tool === 'complete_phase' && (
                <div className="approvalNote">
                    Look at what was made before you approve. Deny sends it back to this phase, with your reason.
                    {onReview && <button type="button" className="linkButton" onClick={onReview}>Review the changes</button>}
                </div>
            )}

            {phases.length > 0 && (
                <ol className="approvalPhases" aria-label="Phases">
                    {phases.map((phase, index) => (edits[index]?.remove ? (
                        <li key={index} className="approvalPhaseGone">
                            <div className="approvalPhaseName">{phase.name}</div>
                            <button type="button" className="linkButton" onClick={() => change(index, { remove: false })}>Put back</button>
                        </li>
                    ) : (
                        <li key={index}>
                            {editing === index ? (
                                <div className="approvalPhaseEdit">
                                    <input aria-label={`Name of phase ${index + 1}`} maxLength={80} value={edits[index]?.name ?? phase.name} onChange={e => change(index, { name: e.target.value })} />
                                    <textarea aria-label={`Instructions of phase ${index + 1}`} rows={3} maxLength={4000} value={edits[index]?.instructions ?? phase.instructions} onChange={e => change(index, { instructions: e.target.value })} />
                                    <button type="button" className="linkButton" onClick={() => setEditing(null)}>Done</button>
                                </div>
                            ) : (
                                <>
                                    <div className="approvalPhaseName">{edits[index]?.name?.trim() || phase.name}</div>
                                    <div className="approvalPhaseText">{edits[index]?.instructions?.trim() || phase.instructions}</div>
                                </>
                            )}
                            <div className="approvalPhaseTools">
                                <label title="When this phase is done the job stops, and carries on only when you have approved what it made">
                                    <input type="checkbox" checked={edits[index]?.review ?? phase.gate === 'approval'} onChange={e => change(index, { review: e.target.checked })} />
                                    Stop here for my review
                                </label>
                                {editing !== index && <button type="button" className="linkButton" onClick={() => setEditing(index)}>Edit</button>}
                                {phases.length - Object.values(edits).filter(edit => edit.remove).length > 1 && <button type="button" className="linkButton" aria-label={`Remove phase ${index + 1}`} onClick={() => change(index, { remove: true })}>Remove</button>}
                            </div>
                            {(edits[index]?.review ?? phase.gate === 'approval') ? (
                                <div className="approvalPhaseGate">{GATES.approval}</div>
                            ) : phase.gate === 'command' && (
                                <div className="approvalPhaseGate">{GATES.command}<code> {phase.command}</code></div>
                            )}
                            {(phase.checks ?? []).map((check, at) => (
                                <div className="approvalPhaseGate" key={at}>Must pass:<code> {check}</code></div>
                            ))}
                            {phase.look && <div className="approvalPhaseGate">The pages must be looked at in the browser, and pass a design critic</div>}
                            {phase.review && <div className="approvalPhaseGate">An independent security review must leave nothing open</div>}
                            {phase.handover_command && <div className="approvalPhaseGate">Must start from a clean folder with:<code> {phase.handover_command}</code></div>}
                        </li>
                    )))}
                </ol>
            )}
            {proposed && (
                <div className="approvalNote">Once approved, the job follows these phases in order. It cannot skip a phase, a check or an approval. Change a phase here before you approve, or deny and say what the plan should be.</div>
            )}

            {replaces && <div className="approvalWarning">This replaces the file if it already exists.</div>}
            {approval.tool === 'run_command' && (
                approval.arguments.network === true
                    ? <div className="approvalWarning">This command can reach the internet. It still runs in a sandbox that only sees the workspace folder.</div>
                    : <div className="approvalNote">Runs in a Docker sandbox with no internet. It only sees the workspace folder.</div>
            )}
            {onServer && <div className="approvalWarning">This runs on your own server over SSH, not in the sandbox. Whatever it changes is changed for real.</div>}
            {approval.tool === 'open_pull_request' && (
                <div className="approvalNote">This creates a new branch and a pull request. Nothing is merged: you decide that on GitHub.</div>
            )}
            {approval.tool === 'recruit_helper' && (
                <div className="approvalNote">A helper agent does this task and reports back. It works under the same limits as this job.</div>
            )}
            {approval.tool === 'propose_images' && (
                <>
                    <label
                        className={`approvalDrop ${over ? 'over' : ''}`}
                        onDragOver={event => { event.preventDefault(); setOver(true); }}
                        onDragLeave={() => setOver(false)}
                        onDrop={event => { event.preventDefault(); setOver(false); give(event.dataTransfer.files); }}
                    >
                        <input type="file" accept="image/*" multiple hidden aria-label="Add your own photographs and logo" onChange={event => { give(event.target.files); event.target.value = ''; }} />
                        {giving ? 'Adding…' : 'Drop your own photographs and logo here, or click to choose. They are used in place of made ones and cost nothing.'}
                    </label>
                    {given.length > 0 && <div className="approvalGiven" aria-label="Your pictures">Added: {given.map(path => path.split('/').pop()).join(', ')}</div>}
                    {giveError && <div className="approvalGiveError" role="alert">{giveError}</div>}
                    <div className="approvalNote">Once approved, images are made without asking again, up to that number and never past it. Each one is charged to this job.</div>
                </>
            )}
            {approval.tool === 'keep_spending' && (
                <div className="approvalNote">Deny stops the job here. Its work is saved, so it can be resumed later.</div>
            )}
            {approval.tool === 'assign_part' && (
                <div className="approvalNote">A builder works on a copy of the project. Its work is merged only if it passes the check.</div>
            )}

            {denying && reasoned && (
                <label className="approvalReason">
                    What should change? {agentName} is told this. Leave it empty to only say no.
                    <textarea autoFocus rows={2} maxLength={1000} aria-label="Why not" value={reason} onChange={e => setReason(e.target.value)} />
                </label>
            )}

            <div className="approvalActions">
                <button type="button" className="secondaryButton" onClick={() => (!reasoned ? onAnswer(approval, false) : denying ? (reason.trim() ? onAnswer(approval, false, false, { reason: reason.trim() }) : onAnswer(approval, false)) : setDenying(true))}>
                    <X size={16} />
                    {denying ? 'Send back' : 'Deny'}
                </button>
                {approval.can_remember && (
                    <button type="button" className="secondaryButton" title="Stops asking for this kind of action for the rest of this chat, including later messages and a job that is paused and carried on" onClick={() => onAnswer(approval, true, true)}>
                        <Check size={16} />
                        Approve for this chat
                    </button>
                )}
                <button type="button" className="primaryButton" onClick={() => (changed.length > 0 ? onAnswer(approval, true, false, { edits: changed }) : onAnswer(approval, true))}>
                    <Check size={16} />
                    {changed.length > 0 ? 'Approve with my changes' : 'Approve'}
                </button>
            </div>
        </div>
    );
}
