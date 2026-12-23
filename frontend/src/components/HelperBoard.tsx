import { useState } from 'react';
import { money } from '../api';
import type { Helper } from '../api';
import { phraseForTool } from './ActivityLine';
import Markdown from './Markdown';

const STATES: Record<Helper['state'], string> = { working: 'Working', finished: 'Finished', stopped: 'Stopped', failed: 'Failed' };

function clock(seconds: number) {
    const minutes = Math.floor(seconds / 60);
    return minutes > 0 ? `${minutes}m ${seconds % 60}s` : `${seconds}s`;
}

// The helpers of a job: each one's role, what it was asked to do, how it stands and what it is doing now.
// A helper's line opens to show its task and, once it has finished, the whole of its report
export default function HelperBoard({ helpers, pinned = false }: { helpers: Helper[]; pinned?: boolean }) {
    const [open, setOpen] = useState<string | null>(null);

    if (helpers.length === 0) return null;

    return (
        <ul className={`helperBoard ${pinned ? 'pinned' : ''}`} data-testid="helperBoard" aria-label="Helpers">
            {helpers.map(helper => (
                <li key={helper.name} className="helper">
                    <button type="button" className="helperLine" aria-expanded={open === helper.name} onClick={() => setOpen(open === helper.name ? null : helper.name)}>
                        <span className={`teamStatus ${helper.state}`}>{STATES[helper.state] ?? helper.state}</span>
                        <strong>{helper.name}</strong>
                        <span className="helperDoing">
                            {helper.state === 'working'
                                ? (helper.doing ? `${phraseForTool(helper.doing)}${helper.detail ? ` ${helper.detail}` : ''}` : 'Deciding what to do next')
                                : helper.files.length > 0 ? `Changed ${helper.files.join(', ')}` : 'Changed no files'}
                        </span>
                        <span className="helperMeta">
                            {helper.steps} {helper.steps === 1 ? 'step' : 'steps'} · {clock(helper.seconds)}{helper.dollars > 0 ? ` · ${money(helper.dollars)}` : ''}
                        </span>
                    </button>
                    {open === helper.name && (
                        <div className="helperDetail">
                            <div className="helperFacts">{helper.model}{helper.reasoning ? ` · reasoning ${helper.reasoning}` : ''}{helper.background ? ' · working alongside the lead' : ''}</div>
                            <div className="helperLabel">Task</div>
                            <p className="helperTask">{helper.task}</p>
                            <div className="helperLabel">Report</div>
                            {helper.report ? <Markdown text={helper.report} /> : <p className="helperTask">It has not reported yet.</p>}
                        </div>
                    )}
                </li>
            ))}
        </ul>
    );
}
