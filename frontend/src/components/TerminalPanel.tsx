import { lazy, Suspense, useEffect, useRef, useState , type ReactNode } from 'react';
import { Columns2, History, Plus, X } from 'lucide-react';
import { closeTerminal, decideApproval, installOutside, signInOutside, getOutside, getTerminals, startOutside, startTerminal, type Approval, type OutsideTool, type PhaseEdit, type Sitting, type TerminalInfo } from '../api';
import ApprovalCard from './ApprovalCard';
import ToolSetup from './ToolSetup';
import LoadGuard from './LoadGuard';
import TerminalHistory from './TerminalHistory';

// What draws a terminal is heavy, so it is fetched when the first one is shown and not before
const TerminalView = lazy(() => import('./TerminalView'));

const SHELL_KEPT = 'code-terminal-shell';  // the shell new terminals start with, kept in this browser
const BESIDE_KEPT = 'code-terminal-beside';  // whether the terminals are shown side by side, kept in this browser

function reason(problem: unknown, fallback: string) {
    return problem instanceof Error ? problem.message : fallback;
}

function label(terminal: TerminalInfo) {
    return terminal.kept || terminal.number === 1 ? terminal.name : `${terminal.name} ${terminal.number}`;  // one that runs a server is known by the server's name
}

function kept(name: string) {
    try {
        return window.localStorage.getItem(name);
    } catch {
        return null;
    }
}

function keep(name: string, value: string) {
    try {
        window.localStorage.setItem(name, value);
    } catch {
        // It is still used for as long as this page is open
    }
}

type TerminalPanelProps = {
    projectId: string;
    dark: boolean;
    fontSize: number;
    show?: { id: string } | null;  // a terminal started somewhere else on the page, such as a server's, to be shown now
    more?: { id: string; name: string; body: ReactNode }[];  // other tabs that are not terminals, such as the list of problems
    showMore?: { id: string; turn: number } | null;  // one of those to bring to the front. A new turn brings it again
    extra?: { name: string; body: ReactNode } | null;  // one more tab that is not a terminal, such as the commands an agent runs. It is read only and cannot be closed
};

const OUTSIDE_MS = 2000;
const SETUP = ' setup';  // the choice that opens the window for setting tools up. No tool can have this id
const EXTRA = 'extra';  // the id the extra tab goes by

