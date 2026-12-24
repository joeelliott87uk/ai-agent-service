import { Check, Lock, Undo2 } from 'lucide-react';
import type { JobFile, ProjectJob } from '../api';
import { folderOf, nameOf, type Changes } from '../changes';

type ChangesViewProps = {
    changes: Changes;
    shown: { jobId: string; path: string } | null;  // the change that has a tab, so its row is marked
    onShow: (jobId: string, path: string) => void;
};

// One letter for how a file stands, the way a Git panel shows it
const LETTER: Record<JobFile['state'], string> = { added: 'A', changed: 'M', deleted: 'D', 'put back': '↩' };
const SAID: Record<JobFile['state'], string> = { added: 'Added', changed: 'Changed', deleted: 'Deleted', 'put back': 'Put back as it was' };

function how(job: ProjectJob) {
    if (job.working) return 'working';
    if (job.waiting === 0) return 'all reviewed';

    return job.waiting === 1 ? '1 file to review' : `${job.waiting} files to review`;
}

// What agents have changed in the project, one job at a time, newest first. A file opens side by side with how it was
// before the job. It is accepted as it is, or put back as it was, and a whole job is undone with one button
export default function ChangesView({ changes, shown, onShow }: ChangesViewProps) {
    const { jobs, busy } = changes;

    function undo(job: ProjectJob) {
        if (window.confirm(`Undo this job? Every file it changed goes back to how it was before ${job.agent} started. Files you have locked are left alone, and this can itself be undone from the checkpoints.`)) changes.undo(job.id);
    }

    return (
        <section className="accessView changesView" aria-label="Changes">
            <p className="codeHint">What agents changed, job by job. Open a file to see it beside how it was. Accept it, or put it back.</p>
            {changes.error && <div className="agentError" role="alert">{changes.error}</div>}

            {jobs.map(job => {
                const open = job.files.filter(file => file.state !== 'put back' && !file.accepted).map(file => file.path);

                return (
                    <div key={job.id} className="jobCard" role="group" aria-label={`${job.agent}: ${job.goal}`}>
                        <div className="jobHead">
                            <div className="accessText">
                                <div className="accessName" title={job.goal}>{job.goal}</div>
                                <div className="accessNote">{job.agent}, {how(job)}</div>
                            </div>
                            <button type="button" className="treeButton" disabled={busy || open.length === 0} aria-label="Accept every file of this job" title="Accept every file" onClick={() => changes.accept(job.id, open)}><Check size={14} /></button>
                            <button type="button" className="treeButton" disabled={busy || job.working || job.files.every(file => file.state === 'put back')} aria-label="Undo this job" title={job.working ? 'Stop the job before undoing it' : 'Undo the whole job'} onClick={() => undo(job)}><Undo2 size={14} /></button>
                        </div>

                        <ul className="jobFiles">
                            {job.files.map(file => {
                                const done = file.state === 'put back';
                                const active = shown?.jobId === job.id && shown.path === file.path;

                                return (
                                    <li key={file.path} className={`jobFile ${active ? 'active' : ''} ${done || file.accepted ? 'settled' : ''}`}>
                                        <button type="button" className="jobFileOpen" aria-label={`Show ${file.path}, ${SAID[file.state].toLowerCase()}`} title={`${file.path}: ${SAID[file.state]}${file.changed_since ? ', and changed again since the job' : ''}`} onClick={() => onShow(job.id, file.path)}>
                                            <span className={`jobLetter ${file.state.replace(' ', '')}`} title={SAID[file.state]}>{LETTER[file.state]}</span>
                                            <span className="jobFileName">{nameOf(file.path)}</span>
                                            <span className="jobFileFolder">{folderOf(file.path)}</span>
                                            {file.locked_by && <span className="treeLock" title="Locked, so it is never put back" aria-label="Locked"><Lock size={12} /></span>}
                                        </button>
                                        <span className="jobCount">{file.text && !done && <>{Boolean(file.added) && <span className="plus">+{file.added}</span>}{Boolean(file.added && file.removed) && ' '}{Boolean(file.removed) && <span className="minus">−{file.removed}</span>}</>}</span>
                                        <button type="button" className="treeButton" disabled={busy || done || file.accepted} aria-pressed={file.accepted} aria-label={`Accept ${file.path}`} title={file.accepted ? 'Accepted' : 'Accept as it is'} onClick={() => changes.accept(job.id, [file.path])}><Check size={13} /></button>
                                        <button type="button" className="treeButton" disabled={busy || done || Boolean(file.locked_by)} aria-label={`Put back ${file.path}`} title="Put back as it was before the job" onClick={() => changes.reject(job.id, [file.path])}><Undo2 size={13} /></button>
                                    </li>
                                );
                            })}
                            {job.files.length === 0 && <li className="jobNothing">Nothing changed yet.</li>}
                        </ul>
                    </div>
                );
            })}

            {jobs.length === 0 && <div className="codeNone">No agent has changed anything in this project yet.</div>}
        </section>
    );
}
