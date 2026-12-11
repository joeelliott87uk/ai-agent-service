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
};

// What each detail of a call is called on the card, where the plain name would not say enough
const FIELDS: Record<string, Record<string, string>> = {
    recruit_helper: { role: 'Specialist' },
    assign_part: { name: 'Part', check: 'Check command' },
    keep_spending: { spent_so_far: 'Spent so far', asked_every: 'You asked to be asked every' },
};

type ApprovalCardProps = {
    agentName: string;
    headshot?: string;
    approval: Approval;
    onAnswer: (approval: Approval, approved: boolean, remember?: boolean) => void;
};

function label(tool: string, key: string) {
    const text = FIELDS[tool]?.[key] ?? key.replace(/_/g, ' ');
    return text.charAt(0).toUpperCase() + text.slice(1);
}

function shown(value: Value) {
    if (Array.isArray(value)) return value.join(', ');
    if (typeof value === 'boolean') return value ? 'Yes' : 'No';
    return value === null || value === undefined ? '' : String(value).trim();
}

function isLong(text: string) {
    return text.length > 80 || text.includes('\n');
}

export default function ApprovalCard({ agentName, headshot = '', approval, onAnswer }: ApprovalCardProps) {
    const action = ACTIONS[approval.tool] ?? `use ${plainTool(approval.tool)}`;
    const replaces = approval.tool === 'write_file' && approval.arguments.overwrite === true;
    const details = Object.entries(approval.arguments)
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
