import { useEffect, useRef, useState } from 'react';
import { Minus, Plus, Undo2 } from 'lucide-react';
import {
    getGit, getGitBranches, getGitHistory, getProjectRemote, getPullRequests, gitCommit, gitDiscard, gitDo, gitMerge, gitSettle, gitStage, gitSwitch, gitUnstage, mergePullRequest, openPullRequest, publishProject,
    type GitBranch, type GitCommit, type GitFile, type GitHubStatus, type GitState, type Project, type ProjectRemote, type PullRequest,
} from '../api';
import { folderOf, nameOf } from '../changes';
import GitHubSignIn from './GitHubSignIn';

const LOOK_MS = 4000;  // how often the project's state in git is read again while the panel is open
const LETTER: Record<string, string> = { changed: 'M', added: 'A', deleted: 'D', renamed: 'R', copied: 'C', new: 'U', conflict: '!' };
const CHECKS = { none: '', passing: 'Checks pass', failing: 'Checks failing', running: 'Checks running' };

type GitViewProps = {
    project: Project;
    onShow?: (path: string, staged: boolean) => void;  // shows a changed file side by side
    onOpen?: (path: string) => void;  // opens a file in the editor
    onAsk?: ((text: string, paths: string[]) => void) | null;  // hands something to an agent. None when the project has no agent
    onMoved?: () => void;  // told after anything that may have changed files on disk
};

function reason(problem: unknown) {
    return problem instanceof Error ? problem.message : 'Git could not do that';
}

