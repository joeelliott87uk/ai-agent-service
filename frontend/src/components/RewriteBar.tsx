import { useEffect, useRef, useState } from 'react';

type RewriteBarProps = {
    lines: [number, number];  // the first and last selected line
    onAsk: (instruction: string) => Promise<void>;  // rewrites the selection. Throws with the reason when it could not
    onClose: () => void;
};

// Asks what should change in the selected lines, and has a model rewrite them where they stand. The change is one
// step in the editor, so Ctrl+Z takes it back
export default function RewriteBar({ lines, onAsk, onClose }: RewriteBarProps) {
    const [instruction, setInstruction] = useState('');
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState('');
    const box = useRef<HTMLInputElement>(null);

    useEffect(() => box.current?.focus(), []);

    async function submit(e: React.FormEvent) {
        e.preventDefault();

        if (!instruction.trim() || busy) return;

        setBusy(true);
        setError('');

        try {
            await onAsk(instruction.trim());
            onClose();
        } catch (problem) {
            setError(problem instanceof Error ? problem.message : 'Could not rewrite that');
            setBusy(false);
        }
    }

    return (
        <form className="rewriteBar" aria-label="Rewrite the selection" onSubmit={submit} onKeyDown={e => e.key === 'Escape' && onClose()}>
            <span className="rewriteLines">{lines[0] === lines[1] ? `Line ${lines[0]}` : `Lines ${lines[0]} to ${lines[1]}`}</span>
            <input ref={box} value={instruction} placeholder="What should change? For example: add type hints" aria-label="What should change" disabled={busy} onChange={e => setInstruction(e.target.value)} />
            <button type="submit" className="secondaryButton" disabled={busy || !instruction.trim()}>{busy ? 'Rewriting…' : 'Rewrite'}</button>
            <button type="button" className="linkButton" onClick={onClose}>Cancel</button>
            {error && <div className="agentError rewriteError" role="alert">{error}</div>}
        </form>
    );
}
