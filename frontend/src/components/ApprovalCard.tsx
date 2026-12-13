import { Check, X } from 'lucide-react';
import type { Approval } from '../api';
import Avatar from './Avatar';
import { plainTool } from './ActivityLine';

type Value = Approval['arguments'][string];

const ACTIONS: Record<string, string> = {
    write_file: 'write a file',
    open_pull_request: 'open a pull request',
    run_command: 'run a command',
    recruit_helper: 'delegate a task',
    assign_part: 'assign a part to a builder',
    keep_spending: 'keep spending on this job',
    propose_images: 'generate images for this job',
    propose_workflow: 'follow this workflow for the job',
    complete_phase: 'finish a phase',
};

// What each detail of a call is called on the card, where the plain name would not say enough
const FIELDS: Record<string, Record<string, string>> = {
    recruit_helper: { role: 'Specialist' },
    assign_part: { name: 'Part', check: 'Check command' },
    keep_spending: { spent_so_far: 'Spent so far', asked_every: 'You asked to be asked every' },
    propose_images: { count: 'Up to', purpose: 'What for' },
    propose_workflow: { name: 'Workflow', max_changed_lines: 'Most lines it may change' },
    complete_phase: { summary: 'What was done' },
};

type ApprovalCardProps = {
    agentName: string;
    agentId?: string;
    headshot?: string;
    approval: Approval;
    onAnswer: (approval: Approval, approved: boolean, remember?: boolean) => void;
};

function label(tool: string, key: string) {
    const text = FIELDS[tool]?.[key] ?? key.replace(/_/g, ' ');
    return text.charAt(0).toUpperCase() + text.slice(1);
}

const GATES: Record<string, string> = {
    approval: 'Then waits for your approval',
    command: 'Then this must succeed:',
};

type ProposedPhase = { name?: string; instructions?: string; gate?: string; command?: string };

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

export default function ApprovalCard({ agentName, agentId = '', headshot = '', approval, onAnswer }: ApprovalCardProps) {
    const action = ACTIONS[approval.tool] ?? `use ${plainTool(approval.tool)}`;
    const replaces = approval.tool === 'write_file' && approval.arguments.overwrite === true;
    const proposed = approval.tool === 'propose_workflow';
    const phases = (proposed && phasesOf(approval.arguments.phases)) || [];
    const assumptions = proposed ? listOf(approval.arguments.assumptions) : [];
    const made = approval.tool === 'complete_phase' ? listOf(approval.arguments.made) : [];
    const pictures = made.filter(path => PICTURE.test(path));
    const files = made.filter(path => !PICTURE.test(path));
    const hidden = proposed
        ? [...(phases.length > 0 ? ['phases'] : []), ...(Number(approval.arguments.max_changed_lines) > 0 ? [] : ['max_changed_lines']), 'assumptions']
        : ['made'];
    const details = Object.entries(approval.arguments)
        .filter(([key]) => !hidden.includes(key))
        .map(([key, value]) => ({ key, text: shown(value) }))
        .filter(detail => detail.text !== '');

    return (
        <div className="approvalCard" role="group" aria-label="Approval needed">
            <div className="approvalHeader">
                <Avatar name={agentName} headshot={headshot} size={2} />
                <div className="approvalTitle">{agentName} wants to {action}</div>
                <span className="approvalBadge">Needs approval</span>
            </div>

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
                <div className="approvalNote">Look at what was made before you approve. Deny sends it back to this phase.</div>
            )}

            {phases.length > 0 && (
                <ol className="approvalPhases" aria-label="Phases">
                    {phases.map((phase, index) => (
                        <li key={index}>
                            <div className="approvalPhaseName">{phase.name}</div>
                            <div className="approvalPhaseText">{phase.instructions}</div>
                            {phase.gate && GATES[phase.gate] && (
                                <div className="approvalPhaseGate">
                                    {GATES[phase.gate]}{phase.gate === 'command' && <code> {phase.command}</code>}
                                </div>
                            )}
                        </li>
                    ))}
                </ol>
            )}
            {proposed && (
                <div className="approvalNote">Once approved, the job follows these phases in order. It cannot skip a phase, a check or an approval.</div>
            )}

            {replaces && <div className="approvalWarning">This replaces the file if it already exists.</div>}
            {approval.tool === 'run_command' && (
                approval.arguments.network === true
                    ? <div className="approvalWarning">This command can reach the internet. It still runs in a sandbox that only sees the workspace folder.</div>
                    : <div className="approvalNote">Runs in a Docker sandbox with no internet. It only sees the workspace folder.</div>
            )}
            {approval.tool === 'open_pull_request' && (
                <div className="approvalNote">This creates a new branch and a pull request. Nothing is merged: you decide that on GitHub.</div>
            )}
            {approval.tool === 'recruit_helper' && (
                <div className="approvalNote">A helper agent does this task and reports back. It works under the same limits as this job.</div>
            )}
            {approval.tool === 'propose_images' && (
                <div className="approvalNote">Once approved, images are made without asking again, up to that number and never past it. Each one is charged to this job.</div>
            )}
            {approval.tool === 'keep_spending' && (
                <div className="approvalNote">Deny stops the job here. Its work is saved, so it can be resumed later.</div>
            )}
            {approval.tool === 'assign_part' && (
                <div className="approvalNote">A builder works on a copy of the project. Its work is merged only if it passes the check.</div>
            )}

            <div className="approvalActions">
                <button type="button" className="secondaryButton" onClick={() => onAnswer(approval, false)}>
                    <X size={16} />
                    Deny
                </button>
                {approval.can_remember && (
                    <button type="button" className="secondaryButton" title="Stops asking for this kind of action until this run ends" onClick={() => onAnswer(approval, true, true)}>
                        <Check size={16} />
                        Approve for this run
                    </button>
                )}
                <button type="button" className="primaryButton" onClick={() => onAnswer(approval, true)}>
                    <Check size={16} />
                    Approve
                </button>
            </div>
        </div>
    );
}
