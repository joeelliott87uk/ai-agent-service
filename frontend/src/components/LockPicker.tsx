import { useEffect, useState } from 'react';
import { ArrowUp, File, Folder } from 'lucide-react';
import { getProjectFiles, setProjectLocks, type Project, type ProjectFolder } from '../api';

type LockPickerProps = {
    project: Project;
    onChange: (project: Project) => void;
    onClose: () => void;
};

function sizeOf(bytes: number) {
    const units = ['bytes', 'KB', 'MB', 'GB', 'TB'];
    let amount = bytes;
    let unit = 0;

    while (amount >= 1024 && unit < units.length - 1) {
        amount /= 1024;
        unit += 1;
    }

    return unit === 0 ? `${bytes} bytes` : `${amount >= 10 ? Math.round(amount) : amount.toFixed(1)} ${units[unit]}`;
}

// True when a path is the other one or inside it
function under(path: string, other: string) {
    return path === other || path.startsWith(`${other}/`);
}

// Looks through a project's files and folders, one level at a time, and locks the ones that are ticked. What is
// already locked shows ticked and cannot be unticked here: unlocking is done on the page, one path at a time
export default function LockPicker({ project, onChange, onClose }: LockPickerProps) {
    const [place, setPlace] = useState<ProjectFolder | null>(null);
    const [picked, setPicked] = useState<string[]>([]);
    const [error, setError] = useState('');
    const [busy, setBusy] = useState(false);

    function open(path: string) {
        setError('');
        getProjectFiles(project.id, path)
            .then(setPlace)
            .catch(problem => setError(problem instanceof Error ? problem.message : 'Could not open that folder'));
    }

    useEffect(() => { open(''); }, []);

    useEffect(() => {
        function handleKey(e: KeyboardEvent) {
            if (e.key === 'Escape') onClose();
        }
        window.addEventListener('keydown', handleKey);
        return () => window.removeEventListener('keydown', handleKey);
    }, [onClose]);

    function toggle(path: string) {
        // Ticking a folder covers what is in it, so anything ticked inside it is no longer needed on its own
        setPicked(prev => (prev.includes(path) ? prev.filter(other => other !== path) : [...prev.filter(other => !under(other, path)), path]));
    }

    async function lock() {
        setBusy(true);
        setError('');

        try {
            onChange(await setProjectLocks(project.id, [...project.locked.map(item => item.path), ...picked]));
            onClose();
        } catch (problem) {
            setError(problem instanceof Error ? problem.message : 'Could not lock those.');
            setBusy(false);
        }
    }

    const parent = place && place.path ? place.path.split('/').slice(0, -1).join('/') : null;

    return (
        <div className="modalOverlay" onMouseDown={e => e.target === e.currentTarget && onClose()}>
            <div className="modal folderModal" role="dialog" aria-modal="true" aria-label="Choose what to lock">
                <h2>Choose what to lock</h2>
                <p className="headshotHint">Tick the files and folders no agent may change. Locking a folder covers everything in it.</p>

                <div className="lockWhere">
                    <button type="button" className="iconButton" aria-label="Up one folder" disabled={parent === null} onClick={() => parent !== null && open(parent)}>
                        <ArrowUp size={16} />
                    </button>
                    <div className="lockCrumbs" title={place?.path || project.name}>{[project.name, ...(place?.path ? place.path.split('/') : [])].join(' / ')}</div>
                </div>

                <div className="folderList">
                    {place?.entries.map(entry => {
                        const covering = entry.locked_by ?? picked.find(path => path !== entry.path && under(entry.path, path)) ?? null;
                        const ticked = covering !== null || picked.includes(entry.path);
                        const note = entry.locked_by ? (entry.locked_by === entry.path ? 'Locked' : `In ${entry.locked_by}`) : covering ? `In ${covering}` : entry.size !== null ? sizeOf(entry.size) : '';

                        return (
                            <div key={entry.path} className="lockItem">
                                <input type="checkbox" aria-label={`Lock ${entry.path}`} checked={ticked} disabled={covering !== null} onChange={() => toggle(entry.path)} />
                                {entry.kind === 'folder' ? <Folder size={16} /> : <File size={16} />}
                                {entry.kind === 'folder'
                                    ? <button type="button" className="lockName" title={`Open ${entry.name}`} onClick={() => open(entry.path)}>{entry.name}</button>
                                    : <span className="lockName">{entry.name}</span>}
                                <span className="lockNote" title={note}>{note}</span>
                            </div>
                        );
                    })}
                    {place && place.entries.length === 0 && <div className="folderEmpty">Nothing in here.</div>}
                    {place?.more && <div className="folderEmpty">Only the first of these are shown. Lock the folder to cover them all.</div>}
                </div>

                {error && <div className="agentError" role="alert">{error}</div>}

                <div className="modalActions">
                    <button type="button" className="secondaryButton" onClick={onClose}>Close</button>
                    <button type="button" className="primaryButton" disabled={busy || picked.length === 0} onClick={lock}>
                        {picked.length === 0 ? 'Lock' : `Lock ${picked.length} ${picked.length === 1 ? 'item' : 'items'}`}
                    </button>
                </div>
            </div>
        </div>
    );
}
