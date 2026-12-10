import { Check, X } from 'lucide-react';
import type { Approval } from '../api';

const ACTIONS: Record<string, string> = {
    write_file: 'write a file',
    open_pull_request: 'open a pull request',
    run_command: 'run a command',
};

type ApprovalCardProps = {
    agentName: string;
    approval: Approval;
    onAnswer: (approval: Approval, approved: boolean, remember?: boolean) => void;
};

function label(key: string) {
    const text = key.replace(/_/g, ' ');
    return text.charAt(0).toUpperCase() + text.slice(1);
}

function isLong(value: string | number | boolean) {
    return typeof value === 'string' && (value.length > 80 || value.includes('\n'));
}

export default function ApprovalCard({ agentName, approval, onAnswer }: ApprovalCardProps) {
    const action = ACTIONS[approval.tool] ?? `use ${approval.tool}`;
    const replaces = approval.tool === 'write_file' && approval.arguments.overwrite === true;

    return (
        <div className="approvalCard" role="group" aria-label="Approval needed">
            <div className="approvalTitle">{agentName} wants to {action}</div>

            <div className="approvalDetails">
                {Object.entries(approval.arguments).map(([key, value]) => (
                    <div key={key} className="approvalDetail">
                        <div className="approvalKey">{label(key)}</div>
                        {isLong(value)
                            ? <pre className="approvalPre">{String(value)}</pre>
                            : <div className="approvalValue">{typeof value === 'boolean' ? (value ? 'Yes' : 'No') : String(value)}</div>}
                    </div>
                ))}
            </div>

            {replaces && <div className="approvalWarning">This replaces the file if it already exists.</div>}
            {approval.tool === 'run_command' && (
                approval.arguments.network === true
                    ? <div className="approvalWarning">This command can reach the internet. It still runs in a sandbox that only sees the workspace folder.</div>
                    : <div className="approvalNote">Runs in a Docker sandbox with no internet. It only sees the workspace folder.</div>
            )}
            {approval.tool === 'open_pull_request' && (
                <div className="approvalNote">This creates a new branch and a pull request. Nothing is merged: you decide that on GitHub.</div>
            )}

            <div className="approvalActions">
                <button type="button" className="secondaryButton" onClick={() => onAnswer(approval, false)}>
                    <X size={16} />
                    Deny
                </button>
                {approval.can_remember && <button type="button" className="secondaryButton" title="Stops asking for this kind of action until this run ends" onClick={() => onAnswer(approval, true, true)}><Check size={16} />Approve for this run</button>}<button type="button" className="primaryButton" onClick={() => onAnswer(approval, true)}>
                    <Check size={16} />
                    Approve
                </button>
            </div>
        </div>
    );
}