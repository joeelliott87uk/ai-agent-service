import { useState } from 'react';
import { Check, Square, X } from 'lucide-react';
import type { Activity, WorkEvent, WorkLog } from '../api';

const PHRASES: Record<string, string> = {
    read_file: 'Reading a file',
    write_file: 'Writing a file',
    web_fetch: 'Reading a web page',
    web_search: 'Searching the web',
    generate_image: 'Drawing a picture',
    remember: 'Making a note',
    recall: 'Searching memory',
    github_read: 'Reading GitHub',
    github_issues: 'Reading GitHub issues',
    open_pull_request: 'Opening a pull request',
    screenshot: 'Looking at a page',
    run_command: 'Running a command',
    edit_file: 'Editing a file',
    list_files: 'Looking through files',
    search_files: 'Searching files',
    pull_request_from_workspace: 'Opening a pull request',
};

// How a finished call reads in the work log, with its detail (a path, a command, a URL) after it
const LABELS: Record<string, string> = {
    read_file: 'Read',
    write_file: 'Wrote',
    web_fetch: 'Fetched',
    web_search: 'Searched',
    generate_image: 'Drew a picture',
    remember: 'Made a note',
    recall: 'Searched memory',
    github_read: 'Read GitHub',
    github_issues: 'Read issues',
    open_pull_request: 'Opened pull request',
    screenshot: 'Looked at',
    run_command: 'Ran',
    edit_file: 'Edited',
    list_files: 'Listed',
    search_files: 'Searched',
    pull_request_from_workspace: 'Opened pull request',
};

const STATUS_TITLES = { running: 'Running', ok: 'Done', failed: 'Failed' };

type ActivityLineProps = {
    activity: Activity | null;
    onStop: () => void;
};

function clock(seconds: number) {
    const minutes = Math.floor(seconds / 60);
    return minutes > 0 ? `${minutes}m ${seconds % 60}s` : `${seconds}s`;
}

function stepCount(steps: number) {
    return `${steps} ${steps === 1 ? 'step' : 'steps'}`;
}

export function WorkList({ events }: { events?: WorkEvent[] }) {
    if (!events || events.length === 0) return null;

    return (
        <ul className="workList">
            {events.map((event, i) => event.kind === 'say' ? (
                <li key={i} className="workSay">{event.text}</li>
            ) : (
                <li key={i} className={`workItem ${event.status}`}>
                    <span className="workIcon" title={STATUS_TITLES[event.status]}>
                        {event.status === 'running' && <span className="workDot" />}
                        {event.status === 'ok' && <Check size={12} />}
                        {event.status === 'failed' && <X size={12} />}
                    </span>
                    <span className="workLabel">{LABELS[event.tool] ?? event.tool}</span>
                    {event.detail && <code className="workDetail">{event.detail}</code>}
                    {event.note && <span className="workNote">{event.note}</span>}
                    {event.status !== 'running' && event.seconds !== null && <span className="workTime">{event.seconds}s</span>}
                </li>
            ))}
        </ul>
    );
}

export function WorkSummary({ log }: { log: WorkLog }) {
    if (log.events.length === 0) return null;

    return (
        <details className="workSummary">
            <summary>Worked for {clock(log.seconds)} · {stepCount(log.steps)}</summary>
            <WorkList events={log.events} />
        </details>
    );
}

export default function ActivityLine({ activity, onStop }: ActivityLineProps) {
    const [stopping, setStopping] = useState(false);

    if (!activity) return null;

    const phrase = activity.tool ? (PHRASES[activity.tool] ?? `Using ${activity.tool}`) : 'Thinking';

    function handleStop() {
        setStopping(true);
        onStop();
    }

    return (
        <div className="runLine">
            <span className="workDot" />
            <span className="runLabel">{stopping ? 'Stopping' : phrase}…</span>
            <span className="runTime">{clock(activity.seconds)}</span>
            <button
                type="button"
                className="runStop"
                onClick={handleStop}
                disabled={stopping}
                aria-label={stopping ? 'Stopping' : 'Stop'}
                title="Stop"
            >
                <Square size={10} fill="currentColor" />
            </button>
        </div>
    );
}