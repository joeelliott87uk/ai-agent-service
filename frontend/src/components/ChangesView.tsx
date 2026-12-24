import { useState } from 'react';
import type { Problem } from '../api';
import { summary } from '../intel';
import { Check, ListOrdered, Lock, MessageSquare, Play, Undo2 } from 'lucide-react';
import type { CodeNote, JobFile, ProjectJob } from '../api';
import { testsState, type Tests } from '../review';
import { folderOf, nameOf, queue, waits, type Changes } from '../changes';

type ChangesViewProps = {
    changes: Changes;
    problems?: Problem[];  // what the language servers say is wrong in the project now
    onProblems?: () => void;  // shows the list of problems
    shown: { jobId: string; path: string } | null;  // the change that has a tab, so its row is marked
    onShow: (jobId: string, path: string) => void;
    onSteps?: (jobId: string) => void;  // opens everything the job did, step by step
    tests?: Tests;  // the project's tests, to run beside the review
    onTerminal?: (id: string) => void;  // shows the terminal a set of tests ran in
    notes?: { notes: CodeNote[]; resolve: (id: string) => void };  // comments agents left on the owner's code
    onNote?: (note: CodeNote) => void;  // goes to the line a comment is on
    onReviewMine?: (() => void) | null;  // asks an agent to review the owner's own changes. null when no agent is in the project
};

type FileRowProps = { job: ProjectJob; file: JobFile; changes: Changes; active: boolean; onShow: (jobId: string, path: string) => void };

// One letter for how a file stands, the way a Git panel shows it
const LETTER: Record<JobFile['state'], string> = { added: 'A', changed: 'M', deleted: 'D', 'put back': '↩' };
const SAID: Record<JobFile['state'], string> = { added: 'Added', changed: 'Changed', deleted: 'Deleted', 'put back': 'Put back as it was' };

function count(files: number) {
    return files === 1 ? '1 file' : `${files} files`;
}

function how(job: ProjectJob) {
    if (job.working) return 'working';
    if (job.waiting === 0) return 'all reviewed';

    return `${count(job.waiting)} to review`;
}

// One file of a job: press it to see it side by side, accept it as it is, or put it back as it was
function FileRow({ job, file, changes, active, onShow }: FileRowProps) {
    const done = file.state === 'put back';

    return (
        <li className={`jobFile ${active ? 'active' : ''} ${done || file.accepted ? 'settled' : ''}`}>
            <button type="button" className="jobFileOpen" aria-label={`Show ${file.path}, ${SAID[file.state].toLowerCase()}`} title={`${file.path}: ${SAID[file.state]}${file.changed_since ? ', and changed again since the job' : ''}`} onClick={() => onShow(job.id, file.path)}>
                <span className={`jobLetter ${file.state.replace(' ', '')}`} title={SAID[file.state]}>{LETTER[file.state]}</span>
                <span className="jobFileName">{nameOf(file.path)}</span>
                <span className="jobFileFolder">{folderOf(file.path)}</span>
                {file.locked_by && <span className="treeLock" title="Locked, so it is never put back" aria-label="Locked"><Lock size={12} /></span>}
            </button>
            <span className="jobCount">{file.text && !done && <>{Boolean(file.added) && <span className="plus">+{file.added}</span>}{Boolean(file.added && file.removed) && ' '}{Boolean(file.removed) && <span className="minus">−{file.removed}</span>}</>}</span>
            <button type="button" className="treeButton" disabled={changes.busy || done || file.accepted} aria-pressed={file.accepted} aria-label={`Accept ${file.path}`} title={file.accepted ? 'Accepted' : 'Accept as it is'} onClick={() => changes.accept(job.id, [file.path])}><Check size={13} /></button>
            <button type="button" className="treeButton" disabled={changes.busy || done || Boolean(file.locked_by)} aria-label={`Put back ${file.path}`} title="Put back as it was before the job" onClick={() => changes.reject(job.id, [file.path])}><Undo2 size={13} /></button>
        </li>
    );
}

