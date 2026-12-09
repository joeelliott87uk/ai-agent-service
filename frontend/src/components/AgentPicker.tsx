import { useEffect, useRef, useState } from 'react';
import { ChevronDown, Search } from 'lucide-react';
import Avatar from './Avatar';
import type { Agent } from '../api';

type AgentPickerProps = {
    agents: Agent[];
    selected: Agent | null;
    onSelect: (agent: Agent) => void;
};

export default function AgentPicker({ agents, selected, onSelect }: AgentPickerProps) {
    const [open, setOpen] = useState(false);
    const [query, setQuery] = useState('');
    const ref = useRef<HTMLDivElement>(null);

    useEffect(() => {
        if (!open) return;

        function handleClick(e: MouseEvent) {
            if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false);
        }
        function handleKey(e: KeyboardEvent) {
            if (e.key === 'Escape') setOpen(false);
        }

        document.addEventListener('mousedown', handleClick);
        document.addEventListener('keydown', handleKey);
        return () => {
            document.removeEventListener('mousedown', handleClick);
            document.removeEventListener('keydown', handleKey);
        };
    }, [open]);

    const needle = query.trim().toLowerCase();
    const visible = agents.filter(a =>
        a.name.toLowerCase().includes(needle) || a.description.toLowerCase().includes(needle)
    );

    function choose(agent: Agent) {
        onSelect(agent);
        setOpen(false);
        setQuery('');
    }

    return (
        <div className="agentPicker" ref={ref}>
            <button type="button" className="pickerButton" onClick={() => setOpen(!open)}>
                {selected && <Avatar name={selected.name} headshot={selected.headshot} size={1.75} />}
                <span className="pickerName">{selected ? selected.name : 'Choose an agent'}</span>
                <ChevronDown size={16} />
            </button>

            {open && (
                <div className="pickerPanel">
                    <div className="pickerSearch">
                        <Search size={16} />
                        <input
                            autoFocus
                            value={query}
                            onChange={e => setQuery(e.target.value)}
                            placeholder="Search agents..."
                        />
                    </div>
                    <div className="pickerList">
                        {visible.map(agent => (
                            <button
                                type="button"
                                key={agent.id}
                                className={`pickerOption${agent.id === selected?.id ? ' selected' : ''}`}
                                onClick={() => choose(agent)}
                            >
                                <Avatar name={agent.name} headshot={agent.headshot} size={2}  />
                                <span className="pickerText">
                                    <span className="pickerOptionName">{agent.name}</span>
                                    <span className="pickerOptionDescription">{agent.description}</span>
                                </span>
                            </button>
                        ))}
                        {visible.length === 0 && <div className="pickerEmpty">No agents found</div>}
                    </div>
                </div>
            )}
        </div>
    );
}