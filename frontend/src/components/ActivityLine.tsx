import { Fragment, useState } from 'react';
import type { ReactNode } from 'react';
import { Check, Minus, Square, X } from 'lucide-react';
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
    use_app: 'Using the app',
    run_command: 'Running a command',
    server_command: 'Working on your server',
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
    use_app: 'Used the app at',
    run_command: 'Ran',
    server_command: 'Ran on your server',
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

// How a finished call reads, for anything that lists steps
export function labelForTool(tool: string) {
    return LABELS[tool] ?? sentence(plainTool(tool));
}

// What a tool is doing, as it is said while it runs
export function phraseForTool(tool: string) {
    return PHRASES[tool] ?? `Using ${plainTool(tool)}`;
}

// A tool with no wording of its own still reads as words, never as its name in code
export function plainTool(tool: string) {
    return tool.replace(/[_-]+/g, ' ').trim();
}

function sentence(text: string) {
    return text.charAt(0).toUpperCase() + text.slice(1);
}

const STATUS_TITLES = { running: 'Running', ok: 'Done', failed: 'Failed', exited: 'Ran, and ended with an exit code other than 0' };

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

// What the agent said as it worked, with its bold and code drawn as such and no stray marks left showing.
// These lines are cut short by the server, so a mark may have lost its partner: whatever is left over is dropped
export function tidy(text: string): ReactNode[] {
    const plain = text.replace(/^\s{0,3}(#{1,6}|[-*+])\s+/gm, '').replace(/\s*\n+\s*/g, ' ');

    return plain.split(/(\*\*[^*]+\*\*|__[^_]+__|`[^`]+`)/).filter(Boolean).map((part, i) => {
        if (/^(\*\*|__).+(\*\*|__)$/.test(part)) return <strong key={i}>{part.slice(2, -2)}</strong>;
        if (/^`.+`$/.test(part)) return <code key={i}>{part.slice(1, -1)}</code>;
        return <Fragment key={i}>{part.replace(/\*+|`/g, '')}</Fragment>;
    });
}

// The files a command left behind, named
function filesText(files?: { made?: string; changed?: string; removed?: string }) {
    if (!files) return null;

    return [files.made && `Made ${files.made}`, files.changed && `changed ${files.changed}`, files.removed && `removed ${files.removed}`]
        .filter(Boolean).join(' · ').replace(/^./, first => first.toUpperCase()) || null;
}

export function WorkList({ events }: { events?: WorkEvent[] }) {
    if (!events || events.length === 0) return null;

    return (
        <ul className="workList">
            {events.map((event, i) => event.kind === 'told' ? (
                <li key={i} className="workTold"><span className="workWorker">You: </span>{event.text}</li>
            ) : event.kind === 'say' ? (
                <li key={i} className="workSay">{event.worker && <span className="workWorker">{event.worker}: </span>}{tidy(event.text)}</li>
            ) : (
                <li key={i} className={`workItem ${event.status}`}>
                    <span className="workIcon" title={STATUS_TITLES[event.status]}>
                        {event.status === 'running' && <span className="workDot" />}
                        {event.status === 'ok' && <Check size={12} />}
                        {event.status === 'failed' && <X size={12} />}
                        {event.status === 'exited' && <Minus size={12} />}
                    </span>
                    {event.worker && <span className="workWorker">{event.worker}</span>}
                    <span className="workLabel">{LABELS[event.tool] ?? sentence(plainTool(event.tool))}</span>
                    {event.detail && <code className="workDetail">{event.detail}</code>}
                    {event.note && <span className="workNote">{event.note}</span>}
                    {event.status !== 'running' && event.seconds !== null && <span className="workTime">{event.seconds}s</span>}
                    {filesText(event.files) && <span className="workFiles">{filesText(event.files)}</span>}
                </li>
            ))}
        </ul>
    );
}

// Side costs that are part of a run's total, named as the user knows them
const EXTRAS: Record<string, string> = { image: 'images', search: 'web searches', helpers: 'helper agents', team: 'team', review: 'critic and reviewer', looking: 'looking at pictures' };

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

    return (activity.asked ?? 0) >= SLOW_AFTER ? `Waiting for the model, which has not answered for ${clock(activity.asked ?? 0)}` : deciding(activity);
}

// Between two calls the model is choosing what to do. The line says what it is choosing after, and in which phase of the plan
function deciding(activity: Activity) {
    const last = [...(activity.events ?? [])].reverse().find(event => event.kind === 'tool');
    const label = last && last.kind === 'tool' ? `${LABELS[last.tool] ?? sentence(plainTool(last.tool))}${last.detail ? ` ${last.detail.length > 40 ? `${last.detail.slice(0, 40)}…` : last.detail}` : ''}` : null;
    const doing = !label
        ? 'Reading the request and deciding where to start'
        : last && last.kind === 'tool' && last.status === 'failed'
            ? `Working out why that failed (${label.charAt(0).toLowerCase()}${label.slice(1)})`
            : `Deciding what to do next (just ${label.charAt(0).toLowerCase()}${label.slice(1)})`;
    const phase = activity.workflow && !activity.workflow.finished ? activity.workflow.current : null;

    return phase ? `${phase}: ${doing.charAt(0).toLowerCase()}${doing.slice(1)}` : doing;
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
            {!stopping && activity.tool && activity.detail && <code className="runDetail">{activity.detail}</code>}
            {activity.step_seconds !== undefined && activity.step_seconds < activity.seconds
                ? <span className="runTime" title="This step, then the whole job">{clock(activity.step_seconds)} <span className="runTotal">· {clock(activity.seconds)} in all</span></span>
                : <span className="runTime">{clock(activity.seconds)}</span>}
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