// Git for a project, laid out the way it is in other editors: what changed, a message and Commit, then send and fetch.
// Above it the sign-in to GitHub, and below it branches, pull requests and history
export default function GitView({ project, onShow, onOpen, onAsk = null, onMoved }: GitViewProps) {
    const [who, setWho] = useState<GitHubStatus | null>(null);
    const [remote, setRemote] = useState<ProjectRemote | null>(null);
    const [git, setGit] = useState<GitState | null>(null);
    const [branches, setBranches] = useState<GitBranch[]>([]);
    const [history, setHistory] = useState<GitCommit[]>([]);
    const [pulls, setPulls] = useState<PullRequest[] | null>(null);
    const [name, setName] = useState(project.name.trim().replace(/[^A-Za-z0-9._-]+/g, '-'));
    const [isPrivate, setIsPrivate] = useState(true);
    const [message, setMessage] = useState('');
    const [newBranch, setNewBranch] = useState('');
    const [title, setTitle] = useState('');
    const [sure, setSure] = useState('');  // the thing that will be thrown away or merged on a second press
    const [busy, setBusy] = useState('');
    const [error, setError] = useState('');
    const [said, setSaid] = useState('');
    const alive = useRef(true);

    const more = () => {
        getGitBranches(project.id).then(setBranches).catch(() => {});
        getGitHistory(project.id).then(setHistory).catch(() => {});
    };
    const look = () => getGit(project.id).then(found => { if (alive.current) setGit(found); }).catch(() => {});

    useEffect(() => {
        alive.current = true;
        getProjectRemote(project.id).then(setRemote).catch(() => {});
        look().then(more);

        const timer = window.setInterval(look, LOOK_MS);

        return () => { alive.current = false; window.clearInterval(timer); };
    }, [project.id]);

    useEffect(() => {
        if (who?.signed_in && remote?.remote) getPullRequests(project.id).then(setPulls).catch(() => setPulls(null));
    }, [who?.signed_in, remote?.remote, git?.branch, git?.ahead]);

    // Does one thing with git, shows where things stand afterwards, and says why when git said no
    async function act(what: string, work: () => Promise<GitState | void>, done = '') {
        setBusy(what);
        setError('');
        setSaid('');
        setSure('');

        try {
            const after = await work();

            if (after) setGit(after);

            setSaid(done);
            more();
            onMoved?.();
        } catch (problem) {
            setError(reason(problem));
            look();
        } finally {
            setBusy('');
        }
    }

    async function publish(e: React.FormEvent) {
        e.preventDefault();
        await act('publish', async () => { setRemote(await publishProject(project.id, name.trim(), isPrivate)); await look(); });
    }

    // A second press does it: what is thrown away cannot be brought back by git
    const twice = (key: string, work: () => void) => (sure === key ? work() : setSure(key));

    const row = (file: GitFile, staged: boolean) => (
        <li key={`${staged} ${file.path}`} className="jobFile gitFile">
            <button type="button" className="jobFileOpen" title={`${file.path}: ${file.state}. Show the change`} onClick={() => (file.state === 'deleted' ? undefined : onShow?.(file.path, staged))}>
                <span className={`jobLetter ${file.state === 'new' ? 'added' : file.state}`}>{LETTER[file.state] ?? 'M'}</span>
                <span className="jobFileName">{nameOf(file.path)}</span>
                <span className="jobFileFolder">{folderOf(file.path)}</span>
            </button>
            {staged
                ? <button type="button" className="treeButton" aria-label={`Take ${file.path} out of the commit`} title="Take it out of the commit" onClick={() => act('stage', () => gitUnstage(project.id, [file.path]))}><Minus size={14} /></button>
                : (
                    <>
                        <button type="button" className={`treeButton ${sure === `discard ${file.path}` ? 'danger' : ''}`} aria-label={sure === `discard ${file.path}` ? `Yes, throw away the changes to ${file.path}` : `Throw away the changes to ${file.path}`} title={sure === `discard ${file.path}` ? 'Press again to throw the changes away. Git cannot bring them back' : 'Throw away the changes'} onClick={() => twice(`discard ${file.path}`, () => act('discard', () => gitDiscard(project.id, [file.path])))}><Undo2 size={14} /></button>
                        <button type="button" className="treeButton" aria-label={`Add ${file.path} to the commit`} title="Add it to the commit" onClick={() => act('stage', () => gitStage(project.id, [file.path]))}><Plus size={14} /></button>
                    </>
                )}
        </li>
    );

    const staged = git?.staged ?? [];
    const changed = git?.changed ?? [];
    const conflicts = git?.conflicts ?? [];
    const onMain = Boolean(git?.branch) && git?.branch === git?.default_branch;

    return (
        <div className="gitView">
            <GitHubSignIn onChange={setWho} />
            {error && <div className="agentError" role="alert">{error}</div>}
            {said && <div className="gitSaid" role="status">{said}</div>}

            {remote?.remote && (
                <div className="gitHubRow">
                    <span className="light green" />
                    <span className="gitHubWho">On GitHub as {remote.address ? <a href={remote.address} target="_blank" rel="noreferrer">{remote.name}</a> : <strong>{remote.name || remote.remote}</strong>}</span>
                </div>
            )}
            {remote?.kept_out && remote.kept_out.length > 0 && <p className="headshotHint">Kept out because they hold secrets: {remote.kept_out.join(', ')}. They are still on your computer.</p>}
            {remote?.not_sent ? <p className="headshotHint">{remote.not_sent} changed {remote.not_sent === 1 ? 'file is' : 'files are'} not committed yet, so {remote.not_sent === 1 ? 'it was' : 'they were'} not sent. Commit and push to send {remote.not_sent === 1 ? 'it' : 'them'}.</p> : null}
            {remote && !remote.remote && (
                <form className="gitPublish" aria-label="Publish to GitHub" onSubmit={publish}>
                    <p className="headshotHint">Not on GitHub yet. Publishing makes the repository, points the project at it and sends the code. Files that hold secrets, such as .env, are never sent.</p>
                    <label>Repository name<input value={name} spellCheck={false} autoComplete="off" required onChange={e => setName(e.target.value)} /></label>
                    <label className="gitCheck"><input type="checkbox" checked={isPrivate} onChange={e => setIsPrivate(e.target.checked)} />Private</label>
                    <button type="submit" className="primaryButton gitHubWide" disabled={busy !== '' || !who?.signed_in || !name.trim()} title={who?.signed_in ? '' : 'Sign in to GitHub first'}>{busy === 'publish' ? 'Publishing…' : 'Publish to GitHub'}</button>
                </form>
            )}

            {git?.is_repository && (
                <>
                    <div className="gitBranch">
                        <select aria-label="Branch" value={git.branch} disabled={busy !== ''} title="The branch you are on. Choose another to move to it" onChange={e => act('branch', () => gitSwitch(project.id, e.target.value))}>
                            {!branches.some(branch => branch.name === git.branch) && <option value={git.branch}>{git.branch}</option>}
                            {branches.map(branch => <option key={branch.name} value={branch.name}>{branch.name}</option>)}
                        </select>
                        <span className="gitCounts" title="Commits here that have not been sent, and commits there that have not been fetched">{git.upstream ? `${git.ahead} to send, ${git.behind} to fetch` : 'Not sent yet'}</span>
                    </div>
                    <div className="gitActions">
                        <button type="button" className="secondaryButton" disabled={busy !== '' || !git.has_remote} onClick={() => act('pull', () => gitDo(project.id, 'pull'), 'Fetched.')}>{busy === 'pull' ? 'Fetching…' : 'Pull'}</button>
                        <button type="button" className="secondaryButton" disabled={busy !== '' || !git.has_remote} onClick={() => act('push', () => gitDo(project.id, 'push'), 'Sent.')}>{busy === 'push' ? 'Sending…' : 'Push'}</button>
                        <button type="button" className="secondaryButton" disabled={busy !== '' || !git.has_remote} title="Fetch what others sent, then send what is here" onClick={() => act('sync', () => gitDo(project.id, 'sync'), 'In step with GitHub.')}>{busy === 'sync' ? 'Syncing…' : 'Sync'}</button>
                    </div>

                    {(conflicts.length > 0 || git.merging) && (
                        <section aria-label="Conflicts" className="gitConflicts">
                            <div className="jobSection">Conflicts</div>
                            <p className="headshotHint">{conflicts.length ? 'These were changed here and there in the same place. Take one side whole, or open the file, put it right and press Done.' : 'Every conflict is settled. Finish the merge to keep it.'}</p>
                            <ul className="jobFiles">
                                {conflicts.map(file => (
                                    <li key={file.path} className="gitConflict">
                                        <button type="button" className="jobFileOpen" title={`Open ${file.path}`} onClick={() => onOpen?.(file.path)}><span className="jobLetter deleted">!</span><span className="jobFileName">{nameOf(file.path)}</span><span className="jobFileFolder">{folderOf(file.path)}</span></button>
                                        <div className="gitConflictWays">
                                            <button type="button" className="linkButton" onClick={() => act('settle', () => gitSettle(project.id, file.path, 'mine'))}>Mine</button>
                                            <button type="button" className="linkButton" onClick={() => act('settle', () => gitSettle(project.id, file.path, 'theirs'))}>Theirs</button>
                                            <button type="button" className="linkButton" title="The file as it is now, once you or an agent have put it right" onClick={() => act('settle', () => gitSettle(project.id, file.path, 'as it is'))}>Done</button>
                                            {onAsk && <button type="button" className="linkButton" onClick={() => onAsk(`Resolve the merge conflict in ${file.path}: keep what both sides meant, remove every conflict marker, and change nothing else. Do not commit. I will review it and press Done.`, [file.path])}>Ask agent</button>}
                                        </div>
                                    </li>
                                ))}
                            </ul>
                            <div className="gitActions two">
                                <button type="button" className="secondaryButton" disabled={busy !== ''} onClick={() => act('merge', () => gitDo(project.id, 'abandon-merge'), 'The merge was given up. Everything is as it was before it.')}>Give up</button>
                                <button type="button" className="primaryButton" disabled={busy !== '' || conflicts.length > 0} onClick={() => act('merge', () => gitDo(project.id, 'finish-merge'), 'Merged.')}>Finish merge</button>
                            </div>
                        </section>
                    )}

                    <form className="gitCommit" aria-label="Commit" onSubmit={e => { e.preventDefault(); act('commit', () => gitCommit(project.id, message), 'Committed.').then(() => setMessage('')); }}>
                        <textarea value={message} rows={2} placeholder={onMain ? `What changed, in a few words (on ${git.branch})` : 'What changed, in a few words'} aria-label="Commit message" onChange={e => setMessage(e.target.value)} onKeyDown={e => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) e.currentTarget.form?.requestSubmit(); }} />
                        <button type="submit" className="primaryButton gitHubWide" disabled={busy !== '' || !message.trim() || conflicts.length > 0 || (staged.length === 0 && changed.length === 0)} title={staged.length ? 'Commits what is ready' : 'Nothing is picked out, so everything that changed is committed'}>{busy === 'commit' ? 'Committing…' : staged.length ? `Commit ${staged.length} ${staged.length === 1 ? 'file' : 'files'}` : 'Commit everything'}</button>
                    </form>

                    {staged.length > 0 && (
                        <section aria-label="Ready to commit">
                            <div className="jobSection gitHead">Ready to commit<button type="button" className="linkButton" onClick={() => act('stage', () => gitUnstage(project.id, staged.map(file => file.path)))}>Take all out</button></div>
                            <ul className="jobFiles">{staged.map(file => row(file, true))}</ul>
                        </section>
                    )}
                    <section aria-label="Changes">
                        <div className="jobSection gitHead">Changes{changed.length > 0 && <button type="button" className="linkButton" onClick={() => act('stage', () => gitStage(project.id, changed.map(file => file.path)))}>Add all</button>}</div>
                        {changed.length === 0 && <div className="codeNone">{staged.length ? 'Everything else is as it was.' : 'Nothing has changed since the last commit.'}</div>}
                        <ul className="jobFiles">{changed.map(file => row(file, false))}</ul>
                    </section>

                    <section aria-label="Branches">
                        <div className="jobSection">Branches</div>
                        <form className="gitInline" onSubmit={e => { e.preventDefault(); act('branch', () => gitSwitch(project.id, newBranch.trim(), true), `Now on ${newBranch.trim()}.`).then(() => setNewBranch('')); }}>
                            <input value={newBranch} placeholder="Name of a new branch" aria-label="Name of a new branch" spellCheck={false} autoComplete="off" onChange={e => setNewBranch(e.target.value)} />
                            <button type="submit" className="secondaryButton" disabled={busy !== '' || !newBranch.trim()}>Make</button>
                        </form>
                        <ul className="jobFiles">
                            {branches.filter(branch => !branch.current).map(branch => (
                                <li key={branch.name} className="gitLine">
                                    <span className="gitLineText" title={`${branch.subject} (${branch.when})`}>{branch.name}</span>
                                    <button type="button" className="linkButton" title={`Bring ${branch.name} into ${git.branch}`} onClick={() => twice(`merge ${branch.name}`, () => act('merge', () => gitMerge(project.id, branch.name), `${branch.name} is merged into ${git.branch}.`))}>{sure === `merge ${branch.name}` ? `Yes, merge into ${git.branch}` : 'Merge in'}</button>
                                </li>
                            ))}
                        </ul>
                    </section>

                    {remote?.remote && who?.signed_in && (
                        <section aria-label="Pull requests">
                            <div className="jobSection">Pull requests</div>
                            {!onMain && (
                                <form className="gitInline" onSubmit={e => { e.preventDefault(); act('pr', async () => { const made = await openPullRequest(project.id, title.trim()); setPulls(await getPullRequests(project.id)); setTitle(''); if (made.address) window.open(made.address, '_blank', 'noopener'); }, 'The pull request is open.'); }}>
                                    <input value={title} placeholder={`Title, to open one from ${git.branch}`} aria-label="Title of a new pull request" onChange={e => setTitle(e.target.value)} />
                                    <button type="submit" className="secondaryButton" disabled={busy !== '' || !title.trim()}>Open</button>
                                </form>
                            )}
                            {pulls && pulls.length === 0 && <div className="codeNone">None are open.</div>}
                            <ul className="jobFiles">
                                {(pulls ?? []).map(pull => (
                                    <li key={pull.number} className="gitLine pull">
                                        <a className="gitLineText" href={pull.address} target="_blank" rel="noreferrer" title={`${pull.from} into ${pull.into}, by ${pull.by}`}>#{pull.number} {pull.title}</a>
                                        <span className={`gitChecks ${pull.checks}`}>{CHECKS[pull.checks]}</span>
                                        <button type="button" className="linkButton" disabled={busy !== ''} onClick={() => twice(`pull ${pull.number}`, () => act('pr', async () => { setPulls(await mergePullRequest(project.id, pull.number)); }, `#${pull.number} is merged.`))}>{sure === `pull ${pull.number}` ? `Yes, merge into ${pull.into}` : 'Merge'}</button>
                                    </li>
                                ))}
                            </ul>
                        </section>
                    )}

                    <section aria-label="History">
                        <div className="jobSection">History</div>
                        {history.length === 0 && <div className="codeNone">No commits yet.</div>}
                        <ul className="jobFiles">
                            {history.slice(0, 40).map(commit => (
                                <li key={commit.id} className="gitCommitLine" title={`${commit.short} by ${commit.who}, ${commit.when}${commit.refs ? ` (${commit.refs})` : ''}`}>
                                    <span className="gitLineText">{commit.subject}</span>
                                    <span className="accessNote">{commit.who}, {commit.when}</span>
                                </li>
                            ))}
                        </ul>
                    </section>
                </>
            )}
        </div>
    );
}
