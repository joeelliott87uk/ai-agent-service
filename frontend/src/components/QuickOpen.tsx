import { useEffect, useRef, useState } from 'react';
import { File } from 'lucide-react';
import { findProjectFiles } from '../api';

type QuickOpenProps = {
    projectId: string;
    onOpen: (path: string) => void;
    onClose: () => void;
    onCommands?: () => void;  // asked for by typing > first, the way to everything else that can be done
};

const WAIT_MS = 120;  // how long typing must pause before the project is searched

// Finds a file by typing part of its name, and opens it with Enter
export default function QuickOpen({ projectId, onOpen, onClose, onCommands }: QuickOpenProps) {
    const [typed, setTyped] = useState('');
    const [found, setFound] = useState<{ files: string[]; more: boolean } | null>(null);
    const [chosen, setChosen] = useState(0);
    const [error, setError] = useState('');
    const input = useRef<HTMLInputElement>(null);

    useEffect(() => { input.current?.focus(); }, []);

    useEffect(() => {
        let current = true;
        const timer = setTimeout(() => {
            findProjectFiles(projectId, typed)
                .then(result => { if (current) { setFound(result); setChosen(0); setError(''); } })
                .catch(problem => { if (current) setError(problem instanceof Error ? problem.message : 'Could not search the project'); });
        }, typed ? WAIT_MS : 0);

        return () => { current = false; clearTimeout(timer); };
    }, [projectId, typed]);

    function handleKey(e: React.KeyboardEvent) {
        const files = found?.files ?? [];

        if (e.key === 'Escape') {
            onClose();
        } else if (e.key === 'ArrowDown' && files.length > 0) {
            e.preventDefault();
            setChosen(now => (now + 1) % files.length);
        } else if (e.key === 'ArrowUp' && files.length > 0) {
            e.preventDefault();
            setChosen(now => (now - 1 + files.length) % files.length);
        } else if (e.key === 'Enter' && files[chosen]) {
            e.preventDefault();
            onOpen(files[chosen]);
        }
    }

    return (
        <div className="quickOverlay" onMouseDown={e => e.target === e.currentTarget && onClose()}>
            <div className="quickOpen" role="dialog" aria-modal="true" aria-label="Open a file by name">
                <input
                    ref={input} aria-label="File name" value={typed} placeholder={onCommands ? "Type part of a file's name, or > for commands" : "Type part of a file's name"} spellCheck={false}
                    onChange={e => (onCommands && e.target.value.startsWith('>') ? onCommands() : setTyped(e.target.value))} onKeyDown={handleKey}
                />
                <div className="quickList" role="listbox" aria-label="Files found">
                    {found?.files.map((path, index) => {
                        const cut = path.lastIndexOf('/') + 1;

                        return (
                            <button
                                key={path} type="button" role="option" aria-selected={index === chosen} className={`quickItem ${index === chosen ? 'chosen' : ''}`}
                                onMouseEnter={() => setChosen(index)} onClick={() => onOpen(path)}
                            >
                                <File size={16} />
                                <span className="quickName">{path.slice(cut)}</span>
                                <span className="quickFolder">{path.slice(0, Math.max(cut - 1, 0))}</span>
                            </button>
                        );
                    })}
                    {found && found.files.length === 0 && <div className="folderEmpty">No file matches that.</div>}
                    {found?.more && <div className="quickMore">More files match. Keep typing to narrow it down.</div>}
                    {error && <div className="agentError" role="alert">{error}</div>}
                </div>
            </div>
        </div>
    );
}
