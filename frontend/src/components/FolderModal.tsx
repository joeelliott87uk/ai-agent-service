import { useEffect, useState } from 'react';
import { Folder } from 'lucide-react';
import { forgetFolder, trustFolder, putFolderInUse, type FolderBrowse, type FolderList } from '../api';
import FolderBrowser from './FolderBrowser';

type FolderModalProps = {
    agentId: string;
    agentName: string;
    folders: FolderList;
    onChange: (folders: FolderList) => void;
    onClose: () => void;
};

export default function FolderModal({ agentId, agentName, folders, onChange, onClose }: FolderModalProps) {
    const [place, setPlace] = useState<FolderBrowse | null>(null);
    const [asking, setAsking] = useState<string | null>(null);  // the folder the trust question is about
    const [error, setError] = useState('');
    const [busy, setBusy] = useState(false);
    const full = folders.folders.length >= folders.max_folders;

    useEffect(() => {
        function handleKey(e: KeyboardEvent) {
            if (e.key === 'Escape') onClose();
        }
        window.addEventListener('keydown', handleKey);
        return () => window.removeEventListener('keydown', handleKey);
    }, [onClose]);

    async function act(work: () => Promise<FolderList>, done?: () => void) {
        setBusy(true);
        setError('');

        try {
            onChange(await work());
            done?.();
        } catch (problem) {
            setError(problem instanceof Error ? problem.message : 'That did not work');
        } finally {
            setBusy(false);
        }
    }

    if (asking !== null) {
        return (
            <div className="modalOverlay">
                <div className="modal" role="dialog" aria-modal="true" aria-label="Trust this folder">
                    <h2>Do you trust this folder?</h2>
                    <div className="folderPath">{asking}</div>
                    <ul className="folderTerms">
                        <li>{agentName} can read, change and delete the files inside it, and run commands there.</li>
                        <li>{agentName} cannot reach anything outside it.</li>
                        <li>The folder itself can never be deleted, and you can stop trusting it at any time.</li>
                    </ul>
                    {error && <div className="agentError" role="alert">{error}</div>}
                    <div className="modalActions">
                        <button type="button" className="secondaryButton" onClick={() => { setAsking(null); setError(''); }}>No, go back</button>
                        <button type="button" className="primaryButton" disabled={busy} onClick={() => act(() => trustFolder(agentId, asking), onClose)}>
                            Yes, trust this folder
                        </button>
                    </div>
                </div>
            </div>
        );
    }

    return (
        <div className="modalOverlay" onMouseDown={e => e.target === e.currentTarget && onClose()}>
            <div className="modal folderModal" role="dialog" aria-modal="true" aria-label="Add a folder">
                <h2>Add a folder</h2>
                <p className="headshotHint">A folder is for a project, such as a codebase. {agentName} works in it directly, on your real files.</p>

                {folders.folders.length > 0 && (
                    <div className="folderTrusted">
                        {folders.folders.map(folder => (
                            <div key={folder.id} className="folderRow">
                                <Folder size={16} />
                                <div className="folderRowText">
                                    <div className="folderRowName">{folder.name}{folder.in_use && <span className="folderTag">In use</span>}{folder.missing && <span className="folderTag">Missing</span>}</div>
                                    <div className="folderRowPath">{folder.path}</div>
                                </div>
                                <button type="button" className="linkButton" disabled={busy} onClick={() => act(() => putFolderInUse(agentId, folder.in_use ? null : folder.id))}>
                                    {folder.in_use ? 'Stop using' : 'Use'}
                                </button>
                                <button type="button" className="linkButton" disabled={busy} title="Ends the trust. The folder and its files are not touched" onClick={() => act(() => forgetFolder(agentId, folder.id))}>
                                    Remove
                                </button>
                            </div>
                        ))}
                    </div>
                )}

                {full ? (
                    <p className="headshotHint">
                        {agentName} has {folders.max_folders === 1 ? 'its one trusted folder' : `its ${folders.max_folders} trusted folders`}. Remove one to add another.
                    </p>
                ) : (
                    <FolderBrowser start={place?.path} onPlace={setPlace} onError={setError} />
                )}

                {error && <div className="agentError" role="alert">{error}</div>}

                <div className="modalActions">
                    <button type="button" className="secondaryButton" onClick={onClose}>Close</button>
                    {!full && (
                        <button type="button" className="primaryButton" disabled={!place} onClick={() => place && setAsking(place.path)}>
                            Choose {place ? place.name : 'this folder'}
                        </button>
                    )}
                </div>
            </div>
        </div>
    );
}
