import { useEffect, useState } from 'react';
import { getProjectRemote, publishProject, type GitHubStatus, type Project, type ProjectRemote } from '../api';
import GitHubSignIn from './GitHubSignIn';

// Git for a project. For now: signing in to GitHub, and putting the project there. The rest of the panel (changes,
// commits, branches) comes in the next part of this phase
export default function GitView({ project }: { project: Project }) {
    const [who, setWho] = useState<GitHubStatus | null>(null);
    const [remote, setRemote] = useState<ProjectRemote | null>(null);
    const [name, setName] = useState(project.name.trim().replace(/[^A-Za-z0-9._-]+/g, '-'));
    const [isPrivate, setIsPrivate] = useState(true);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState('');

    useEffect(() => { getProjectRemote(project.id).then(setRemote).catch(() => {}); }, [project.id]);

    async function publish(e: React.FormEvent) {
        e.preventDefault();
        setBusy(true);
        setError('');

        try {
            setRemote(await publishProject(project.id, name.trim(), isPrivate));
        } catch (problem) {
            setError(problem instanceof Error ? problem.message : 'Could not put the project on GitHub');
        } finally {
            setBusy(false);
        }
    }

    return (
        <div className="gitView">
            <GitHubSignIn onChange={setWho} />

            <div className="jobSection">This project</div>
            {error && <div className="agentError" role="alert">{error}</div>}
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
                    <button type="submit" className="primaryButton gitHubWide" disabled={busy || !who?.signed_in || !name.trim()} title={who?.signed_in ? '' : 'Sign in to GitHub first'}>{busy ? 'Publishing…' : 'Publish to GitHub'}</button>
                </form>
            )}
        </div>
    );
}
