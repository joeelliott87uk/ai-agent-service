import { useEffect, useRef, useState } from 'react';
import { recall } from '../history';

type TerminalHistoryProps = {
    projectId: string;
    onPick: (command: string) => void;  // puts the command at the prompt, for the owner to change or run
    onClose: () => void;
};

// The commands run in this project's terminals, newest first, found by typing part of one. Choosing one puts it at the
// prompt and does not run it
export default function TerminalHistory({ projectId, onPick, onClose }: TerminalHistoryProps) {
    const [typed, setTyped] = useState('');
    const [chosen, setChosen] = useState(0);
    const past = useRef(recall(projectId).reverse());
    const input = useRef<HTMLInputElement>(null);
    const words = typed.toLowerCase().split(/\s+/).filter(Boolean);
    const found = past.current.filter(one => words.every(word => one.command.toLowerCase().includes(word)));

    useEffect(() => { input.current?.focus(); }, []);
    useEffect(() => { setChosen(0); }, [typed]);

    function handleKey(e: React.KeyboardEvent) {
        if (e.key === 'Escape') {
            onClose();
        } else if (e.key === 'ArrowDown' && found.length > 0) {
            e.preventDefault();
            setChosen(now => (now + 1) % found.length);
        } else if (e.key === 'ArrowUp' && found.length > 0) {
            e.preventDefault();
            setChosen(now => (now - 1 + found.length) % found.length);
        } else if (e.key === 'Enter' && found[chosen]) {
            e.preventDefault();
            onPick(found[chosen].command);
        }
    }

    return (
        <div className="quickOverlay" onMouseDown={e => e.target === e.currentTarget && onClose()}>
            <div className="quickOpen" role="dialog" aria-modal="true" aria-label="Commands run before">
                <input ref={input} aria-label="Find a command" value={typed} placeholder="Type part of a command you ran" spellCheck={false} onChange={e => setTyped(e.target.value)} onKeyDown={handleKey} />
                <div className="quickList" role="listbox" aria-label="Commands found">
                    {found.map((one, index) => (
                        <button
                            key={`${one.when} ${index}`} type="button" role="option" aria-selected={index === chosen} className={`quickItem past ${index === chosen ? 'chosen' : ''}`}
                            title={one.command} onMouseEnter={() => setChosen(index)} onClick={() => onPick(one.command)}
                        >
                            <span className={`light ${one.code === 0 ? 'green' : 'red'}`} role="img" aria-label={one.code === 0 ? 'It worked' : `It failed, with code ${one.code}`} />
                            <span className="quickFolder">{one.command}</span>
                        </button>
                    ))}
                    {found.length === 0 && <div className="folderEmpty">{past.current.length === 0 ? 'No commands yet. The ones you run in PowerShell or bash are kept here.' : 'No command matches that.'}</div>}
                </div>
            </div>
        </div>
    );
}
