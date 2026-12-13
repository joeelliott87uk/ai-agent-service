import { useState } from 'react';
import { Check, Square, X } from 'lucide-react';
import { money } from '../api';
import type { Activity, RunCost, WorkEvent, WorkLog } from '../api';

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
    recruit_helper: 'Delegating a task',
    assign_part: 'Assigning a part to a builder',
    team_board: 'Checking the task board',
    complete_phase: 'Finishing a phase',
    reopen_phase: 'Going back a phase',
    propose_images: 'Asking how many images it may make',
    propose_workflow: 'Proposing a workflow',
    check_images: 'Looking at images',
    crop_image: 'Cutting a picture to size',
    team_note: 'Adding a team note',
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
    recruit_helper: 'Delegated to',
    assign_part: 'Assigned',
    team_board: 'Checked the task board',
    complete_phase: 'Finished phase',
    reopen_phase: 'Went back to phase',
    propose_images: 'Asked for images',
    propose_workflow: 'Proposed workflow',
    check_images: 'Looked at images',
    crop_image: 'Cut a picture to size',
    team_note: 'Added a team note',
};

// A tool with no wording of its own still reads as words, never as its name in code
export function plainTool(tool: string) {
    return tool.replace(/[_-]+/g, ' ').trim();
}

function sentence(text: string) {
    return text.charAt(0).toUpperCase() + text.slice(1);
}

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
                    <span className="workLabel">{LABELS[event.tool] ?? sentence(plainTool(event.tool))}</span>
                    {event.detail && <code className="workDetail">{event.detail}</code>}
                    {event.note && <span className="workNote">{event.note}</span>}
                    {event.status !== 'running' && event.seconds !== null && <span className="workTime">{event.seconds}s</span>}
                </li>
            ))}
        </ul>
    );
}

// Side costs that are part of a run's total, named as the user knows them
const EXTRAS: Record<string, string> = { image: 'images', search: 'web searches', helpers: 'helper agents', team: 'team' };

// What the run cost next to what it was expected to cost, or nothing when the model gave no token counts to price
export function costText(cost?: RunCost | null) {
    if (!cost || cost.dollars === null) return null;

    const extras = Object.entries(cost.extras ?? {}).filter(([, dollars]) => dollars > 0);
    const guess = (extras.length ? ` (${extras.map(([kind, dollars]) => `${EXTRAS[kind] ?? kind} ${money(dollars)}`).join(', ')})` : '')
        + (cost.price_is_a_guess ? ' (price is a guess)' : '');

    if (cost.estimate === null) return `cost ${money(cost.dollars)}${guess}`;

    return `cost ${money(cost.dollars)}${guess} · ${cost.over ? 'over the' : 'estimate'} ${money(cost.over && cost.high !== null ? cost.high : cost.estimate)}${cost.over ? ' estimate' : ''}`;
}

export function WorkSummary({ log }: { log: WorkLog }) {
    const cost = costText(log.cost);

    if (log.events.length === 0) return cost ? <div className="workSummary">{cost.charAt(0).toUpperCase() + cost.slice(1)}</div> : null;

    return (
        <details className="workSummary">
            <summary>Worked for {clock(log.seconds)} · {stepCount(log.steps)}{cost ? ` · ${cost}` : ''}</summary>
            <WorkList events={log.events} />
        </details>
    );
}

const SLOW_AFTER = 30; // seconds a model may take before the line says it is the model that is being waited for

// What the run is doing, in words. A model that is failing or slow is named as that, not as thinking
export function phraseFor(activity: Activity) {
    if (activity.waiting) {
        return `The model did not answer. Trying again in ${activity.waiting.retry_in}s (try ${activity.waiting.attempt} of ${activity.waiting.of}): ${activity.waiting.reason}`;
    }

    if (activity.tool) return PHRASES[activity.tool] ?? `Using ${plainTool(activity.tool)}`;

    return (activity.asked ?? 0) >= SLOW_AFTER ? `Waiting for the model, which has not answered for ${clock(activity.asked ?? 0)}` : 'Thinking';
}

export default function ActivityLine({ activity, onStop }: ActivityLineProps) {
    const [stopping, setStopping] = useState(false);

    if (!activity) return null;

    const phrase = phraseFor(activity);

    function handleStop() {
        setStopping(true);
        onStop();
    }

    return (
        <div className="runLine">
            <span className="workDot" />
            <span className="runLabel">{stopping ? 'Stopping…' : phrase.endsWith('.') ? phrase : `${phrase}…`}</span>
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
