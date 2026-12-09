import { useEffect, useRef, useState } from 'react';
import { ChevronDown, History, Plus, Trash2 } from 'lucide-react';
import type { ChatSummary } from '../api';

type ChatHistoryProps = {
    chats: ChatSummary[];
    activeId: string | null;
    disabled: boolean;
    onOpen: (id: string) => void;
    onNew: () => void;
    onDelete: (chat: ChatSummary) => void;
};

function shortDate(iso: string) {
    return new Date(iso).toLocaleDateString(undefined, { day: 'numeric', month: 'short' });
}

export default function ChatHistory({ chats, activeId, disabled, onOpen, onNew, onDelete }: ChatHistoryProps) {
    const [open, setOpen] = useState(false);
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

    function choose(action: () => void) {
        setOpen(false);
        action();
    }

    return (
        <div className="agentPicker" ref={ref}>
            <button type="button" className="pickerButton" disabled={disabled} onClick={() => setOpen(!open)}>
                <History size={16} />
                <span className="pickerName">Chats</span>
                <ChevronDown size={16} />
            </button>

            {open && (
                <div className="pickerPanel">
                    <div className="pickerList">
                        <button type="button" className="pickerOption" onClick={() => choose(onNew)}>
                            <Plus size={16} />
                            <span className="pickerOptionName">New chat</span>
                        </button>
                        {chats.map(chat => (
                            <div key={chat.id} className={`pickerOption${chat.id === activeId ? ' selected' : ''}`}>
                                <button type="button" className="historyOpen" onClick={() => choose(() => onOpen(chat.id))}>
                                    <span className="pickerText">
                                        <span className="pickerOptionName">{chat.title}</span>
                                        <span className="pickerOptionDescription">{shortDate(chat.updated_at)}</span>
                                    </span>
                                </button>
                                <button
                                    type="button"
                                    className="iconButton"
                                    aria-label={`Delete ${chat.title}`}
                                    onClick={() => onDelete(chat)}
                                >
                                    <Trash2 size={16} />
                                </button>
                            </div>
                        ))}
                        {chats.length === 0 && <div className="pickerEmpty">No saved chats yet</div>}
                    </div>
                </div>
            )}
        </div>
    );
}