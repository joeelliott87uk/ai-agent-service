import { useEffect, useState } from 'react';
import { Trash2 } from 'lucide-react';
import { getStacks, newProject, setOwnStacks, setStackPackages, sharePackages, type FolderBrowse, type Project, type Stacks, publishProject, getGitHub } from '../api';
import FolderBrowser from './FolderBrowser';

type NewProjectModalProps = {
    onMade: (project: Project, notice?: string) => void;  // notice is something to tell the owner once the project is open
    onClose: () => void;
};

function reason(problem: unknown, fallback: string) {
    return problem instanceof Error ? problem.message : fallback;
}

// Starts a project from nothing: a name, what it is built with, and the folder it goes in. The folder is made, the
// stack's files are put in it and its packages are installed, so the window that opens is ready to build in
export default function NewProjectModal({ onMade, onClose }: NewProjectModalProps) {
    const [offered, setOffered] = useState<Stacks | null>(null);
    const [name, setName] = useState('');
    const [stack, setStack] = useState('');
    const [where, setWhere] = useState('');
    const [git, setGit] = useState(true);
    const [onGitHub, setOnGitHub] = useState(false);
    const [signedIn, setSignedIn] = useState(false);  // to GitHub, in this app

    useEffect(() => { getGitHub().then(status => setSignedIn(status.signed_in)).catch(() => {}); }, []);  // make a private repository on GitHub for it as well
    const [choosing, setChoosing] = useState(false);  // looking for the folder projects go in
    const [place, setPlace] = useState<FolderBrowse | null>(null);
    const [adding, setAdding] = useState<{ name: string; steps: string } | null>(null);
    const [extra, setExtra] = useState<Record<string, string>>({});  // what is typed for a stack's own packages and not saved yet
    const [error, setError] = useState('');
    const [busy, setBusy] = useState(false);

    function take(found: Stacks) {
        setOffered(found);
        setStack(now => (found.stacks.some(one => one.name === now && one.missing.length === 0) ? now : found.stacks.find(one => one.missing.length === 0)?.name ?? ''));
    }

    useEffect(() => {
        getStacks()
            .then(found => { take(found); setWhere(found.home ?? ''); setChoosing(!found.home); })
            .catch(problem => setError(reason(problem, 'Could not load the stacks')));
    }, []);

    useEffect(() => {
        function handleKey(e: KeyboardEvent) {
            if (e.key === 'Escape') onClose();
        }

        window.addEventListener('keydown', handleKey);
        return () => window.removeEventListener('keydown', handleKey);
    }, [onClose]);

    async function act<T>(work: () => Promise<T>, fallback: string, then: (result: T) => void) {
        setBusy(true);
        setError('');

        try {
            then(await work());
        } catch (problem) {
            setError(reason(problem, fallback));
        } finally {
            setBusy(false);
        }
    }

    const own = (offered?.stacks ?? []).filter(one => one.own).map(one => ({ name: one.name, steps: one.steps }));
    const chosen = offered?.stacks.find(one => one.name === stack);
    // The stacks whose packages the chosen one takes: itself, or the ones it is made of
    const taking = (chosen ? (chosen.parts.length ? chosen.parts.map(part => offered!.stacks.find(one => one.name === part)) : [chosen]) : []).filter(one => one?.packages).map(one => one!);
    const stores = (offered?.store ?? []).filter(kind => taking.some(one => one.packages === kind.kind));
    const typedFor = (one: { name: string; extra: string[] }) => extra[one.name] ?? one.extra.join(' ');
    const asList = (text: string) => text.split(/[\s,]+/).filter(Boolean);

    function make(e: React.FormEvent) {
        e.preventDefault();
        act(async () => {
            const made = await newProject(name.trim(), stack, where, git);

            // The project is made either way. If GitHub says no, it opens and says why, and can be published from its Git panel
            const notice = git && onGitHub && signedIn
                ? await publishProject(made.project.id, name.trim().replace(/[^A-Za-z0-9._-]+/g, '-'), true).then(() => '', problem => `The project was made, but it is not on GitHub yet: ${problem instanceof Error ? problem.message : 'GitHub said no.'} You can publish it from its Git panel.`)
                : '';

            return { ...made, notice };
        }, 'Could not make the project', made => onMade(made.project, made.notice || undefined));
    }

    return (
        <div className="modalOverlay" onMouseDown={e => e.target === e.currentTarget && onClose()}>
            <form className="modal newProject" role="dialog" aria-modal="true" aria-label="New project" onSubmit={make}>
                <h2>New project</h2>

                <label className="newField">
                    Name
                    <input autoFocus value={name} maxLength={80} placeholder="The name of its folder" spellCheck={false} onChange={e => setName(e.target.value)} />
                </label>

                <div className="newField">
                    Built with
                    <div className="stackList" role="radiogroup" aria-label="Built with">
                        {offered?.stacks.map(one => (
                            <label key={one.name} className={`stackRow ${one.name === stack ? 'chosen' : ''} ${one.missing.length > 0 ? 'off' : ''}`}>
                                <input type="radio" name="stack" checked={one.name === stack} disabled={one.missing.length > 0} onChange={() => setStack(one.name)} />
                                <span className="stackName">{one.name}</span>
                                <span className="stackAbout" title={one.own ? one.steps.join('\n') : undefined}>
                                    {one.missing.length > 0 ? `Needs ${one.missing.join(' and ')}, which ${one.missing.length === 1 ? 'is' : 'are'} not on this computer.` : one.own ? one.steps.join(', then ') || 'Just the folder.' : one.about}
                                </span>
                                {one.own && (
                                    <button type="button" className="treeButton" aria-label={`Remove ${one.name}`} title="Remove this stack of yours" disabled={busy} onClick={() => act(() => setOwnStacks(own.filter(other => other.name !== one.name)), 'Could not save your stacks', take)}>
                                        <Trash2 size={13} />
                                    </button>
                                )}
                            </label>
                        ))}
                    </div>
                    {adding ? (
                        <div className="stackAdd">
                            <input aria-label="Name of your stack" autoFocus value={adding.name} maxLength={80} placeholder="What to call it" onChange={e => setAdding({ ...adding, name: e.target.value })} />
                            <textarea aria-label="Its commands, one on each line" rows={3} value={adding.steps} placeholder="The commands that set it up, one on each line. They run in the new folder" spellCheck={false} onChange={e => setAdding({ ...adding, steps: e.target.value })} />
                            <div className="modalActions">
                                <button type="button" className="secondaryButton" onClick={() => setAdding(null)}>Cancel</button>
                                <button
                                    type="button" className="secondaryButton" disabled={busy || !adding.name.trim()}
                                    onClick={() => act(() => setOwnStacks([...own, { name: adding.name, steps: adding.steps.split('\n') }]), 'Could not save your stacks', found => { take(found); setStack(adding.name.trim()); setAdding(null); })}
                                >
                                    Save this stack
                                </button>
                            </div>
                        </div>
                    ) : (
                        <button type="button" className="linkButton stackOwn" onClick={() => setAdding({ name: '', steps: '' })}>Add a stack of your own</button>
                    )}
                </div>

                {taking.length > 0 && (
                    <div className="newField" role="group" aria-label="Packages">
                        Packages
                        {taking.map(one => (
                            <div key={one.name} className="stackPackages">
                                <label htmlFor={`extra-${one.name}`}>{taking.length > 1 ? `${one.name}: ` : ''}{one.listed.length ? `Comes with ${one.listed.join(', ')}. ` : ''}Add to every new {one.name} project:</label>
                                <div className="stackPackagesRow">
                                    <input id={`extra-${one.name}`} value={typedFor(one)} placeholder={one.packages === 'python' ? 'sqlalchemy pydantic-settings' : 'zustand @tanstack/react-query'} spellCheck={false} onChange={e => setExtra({ ...extra, [one.name]: e.target.value })} />
                                    <button
                                        type="button" className="secondaryButton" disabled={busy || asList(typedFor(one)).join(' ') === one.extra.join(' ')}
                                        onClick={() => act(() => setStackPackages(one.name, asList(typedFor(one))), 'Could not save those packages', found => { take(found); setExtra(({ [one.name]: _saved, ...rest }) => rest); })}
                                    >
                                        Save
                                    </button>
                                </div>
                            </div>
                        ))}
                        {stores.map(kind => (
                            <div key={kind.kind} className="stackStore">
                                {kind.shared ? (
                                    <span>{kind.title} packages are kept once on this computer ({kind.installer}), so a new project links them in and downloads nothing it has had before.</span>
                                ) : (
                                    <>
                                        <span>{kind.title} packages are downloaded again for every project ({kind.plain}).</span>
                                        <button type="button" className="linkButton" disabled={busy} title={`Installs ${kind.installer}, which keeps one copy of each package for every project`} onClick={() => act(() => sharePackages(kind.kind), 'Could not set that up', take)}>Keep them once instead</button>
                                    </>
                                )}
                            </div>
                        ))}
                    </div>
                )}

                <div className="newField">
                    Goes in
                    {choosing ? (
                        <div className="newWhere browsing">
                            <FolderBrowser start={where} onPlace={setPlace} onError={setError} />
                            <div className="modalActions">
                                {where && <button type="button" className="secondaryButton" onClick={() => setChoosing(false)}>Cancel</button>}
                                <button type="button" className="secondaryButton" disabled={!place} onClick={() => { setWhere(place!.path); setChoosing(false); }}>Put new projects in {place?.name ?? 'this folder'}</button>
                            </div>
                        </div>
                    ) : (
                        <div className="newWhere">
                            <span className="folderPath" title={where}>{where}{name.trim() && <b>{where.includes('\\') ? '\\' : '/'}{name.trim()}</b>}</span>
                            <button type="button" className="secondaryButton" onClick={() => setChoosing(true)}>Change</button>
                        </div>
                    )}
                </div>

                <label className="newCheck">
                    <input type="checkbox" checked={git} onChange={e => setGit(e.target.checked)} />
                    Start a git repository in it
                </label>
                <label className="newCheck" title="Needs you to be signed in to GitHub in this app: the Git panel of any project, or Clone from GitHub, has the sign-in">
                    <input type="checkbox" checked={git && signedIn && onGitHub} disabled={!git || !signedIn} onChange={e => setOnGitHub(e.target.checked)} />
                    Make a private repository on GitHub for it too{signedIn ? '' : ' (sign in to GitHub first, from Clone from GitHub or any project\'s Git panel)'}
                </label>

                {error && <div className="agentError" role="alert">{error}</div>}

                <div className="modalActions">
                    <button type="button" className="secondaryButton" onClick={onClose}>Close</button>
                    <button type="submit" className="primaryButton" disabled={busy || choosing || !name.trim() || !stack || !where}>Make {name.trim() || 'the project'}</button>
                </div>
            </form>
        </div>
    );
}
