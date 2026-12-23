import { lazy, Suspense, useEffect, useRef, useState } from 'react';
import { Plus, X } from 'lucide-react';
import { closeTerminal, getTerminals, startTerminal, type TerminalInfo } from '../api';
import LoadGuard from './LoadGuard';

// What draws a terminal is heavy, so it is fetched when the first one is shown and not before
const TerminalView = lazy(() => import('./TerminalView'));

const SHELL_KEPT = 'code-terminal-shell';  // the shell new terminals start with, kept in this browser

function reason(problem: unknown, fallback: string) {
    return problem instanceof Error ? problem.message : fallback;
}

function label(terminal: TerminalInfo) {
    return terminal.number === 1 ? terminal.name : `${terminal.name} ${terminal.number}`;
}

function keptShell() {
    try {
        return window.localStorage.getItem(SHELL_KEPT);
    } catch {
        return null;
    }
}

type TerminalPanelProps = {
    projectId: string;
    dark: boolean;
    fontSize: number;
};

// The owner's terminals in a project: one tab each, and the one that is chosen shown under them. They run on the
// server, so the ones that were open are here again when the panel or the page is opened again. Opening the panel with
// none running starts one
export default function TerminalPanel({ projectId, dark, fontSize }: TerminalPanelProps) {
    const [terminals, setTerminals] = useState<TerminalInfo[] | null>(null);
    const [shells, setShells] = useState<string[]>([]);
    const [shell, setShell] = useState<string | null>(keptShell);
    const [active, setActive] = useState<string | null>(null);
    const [error, setError] = useState('');
    const [busy, setBusy] = useState(false);
    const chosen = useRef(shell);

    chosen.current = shell;

    async function start(wanted = chosen.current, offered = shells) {
        setBusy(true);
        setError('');

        try {
            const made = await startTerminal(projectId, wanted && offered.includes(wanted) ? wanted : null);

            setTerminals(prev => [...(prev ?? []), made]);
            setActive(made.id);
        } catch (problem) {
            setError(reason(problem, 'Could not start a terminal'));
        } finally {
            setBusy(false);
        }
    }

    useEffect(() => {
        let current = true;

        getTerminals(projectId)
            .then(found => {
                if (!current) return;

                setShells(found.shells);
                setTerminals(found.terminals);
                setActive(found.terminals[found.terminals.length - 1]?.id ?? null);
                if (found.terminals.length === 0) start(chosen.current, found.shells);
            })
            .catch(problem => { if (current) { setTerminals([]); setError(reason(problem, 'Could not load the terminals')); } });

        return () => { current = false; };
    }, [projectId]);

    // Takes a terminal off the page, and shows the one that was beside it
    function forget(id: string) {
        setTerminals(prev => {
            const left = (prev ?? []).filter(terminal => terminal.id !== id);
            const at = (prev ?? []).findIndex(terminal => terminal.id === id);

            setActive(now => (now === id ? left[Math.min(at, left.length - 1)]?.id ?? null : now));

            return left;
        });
    }

    function close(id: string) {
        forget(id);
        closeTerminal(projectId, id).catch(problem => setError(reason(problem, 'Could not close the terminal')));
    }

    function prefer(name: string) {
        setShell(name);

        try {
            window.localStorage.setItem(SHELL_KEPT, name);
        } catch {
            // It is still used for as long as this page is open
        }
    }

    const shown = terminals?.find(terminal => terminal.id === active) ?? null;

    return (
        <>
            <div className="ideHead terminalHead">
                <div className="terminalTabs" role="tablist" aria-label="Terminals">
                    {terminals?.map(terminal => (
                        <div key={terminal.id} className={`editTab ${terminal.id === active ? 'active' : ''}`}>
                            <button type="button" role="tab" aria-selected={terminal.id === active} className="editTabName" onClick={() => setActive(terminal.id)}>{label(terminal)}</button>
                            <button type="button" className="editTabClose" aria-label={`Close ${label(terminal)}`} title="Ends this terminal and whatever is running in it" onClick={() => close(terminal.id)}><X size={13} /></button>
                        </div>
                    ))}
                </div>
                <button type="button" className="treeButton" aria-label="New terminal" title="New terminal" disabled={busy || terminals === null} onClick={() => start()}><Plus size={15} /></button>
                {shells.length > 1 && (
                    <select className="terminalShell" aria-label="Shell for new terminals" title="The shell new terminals start with" value={shell && shells.includes(shell) ? shell : shells[0]} onChange={e => prefer(e.target.value)}>
                        {shells.map(name => <option key={name} value={name}>{name}</option>)}
                    </select>
                )}
            </div>

            {error && <div className="agentError editNote" role="alert">{error}</div>}

            {shown ? (
                <LoadGuard message="The terminal could not be loaded. Its package may not be installed yet: run start.bat restart, then open this page again.">
                    <Suspense fallback={<div className="ideSoon">Loading the terminal…</div>}>
                        <TerminalView key={shown.id} projectId={projectId} id={shown.id} dark={dark} fontSize={fontSize} onEnded={() => forget(shown.id)} />
                    </Suspense>
                </LoadGuard>
            ) : (
                terminals !== null && !busy && !error && <div className="ideSoon">No terminal is open. Press + to start one.</div>
            )}
        </>
    );
}