// What agents have changed in the project. To review is the short list: only what still waits, from jobs that have
// stopped, the one that finished first on top, so it is worked through as agents finish. History is everything, job by
// job, newest first. A file opens side by side with how it was before the job, and is accepted or put back
export default function ChangesView({ changes, shown, onShow, onSteps, tests, onTerminal, notes, onNote, onReviewMine, problems = [], onProblems }: ChangesViewProps) {
    const inFilesOf = (job: { files: { path: string }[] }) => problems.filter(problem => job.files.some(file => file.path === problem.path));
    const [history, setHistory] = useState(false);
    const { jobs, busy } = changes;
    const waiting = queue(jobs);
    const stopped = [...jobs].reverse().filter(job => !job.working && job.files.some(waits));  // in the order they finished
    const working = jobs.filter(job => job.working);
    const listed = history ? jobs : stopped;

    function undo(job: ProjectJob) {
        if (window.confirm(`Undo this job? Every file it changed goes back to how it was before ${job.agent} started. Files you have locked are left alone, and this can itself be undone from the checkpoints.`)) changes.undo(job.id);
    }

    function acceptAll() {
        if (window.confirm(`Accept all ${count(waiting.length)} as they are? Nothing on disk changes.`)) changes.acceptAll();
    }

    return (
        <section className="accessView changesView" aria-label="Changes">
            <div className="segmented changesModes" role="group" aria-label="Which changes to show">
                <button type="button" className={history ? '' : 'active'} aria-pressed={!history} onClick={() => setHistory(false)}>To review{waiting.length > 0 && ` (${waiting.length})`}</button>
                <button type="button" className={history ? 'active' : ''} aria-pressed={history} onClick={() => setHistory(true)}>History</button>
            </div>
            {changes.error && <div className="agentError" role="alert">{changes.error}</div>}

            {!history && waiting.length > 0 && (
                <div className="reviewStart">
                    <button type="button" className="primaryButton" disabled={busy} onClick={() => onShow(waiting[0].jobId, waiting[0].path)}>Review next</button>
                    <button type="button" className="secondaryButton" disabled={busy} onClick={acceptAll}>Accept all</button>
                </div>
            )}

            {listed.map(job => {
                const open = job.files.filter(waits).map(file => file.path);

                return (
                    <div key={job.id} className="jobCard" role="group" aria-label={`${job.agent}: ${job.goal}`}>
                        <div className="jobHead">
                            <div className="accessText">
                                <div className="accessName" title={job.goal}>{job.goal}</div>
                                <div className="accessNote">{job.agent}, {how(job)}</div>
                                {inFilesOf(job).length > 0 && (
                                    <button type="button" className="linkButton jobProblems" title="What the language servers report now in the files this job changed. Open the list to see each one" onClick={() => onProblems?.()}>
                                        {summary(inFilesOf(job))} in the files it changed
                                    </button>
                                )}
                            </div>
                            {onSteps && <button type="button" className="treeButton" aria-label="Show the steps of this job" title="Every step: what it read, what it ran and what came back" onClick={() => onSteps(job.id)}><ListOrdered size={14} /></button>}
                            <button type="button" className="treeButton" disabled={busy || job.working || open.length === 0} aria-label="Accept every file of this job" title={job.working ? 'Review it once the job has stopped' : 'Accept every file'} onClick={() => changes.accept(job.id, open)}><Check size={14} /></button>
                            <button type="button" className="treeButton" disabled={busy || job.working || job.files.every(file => file.state === 'put back')} aria-label="Undo this job" title={job.working ? 'Stop the job before undoing it' : 'Undo the whole job'} onClick={() => undo(job)}><Undo2 size={14} /></button>
                        </div>

                        <ul className="jobFiles">
                            {job.files.filter(file => history || waits(file)).map(file => (
                                <FileRow key={file.path} job={job} file={file} changes={changes} active={shown?.jobId === job.id && shown.path === file.path} onShow={onShow} />
                            ))}
                            {job.files.length === 0 && <li className="jobNothing">Nothing changed yet.</li>}
                        </ul>
                    </div>
                );
            })}

            {tests && tests.tests.length > 0 && (
                <div className="jobCard" role="group" aria-label="Tests">
                    <div className="jobSection">Tests</div>
                    {tests.error && <div className="agentError" role="alert">{tests.error}</div>}
                    <ul className="jobFiles">
                        {tests.tests.map(found => (
                            <li key={found.key} className="testRow">
                                <span className={`light ${found.state === 'passed' ? (found.covers_now ? 'green' : 'amber') : found.state === 'failed' ? 'red' : found.state === 'running' ? 'amber' : 'none'}`} />
                                <div className="accessText">
                                    <div className="accessName">{found.name}{found.folder ? ` (${found.folder})` : ''}</div>
                                    <div className="accessNote">
                                        {found.terminal && onTerminal ? <button type="button" className="linkButton" title="Show what they printed" onClick={() => onTerminal(found.terminal!)}>{testsState(found)}</button> : testsState(found)}
                                    </div>
                                </div>
                                <button type="button" className="treeButton" disabled={tests.busy || !found.ready || found.state === 'running'} aria-label={`Run ${found.name}${found.folder ? ` (${found.folder})` : ''}`} title={`Runs: ${found.command}`} onClick={() => tests.run(found.key)}><Play size={13} /></button>
                            </li>
                        ))}
                    </ul>
                </div>
            )}

            {(onReviewMine !== undefined || (notes && notes.notes.length > 0)) && (
                <div className="jobCard" role="group" aria-label="Your code">
                    <div className="jobHead">
                        <div className="jobSection">Your code{notes && notes.notes.length > 0 ? `: ${notes.notes.length} ${notes.notes.length === 1 ? 'comment' : 'comments'}` : ''}</div>
                        <span className="statusSpace" />
                        {onReviewMine !== undefined && <button type="button" className="treeButton" disabled={!onReviewMine} aria-label="Ask for a review of my changes" title={onReviewMine ? 'An agent reviews what you changed and have not committed, and comments on the lines' : 'Let an agent into the project first'} onClick={() => onReviewMine?.()}><MessageSquare size={14} /></button>}
                    </div>
                    <ul className="jobFiles">
                        {notes?.notes.map(note => (
                            <li key={note.id} className="noteRow">
                                <button type="button" className="noteOpen" title={`${note.path}, line ${note.line}`} onClick={() => onNote?.(note)}>
                                    <span className="noteWhere">{note.path.slice(note.path.lastIndexOf('/') + 1)}:{note.line}</span>
                                    <span className="noteText">{note.text}</span>
                                </button>
                                <button type="button" className="treeButton" aria-label={`Resolve the comment on ${note.path}, line ${note.line}`} title="Resolve" onClick={() => notes.resolve(note.id)}><Check size={13} /></button>
                            </li>
                        ))}
                    </ul>
                </div>
            )}

            {!history && working.map(job => (
                <div key={job.id} className="jobCard jobWorking" role="status">{job.agent} is still working: {count(job.files.length)} changed so far. It joins this list when the job stops.</div>
            ))}

            {!history && listed.length === 0 && working.length === 0 && <div className="codeNone">Nothing to review. When an agent finishes a job, what it changed shows here.</div>}
            {history && jobs.length === 0 && <div className="codeNone">No agent has changed anything in this project yet.</div>}
        </section>
    );
}
