import { useEffect, useRef, useState } from 'react';

// One thing the page can do, by name. keys is the shortcut for it, when it has one, shown beside the name
export type Command = { name: string; keys?: string; run: () => void };

type CommandPaletteProps = {
    commands: Command[];
    onClose: () => void;
};

// Every word typed must be in the name, in any order
function matches(name: string, typed: string) {
    const lower = name.toLowerCase();

    return typed.toLowerCase().split(/\s+/).every(word => lower.includes(word));
}

// Everything the Code page can do, found by typing part of its name. What it lists is whatever it is given
export default function CommandPalette({ commands, onClose }: CommandPaletteProps) {
    const [typed, setTyped] = useState('');
    const [chosen, setChosen] = useState(0);
    const input = useRef<HTMLInputElement>(null);
    const found = commands.filter(command => matches(command.name, typed.trim()));

    useEffect(() => { input.current?.focus(); }, []);
    useEffect(() => { setChosen(0); }, [typed]);

    function run(command: Command | undefined) {
        if (!command) return;

        onClose();
        command.run();
    }

    function handleKey(e: React.KeyboardEvent) {
        if (e.key === 'Escape') {
            onClose();
        } else if (e.key === 'ArrowDown' && found.length > 0) {
            e.preventDefault();
            setChosen(now => (now + 1) % found.length);
        } else if (e.key === 'ArrowUp' && found.length > 0) {
            e.preventDefault();
            setChosen(now => (now - 1 + found.length) % found.length);
        } else if (e.key === 'Enter') {
            e.preventDefault();
            run(found[chosen]);
        }
    }

    return (
        <div className="quickOverlay" onMouseDown={e => e.target === e.currentTarget && onClose()}>
            <div className="quickOpen" role="dialog" aria-modal="true" aria-label="Commands">
                <input ref={input} aria-label="Command" value={typed} placeholder="Type what you want to do" spellCheck={false} onChange={e => setTyped(e.target.value)} onKeyDown={handleKey} />
                <div className="quickList" role="listbox" aria-label="Commands found">
                    {found.map((command, index) => (
                        <button
                            key={command.name} type="button" role="option" aria-selected={index === chosen} className={`quickItem command ${index === chosen ? 'chosen' : ''}`}
                            onMouseEnter={() => setChosen(index)} onClick={() => run(command)}
                        >
                            <span className="quickName">{command.name}</span>
                            <span className="quickKeys">{command.keys ?? ''}</span>
                        </button>
                    ))}
                    {found.length === 0 && <div className="folderEmpty">Nothing by that name.</div>}
                </div>
            </div>
        </div>
    );
}
