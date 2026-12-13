import { useEffect, useRef, useState } from 'react';
import type { Model } from '../api';

const DATED = /-\d{4}-\d{2}-\d{2}$/;
const SHOWN_AT_ONCE = 50;  // a provider can list hundreds of models, so the list shows the best matches and asks for more letters

type ModelPickerProps = {
    models: Model[];
    value: string;
    disabled?: boolean;
    suggested?: string | null;
    showDated?: boolean;
    opens?: 'up' | 'down';
    onChange: (modelId: string) => void;
};

export default function ModelPicker({ models, value, disabled = false, suggested, showDated = false, opens = 'down', onChange }: ModelPickerProps) {
    const [open, setOpen] = useState(false);
    const [query, setQuery] = useState('');
    const [active, setActive] = useState(0);
    const box = useRef<HTMLDivElement>(null);

    useEffect(() => {
        if (!open) return;

        function outside(e: MouseEvent) {
            if (box.current && !box.current.contains(e.target as Node)) setOpen(false);
        }
        document.addEventListener('mousedown', outside);
        return () => document.removeEventListener('mousedown', outside);
    }, [open]);

    // Every word typed must be in the model's name or its provider's, in any order
    const words = query.toLowerCase().split(/\s+/).filter(Boolean);
    const found = models
        .filter(m => showDated || !DATED.test(m.id) || m.id === value)
        .filter(m => words.every(word => `${m.provider} ${m.id}`.toLowerCase().includes(word)));
    const shown = found.slice(0, SHOWN_AT_ONCE);
    const listed = models.some(m => m.id === value);

    function choose(modelId: string) {
        setOpen(false);
        if (modelId !== value) onChange(modelId);
    }

    function toggle() {
        setQuery('');
        setActive(0);
        setOpen(!open);
    }

    function handleKey(e: React.KeyboardEvent) {
        if (e.key === 'Escape') {
            e.stopPropagation();
            setOpen(false);
        } else if (e.key === 'ArrowDown') {
            e.preventDefault();
            setActive(Math.min(active + 1, shown.length - 1));
        } else if (e.key === 'ArrowUp') {
            e.preventDefault();
            setActive(Math.max(active - 1, 0));
        } else if (e.key === 'Enter') {
            e.preventDefault();
            if (shown[active]) choose(shown[active].id);
        }
    }

    return (
        <div className="modelSearch" ref={box}>
            <button type="button" className="modelPicker" aria-label="Model" aria-haspopup="listbox" aria-expanded={open} disabled={disabled} onClick={toggle}>
                {value ? `${value}${listed ? '' : ' (unavailable)'}` : 'Choose a model'}
            </button>
            {open && (
                <div className={`modelMenu ${opens}`}>
                    <input
                        type="search"
                        aria-label="Search models"
                        placeholder={`Search ${models.length} models`}
                        autoFocus
                        value={query}
                        onChange={e => { setQuery(e.target.value); setActive(0); }}
                        onKeyDown={handleKey}
                    />
                    <ul role="listbox" aria-label="Models">
                        {shown.map((m, index) => (
                            <li key={m.id} className="modelOption">
                                {(index === 0 || shown[index - 1].provider !== m.provider) && <div className="modelGroup">{m.provider}</div>}
                                <button
                                    type="button"
                                    role="option"
                                    aria-selected={m.id === value}
                                    className={index === active ? 'active' : ''}
                                    onMouseEnter={() => setActive(index)}
                                    onClick={() => choose(m.id)}
                                >
                                    {m.id}{m.id === suggested ? ' (suggested)' : ''}
                                </button>
                            </li>
                        ))}
                        {found.length === 0 && <li className="modelNote">No model matches.</li>}
                        {found.length > shown.length && <li className="modelNote">{found.length - shown.length} more. Type more of the name to narrow it down.</li>}
                    </ul>
                </div>
            )}
        </div>
    );
}
