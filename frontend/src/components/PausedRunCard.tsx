import { Play, Trash2 } from 'lucide-react';
import { money } from '../api';
import type { PausedRun } from '../api';
import Avatar from './Avatar';

const GOAL_CHARS = 160;

type PausedRunCardProps = {
    agentName: string;
    headshot?: string;
    run: PausedRun;
    onResume: (run: PausedRun) => void;
    onDiscard: (run: PausedRun) => void;
};

function shortened(text: string) {
    const line = text.split(/\s+/).join(' ');

    return line.length <= GOAL_CHARS ? line : `${line.slice(0, GOAL_CHARS - 1).trimEnd()}…`;
}

export default function PausedRunCard({ agentName, headshot = '', run, onResume, onDiscard }: PausedRunCardProps) {
    return (
        <div className="approvalCard" role="group" aria-label="Paused run">
            <div className="approvalHeader">
                <Avatar name={agentName} headshot={headshot} size={2} />
                <div className="approvalTitle">{agentName}'s work is paused</div>
                <span className="approvalBadge">Paused</span>
            </div>

            <div className="approvalValue">{run.reason ?? 'The run stopped before it finished.'}</div>
            <div className="approvalNote">The task was: {shortened(run.goal)}</div>
            {run.spent != null && <div className="approvalNote">Spent so far: {money(run.spent)}</div>}
            <div className="approvalNote">Everything done so far is saved. Resuming carries on from the last saved step.</div>

            <div className="approvalActions">
                <button type="button" className="secondaryButton" onClick={() => onDiscard(run)}>
                    <Trash2 size={16} />
                    Discard
                </button>
                <button type="button" className="primaryButton" onClick={() => onResume(run)}>
                    <Play size={16} />
                    Resume
                </button>
            </div>
        </div>
    );
}