// The owner's terminals in a project: one tab each, and the one that is chosen shown under them. They run on the
// server, so the ones that were open are here again when the panel or the page is opened again. Opening the panel with
// none running starts one
export default function TerminalPanel({ projectId, dark, fontSize, show, extra = null, more = [], showMore = null }: TerminalPanelProps) {
    const [terminals, setTerminals] = useState<TerminalInfo[] | null>(null);
    const [shells, setShells] = useState<string[]>([]);
    const [shell, setShell] = useState<string | null>(() => kept(SHELL_KEPT));
    const [beside, setBeside] = useState(() => kept(BESIDE_KEPT) === 'yes');  // every terminal at once, side by side, in place of one at a time
    const [active, setActive] = useState<string | null>(null);
    const [error, setError] = useState('');
    const [busy, setBusy] = useState(false);
    const [recalling, setRecalling] = useState(false);  // looking through the commands run before
    const [put, setPut] = useState<{ id: string; text: string } | null>(null);  // a command to put at one terminal's prompt
    const [tools, setTools] = useState<OutsideTool[]>([]);  // the outside coding tools that can be run here
    const [sittings, setSittings] = useState<Sitting[]>([]);  // the ones running now
    const [settingUp, setSettingUp] = useState(false);  // the window for installing and finding the coding tools is open
    const [seenFlags, setSeenFlags] = useState<string[]>([]);  // the notes about locks the owner has read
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

    // The outside tools running here are looked at every couple of seconds, so a question one asks shows up by itself
    useEffect(() => {
        let current = true;
        const look = () => getOutside(projectId).then(found => { if (current) { setTools(found.tools); setSittings(found.sittings); } }).catch(() => {});
        const timer = setInterval(look, OUTSIDE_MS);

        look();

        return () => { current = false; clearInterval(timer); };
    }, [projectId]);

    // Starts an outside tool, such as Claude Code, in a terminal of its own
    async function run(tool: string) {
        setBusy(true);
        setError('');

        try {
            const made = await startOutside(projectId, tool);

            setTerminals(prev => [...(prev ?? []), made.terminal]);
            setActive(made.terminal.id);
            getOutside(projectId).then(found => setSittings(found.sittings)).catch(() => {});
        } catch (problem) {
            setError(reason(problem, 'Could not start that tool'));
        } finally {
            setBusy(false);
        }
    }

    useEffect(() => { if (showMore) setActive(showMore.id); }, [showMore?.turn]);

    // Runs a tool's install command in a terminal, where it can be watched
    async function install(tool: string) {
        setError('');

        try {
            const made = await installOutside(projectId, tool);

            setTerminals(prev => [...(prev ?? []), made.terminal]);
            setActive(made.terminal.id);
        } catch (problem) {
            setError(reason(problem, 'Could not start the install'));
        }
    }

    async function signIn(tool: string) {
        setError('');

        try {
            const made = await signInOutside(projectId, tool);

            setTerminals(prev => [...(prev ?? []), made.terminal]);
            setActive(made.terminal.id);
        } catch (problem) {
            setError(reason(problem, 'Could not start the sign-in'));
        }
    }

    // A tool that is on this computer is run. One that is not opens the window that installs it or says where it is
    function pick(tool: string) {
        if (tools.find(item => item.id === tool)?.installed) run(tool);
        else setSettingUp(true);
    }

    async function answer(approval: Approval, approved: boolean, remember?: boolean, more?: { reason?: string; edits?: PhaseEdit[] }) {
        setSittings(prev => prev.map(sitting => ({ ...sitting, approvals: sitting.approvals.filter(item => item.id !== approval.id) })));

        try {
            await decideApproval(approval.id, approved, remember, more);
        } catch (problem) {
            setError(reason(problem, 'Could not send your answer'));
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

    // A terminal started somewhere else is read in with whatever else has changed, and shown
    useEffect(() => {
        if (!show) return;

        let current = true;

        getTerminals(projectId)
            .then(found => { if (current) { setTerminals(found.terminals); setActive(found.terminals.some(terminal => terminal.id === show.id) ? show.id : found.terminals[found.terminals.length - 1]?.id ?? null); } })
            .catch(() => {});

        return () => { current = false; };
    }, [show]);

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
        keep(SHELL_KEPT, name);
    }

    function view(terminal: TerminalInfo) {
        return (
            <TerminalView
                key={terminal.id} projectId={projectId} id={terminal.id} name={label(terminal)} dark={dark} fontSize={fontSize} kept={terminal.kept} put={put?.id === terminal.id ? put : null}
                onEnded={gone => (terminal.kept && !gone ? setTerminals(prev => (prev ?? []).map(other => (other.id === terminal.id ? { ...other, ended: true } : other))) : forget(terminal.id))}
            />
        );
    }

    const shown = terminals?.find(terminal => terminal.id === active) ?? null;
    const cards = sittings.flatMap(sitting => sitting.approvals.map(approval => ({ sitting, approval })));
    const asking = cards[0] ?? null;  // one at a time, oldest first
    const waitingCards = cards.length;
    const flagged = sittings.flatMap(sitting => sitting.flags.map(flag => ({ sitting, flag }))).filter(({ sitting, flag }) => !seenFlags.includes(`${sitting.id}-${flag.path}-${flag.at}`)).slice(-3);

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
                    {more.map(tab => (
                        <div key={tab.id} className={`editTab ${active === tab.id ? 'active' : ''}`}>
                            <button type="button" role="tab" aria-selected={active === tab.id} className="editTabName" onClick={() => setActive(tab.id)}>{tab.name}</button>
                        </div>
                    ))}
                    {extra && (
                        <div className={`editTab ${active === EXTRA ? 'active' : ''}`}>
                            <button type="button" role="tab" aria-selected={active === EXTRA} className="editTabName readOnly" title="Read only: what the agent runs, as it runs it" onClick={() => setActive(EXTRA)}>{extra.name}</button>
                        </div>
                    )}
                </div>
                <button type="button" className="treeButton" aria-label="Commands run before" title="Commands run before in this project" disabled={!shown || shown.kept} onClick={() => setRecalling(true)}><History size={15} /></button>
                {(terminals?.length ?? 0) > 1 && (
                    <button type="button" className="treeButton" aria-label="Side by side" aria-pressed={beside} title="Show every terminal at once, side by side" onClick={() => { keep(BESIDE_KEPT, beside ? 'no' : 'yes'); setBeside(!beside); }}><Columns2 size={15} /></button>
                )}
                <button type="button" className="treeButton" aria-label="New terminal" title="New terminal" disabled={busy || terminals === null} onClick={() => start()}><Plus size={15} /></button>
                {tools.length > 0 && (
                    <select className="terminalShell" aria-label="Run a coding tool" title="Run a coding tool you already have, such as Claude Code or Codex, in this project. What it changes waits in Changes for you to review, and your locks hold" value="" disabled={busy || terminals === null} onChange={e => e.target.value && pick(e.target.value)}>
                        <option value="">Run a tool…</option>
                        {tools.map(tool => <option key={tool.id} value={tool.id}>{tool.installed ? tool.title : `${tool.title} (set up…)`}</option>)}
                        <option value={SETUP}>Set up tools…</option>
                    </select>
                )}
                {shells.length > 1 && (
                    <select className="terminalShell" aria-label="Shell for new terminals" title="The shell new terminals start with" value={shell && shells.includes(shell) ? shell : shells[0]} onChange={e => prefer(e.target.value)}>
                        {shells.map(name => <option key={name} value={name}>{name}</option>)}
                    </select>
                )}
            </div>

            {error && <div className="agentError editNote" role="alert">{error}</div>}
            {settingUp && <ToolSetup onInstall={install} onSignIn={signIn} onRun={run} onClose={() => { setSettingUp(false); getOutside(projectId).then(found => setTools(found.tools)).catch(() => {}); }} />}
            {asking && (
                <div className="outsideAsk">
                    <ApprovalCard agentName={asking.sitting.title} approval={asking.approval} waiting={waitingCards} onAnswer={answer} />
                </div>
            )}
            {flagged.map(({ sitting, flag }) => (
                <div key={`${sitting.id}-${flag.path}-${flag.at}`} className="outsideFlag" role="status">
                    {flag.what === 'refused' ? `${sitting.title} was refused a change to ${flag.path}, which you have locked.` : `${sitting.title} changed ${flag.path}, which you have locked. It was put back.`}
                    <button type="button" className="linkButton" onClick={() => setSeenFlags(prev => [...prev, `${sitting.id}-${flag.path}-${flag.at}`])}>OK</button>
                </div>
            ))}
            {recalling && shown && <TerminalHistory projectId={projectId} onClose={() => setRecalling(false)} onPick={text => { setPut({ id: shown.id, text }); setRecalling(false); }} />}

            {more.some(tab => tab.id === active) ? more.find(tab => tab.id === active)!.body : extra && active === EXTRA ? extra.body : shown ? (
                <LoadGuard message="The terminal could not be loaded. Its package may not be installed yet: run start.bat restart, then open this page again.">
                    <Suspense fallback={<div className="ideSoon">Loading the terminal…</div>}>
                        {beside && terminals && terminals.length > 1 ? (
                            <div className="terminalsBeside">
                                {terminals.map(terminal => (
                                    <div key={terminal.id} className={`terminalColumn ${terminal.id === active ? 'active' : ''}`} role="group" aria-label={label(terminal)} onFocusCapture={() => setActive(terminal.id)}>{view(terminal)}</div>
                                ))}
                            </div>
                        ) : view(shown)}
                    </Suspense>
                </LoadGuard>
            ) : (
                terminals !== null && !busy && !error && <div className="ideSoon">No terminal is open. Press + to start one.</div>
            )}
        </>
    );
}
