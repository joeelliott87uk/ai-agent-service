import { useEffect, useState } from 'react';
import { Check, Pencil, Trash2, X } from 'lucide-react';
import { addNote, deleteNote, getNotes, updateNote, type Agent, type Note } from '../api';

const MAX_NOTE_CHARS = 300;
const MAX_NOTES = 50;

type NotesModalProps = {
    agent: Agent;
    onClose: () => void;
};

export default function NotesModal({ agent, onClose }: NotesModalProps) {
    const [notes, setNotes] = useState<Note[]>([]);
    const [loaded, setLoaded] = useState(false);
    const [draft, setDraft] = useState('');
    const [editingId, setEditingId] = useState<number | null>(null);
    const [editText, setEditText] = useState('');
    const [error, setError] = useState('');

    useEffect(() => {
        getNotes(agent.id)
            .then(setNotes)
            .catch(() => setError('Could not load notes.'))
            .finally(() => setLoaded(true));
    }, [agent.id]);

    useEffect(() => {
        function handleKey(e: KeyboardEvent) {
            if (e.key === 'Escape') onClose();
        }
        window.addEventListener('keydown', handleKey);
        return () => window.removeEventListener('keydown', handleKey);
    }, [onClose]);

    async function attempt(action: () => Promise<void>) {
        setError('');
        try {
            await action();
        } catch (err) {
            setError(err instanceof Error ? err.message : 'Something went wrong.');
        }
    }

    function handleAdd(e: React.FormEvent) {
        e.preventDefault();
        const text = draft.trim();
        if (!text) return;

        attempt(async () => {
            const note = await addNote(agent.id, text);
            setNotes(prev => [note, ...prev.filter(n => n.id !== note.id)]);
            setDraft('');
        });
    }

    function startEditing(note: Note) {
        setEditingId(note.id);
        setEditText(note.text);
    }

    function handleSave(note: Note) {
        const text = editText.trim();
        if (!text) return;

        attempt(async () => {
            const saved = await updateNote(note.id, text);
            setNotes(prev => prev.map(n => (n.id === saved.id ? saved : n)));
            setEditingId(null);
        });
    }

    function handleDelete(note: Note) {
        attempt(async () => {
            await deleteNote(note.id);
            setNotes(prev => prev.filter(n => n.id !== note.id));
        });
    }

    return (
        <div className="modalOverlay" onMouseDown={e => { if (e.target === e.currentTarget) onClose(); }}>
            <div className="modal" role="dialog" aria-modal="true" aria-label={`${agent.name}'s notes`}>
                <h2>{agent.name}'s notes</h2>
                <p className="headshotHint">
                    What {agent.name} remembers between chats. {notes.length} of {MAX_NOTES} notes.
                </p>

                <form className="agentForm" onSubmit={handleAdd}>
                    <textarea
                        className="noteInput"
                        value={draft}
                        onChange={e => setDraft(e.target.value)}
                        maxLength={MAX_NOTE_CHARS}
                        placeholder={`Tell ${agent.name} something to remember...`}
                        aria-label="New note"
                    />
                    <div className="noteActions">
                        <span className="headshotHint">{draft.length} / {MAX_NOTE_CHARS}</span>
                        <button type="submit" className="primaryButton" disabled={!draft.trim()}>Add note</button>
                    </div>
                </form>

                {error && <div className="agentError">{error}</div>}

                <div className="noteList">
                    {notes.map(note => (
                        <div key={note.id} className="noteRow">
                            {editingId === note.id ? (
                                <div className="noteEdit">
                                    <textarea
                                        className="noteInput"
                                        value={editText}
                                        onChange={e => setEditText(e.target.value)}
                                        maxLength={MAX_NOTE_CHARS}
                                        aria-label="Note text"
                                    />
                                    <div className="noteButtons">
                                        <button type="button" className="iconButton" aria-label="Save note" onClick={() => handleSave(note)}>
                                            <Check size={16} />
                                        </button>
                                        <button type="button" className="iconButton" aria-label="Cancel editing" onClick={() => setEditingId(null)}>
                                            <X size={16} />
                                        </button>
                                    </div>
                                </div>
                            ) : (
                                <>
                                    <div className="noteText">
                                        <div>{note.text}</div>
                                        <div className="headshotHint">
                                            {note.source === 'user' ? 'Added by you' : `Saved by ${agent.name}`}
                                        </div>
                                    </div>
                                    <div className="noteButtons">
                                        <button type="button" className="iconButton" aria-label="Edit note" onClick={() => startEditing(note)}>
                                            <Pencil size={16} />
                                        </button>
                                        <button type="button" className="iconButton" aria-label="Delete note" onClick={() => handleDelete(note)}>
                                            <Trash2 size={16} />
                                        </button>
                                    </div>
                                </>
                            )}
                        </div>
                    ))}
                    {loaded && notes.length === 0 && !error && (
                        <div className="agentEmpty">No notes yet. {agent.name} will add some as you chat, or you can add your own.</div>
                    )}
                </div>

                <div className="modalActions">
                    <button type="button" className="secondaryButton" onClick={onClose}>Close</button>
                </div>
            </div>
        </div>
    );
}