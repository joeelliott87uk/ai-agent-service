import { money } from '../api';
import type { TeamPart } from '../api';

const LABELS: Record<TeamPart['status'], string> = {
    building: 'Building',
    checking: 'Being checked',
    merged: 'Merged',
    failed: 'Failed',
    conflict: 'Not merged',
    interrupted: 'Interrupted',
    blocked: 'Blocked',
};

// The team's task board: every part of the job, who has which files, and how each part stands
export default function TeamBoard({ parts, pinned = false }: { parts: TeamPart[]; pinned?: boolean }) {
    if (parts.length === 0) return null;

    return (
        <ul className={`teamBoard ${pinned ? 'pinned' : ''}`} data-testid="teamBoard" aria-label="Team task board">
            {parts.map(part => (
                <li key={part.name} className="teamPart" title={part.note || undefined}>
                    <span className={`teamStatus ${part.status}`}>{LABELS[part.status] ?? part.status}</span>
                    <strong>{part.name}</strong>
                    <span className="teamFiles">{part.files.join(', ')}</span>
                    {part.dollars > 0 && <span className="teamCost">{money(part.dollars)}</span>}
                </li>
            ))}
        </ul>
    );
}
