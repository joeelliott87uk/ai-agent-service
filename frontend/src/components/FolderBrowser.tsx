import { useEffect, useState } from 'react';
import { ArrowUp, Folder } from 'lucide-react';
import { browseFolders, type FolderBrowse } from '../api';

type FolderBrowserProps = {
    start?: string;  // the folder to begin in. Left out, it begins in the home folder
    onPlace: (place: FolderBrowse) => void;  // told each time the person arrives in a folder
    onError: (message: string) => void;  // an empty message clears the last one
};

// Looks through the folders on this computer, one level at a time, so one can be picked. It shows folder names only.
// Whatever uses it decides what picking a folder means
export default function FolderBrowser({ start = '', onPlace, onError }: FolderBrowserProps) {
    const [place, setPlace] = useState<FolderBrowse | null>(null);
    const [typed, setTyped] = useState('');

    function open(path: string) {
        onError('');
        browseFolders(path)
            .then(found => { setPlace(found); setTyped(found.path); onPlace(found); })
            .catch(problem => onError(problem instanceof Error ? problem.message : 'Could not open that folder'));
    }

    useEffect(() => { open(start); }, []);

    return (
        <>
            <form className="folderGo" onSubmit={e => { e.preventDefault(); open(typed); }}>
                <button type="button" className="iconButton" aria-label="Up one folder" disabled={!place?.parent} onClick={() => place?.parent && open(place.parent)}>
                    <ArrowUp size={16} />
                </button>
                <input aria-label="Folder path" value={typed} onChange={e => setTyped(e.target.value)} placeholder="Paste a folder path" spellCheck={false} />
                <button type="submit" className="secondaryButton">Go</button>
            </form>
            {place && place.roots.length > 1 && (
                <div className="folderRoots">
                    {place.roots.map(root => <button key={root.path} type="button" className="linkButton" onClick={() => open(root.path)}>{root.name}</button>)}
                </div>
            )}
            <div className="folderList">
                {place?.folders.map(folder => (
                    <button key={folder.path} type="button" className="folderItem" onClick={() => open(folder.path)}>
                        <Folder size={16} />
                        {folder.name}
                    </button>
                ))}
                {place && place.folders.length === 0 && <div className="folderEmpty">No folders in here.</div>}
            </div>
        </>
    );
}
