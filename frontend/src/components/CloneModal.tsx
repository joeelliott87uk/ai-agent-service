import { useEffect, useState } from 'react';
import { cloneRepository, getRepositories, getStacks, type GitHubStatus, type Repository } from '../api';
import GitHubSignIn from './GitHubSignIn';

type CloneModalProps = { onMade: (projectId: string) => void; onClose: () => void };

// Bringing one of your repositories down from GitHub and opening it as a project, in the folder new projects go in
export default function CloneModal({ onMade, onClose }: CloneModalProps) {
    const [who, setWho] = useState<GitHubStatus | null>(null);
    const [found, setFound] = useState<Repository[] | null>(null);
    const [where, setWhere] = useState('');
    const [filter, setFilter] = useState('');
    const [busy, setBusy] = useState('');
    const [error, setError] = useState('');

    useEffect(() => { getStacks().then(stacks => setWhere(stacks.home ?? '')).catch(() => {}); }, []);

    useEffect(() => {
        if (who?.signed_in) getRepositories().then(setFound).catch(problem => setError(problem instanceof Error ? problem.message : 'Could not list your repositories'));
    }, [who?.signed_in]);

    async function clone(repo: string) {
        setBusy(repo);
        setError('');

        try {
            onMade((await cloneRepository(repo, where)).id);
        } catch (problem) {
            setError(problem instanceof Error ? problem.message : 'Could not bring that repository down');
            setBusy('');
        }
    }

    const shown = (found ?? []).filter(repo => repo.name.toLowerCase().includes(filter.trim().toLowerCase()));

    return (
        <div className="modalOverlay" onMouseDown={e => e.target === e.currentTarget && onClose()}>
            <div className="modal toolLibrary" role="dialog" aria-modal="true" aria-label="Clone from GitHub">
                <h2>Clone from GitHub</h2>
                <GitHubSignIn onChange={setWho} />
                {error && <div className="agentError" role="alert">{error}</div>}
                {who?.signed_in && (
                    <>
                        <div className="toolAdd cloneTop">
                            <label>Find a repository<input value={filter} placeholder="Type part of its name" autoComplete="off" onChange={e => setFilter(e.target.value)} /></label>
                            <label>Folder it goes in<input value={where} spellCheck={false} autoComplete="off" onChange={e => setWhere(e.target.value)} /></label>
                        </div>
                        {found === null && <div className="codeNone">Listing your repositories…</div>}
                        {found !== null && shown.length === 0 && <div className="codeNone">No repository matches.</div>}
                        <ul className="toolList" aria-label="Your repositories">
                            {shown.map(repo => (
                                <li key={repo.name} className="toolCard">
                                    <div className="accessText">
                                        <div className="accessName">{repo.name}</div>
                                        <div className="accessNote">{repo.private ? 'Private' : 'Public'}{repo.about ? `. ${repo.about}` : ''}</div>
                                    </div>
                                    <button type="button" className="secondaryButton" disabled={busy !== '' || !where.trim()} aria-label={`Clone ${repo.name}`} onClick={() => clone(repo.name)}>{busy === repo.name ? 'Cloning…' : 'Clone'}</button>
                                </li>
                            ))}
                        </ul>
                    </>
                )}
                <div className="modalActions">
                    <button type="button" className="primaryButton" onClick={onClose}>Close</button>
                </div>
            </div>
        </div>
    );
}
