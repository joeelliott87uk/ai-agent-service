import { lazy, Suspense, useEffect, useRef, useState } from 'react';
import { useServers, serverLabel } from '../servers';
import { NavLink, useNavigate } from 'react-router-dom';
import { Bot, Bug, Database, Files, FlaskConical, Send, GitBranch, GitCompare, Home as HomeIcon, Lock, Plug, PanelBottom, PanelLeft, PanelRight, Search, Server, Settings, SquareTerminal, Users, type LucideIcon } from 'lucide-react';
import logo from '../assets/logo.svg';
import { askAddress, installLanguage, setProjectAgent, type Agent, type Pointed, type Problem, type Project } from '../api';
import { SEND_TO_CHAT } from '../sendToChat';
import { summary, useIntel } from '../intel';
import ProblemsView from './ProblemsView';
import GitView from './GitView';
import SearchView from './SearchView';
import TestsView from './TestsView';
import DebugView from './DebugView';
import ApiView from './ApiView';
import { useDebug } from '../debug';
import { MY_CHANGES, REVIEW_MINE, useCodeNotes, usePointing, useProjectTests } from '../review';
import Home from '../pages/Home';
import { following, nameOf, queue, signatureOf, touchedBy, useChanges } from '../changes';
import AgentCommands from './AgentCommands';
import ChangesView from './ChangesView';
import type { Command } from './CommandPalette';
import LoadGuard from './LoadGuard';
import LiveView from './LiveView';
import { ProjectAgents, ProjectLocks } from './ProjectAccess';
import ServerControl from './ServerControl';
import RunControl, { type RunHandle } from './RunControl';
import ServersView from './ServersView';
import { useProjectFiles } from './ProjectFiles';
import StepsView from './StepsView';
import TerminalPanel from './TerminalPanel';
import ToolLibrary from './ToolLibrary';

// The side-by-side view carries the editor's weight, so it is fetched when a change is first opened
const DiffView = lazy(() => import('./DiffView'));
const GitDiff = lazy(() => import('./GitDiff'));
const DatabaseView = lazy(() => import('./DatabaseView'));

// What the panel down the left can show. A new view is one more line here and one more case where the panel is drawn
const SIDES: { id: string; name: string; icon: LucideIcon }[] = [
    { id: 'files', name: 'Files', icon: Files },
    { id: 'changes', name: 'Changes', icon: GitCompare },
    { id: 'search', name: 'Search', icon: Search },
    { id: 'git', name: 'Git', icon: GitBranch },
    { id: 'tests', name: 'Tests', icon: FlaskConical },
    { id: 'debug', name: 'Debug', icon: Bug },
    { id: 'database', name: 'Databases', icon: Database },
    { id: 'api', name: 'API requests', icon: Send },
    { id: 'servers', name: 'Servers', icon: Server },
    { id: 'locks', name: 'Locked files', icon: Lock },
    { id: 'agents', name: 'Agents in this project', icon: Users },
];

// The pages of the app, across the top of the window the same as they are down the side of every other page
const PAGES: { to: string; name: string; icon: LucideIcon }[] = [
    { to: '/', name: 'Home', icon: HomeIcon },
    { to: '/agents', name: 'Agents', icon: Bot },
    { to: '/code', name: 'Code', icon: SquareTerminal },
];

// How the window is laid out: which panels are open and how big each is, in pixels. It is kept in this browser, so the
// window opens the way it was left
type Shape = { side: string | null; lastSide: string; bottom: boolean; right: boolean; sideWidth: number; rightWidth: number; bottomHeight: number };
type Size = 'sideWidth' | 'rightWidth' | 'bottomHeight';

const START: Shape = { side: 'files', lastSide: 'files', bottom: true, right: true, sideWidth: 256, rightWidth: 400, bottomHeight: 192 };
const LIMITS: Record<Size, [number, number]> = { sideWidth: [176, 560], rightWidth: [320, 760], bottomHeight: [96, 560] };
const KEPT = 'code-window';
const STEP = 16;  // how far an arrow key moves the edge of a panel

function within(size: Size, wanted: unknown) {
    const [least, most] = LIMITS[size];

    return typeof wanted === 'number' && Number.isFinite(wanted) ? Math.min(Math.max(wanted, least), most) : START[size];
}

function remembered(): Shape {
    try {
        const kept = JSON.parse(window.localStorage.getItem(KEPT) ?? '{}');
        const known = (id: unknown) => SIDES.some(side => side.id === id);

        return {
            side: kept.side === null ? null : known(kept.side) ? kept.side : START.side,
            lastSide: known(kept.lastSide) ? kept.lastSide : START.lastSide,
            bottom: typeof kept.bottom === 'boolean' ? kept.bottom : START.bottom,
            right: typeof kept.right === 'boolean' ? kept.right : START.right,
            sideWidth: within('sideWidth', kept.sideWidth),
            rightWidth: within('rightWidth', kept.rightWidth),
            bottomHeight: within('bottomHeight', kept.bottomHeight),
        };
    } catch {
        return START;
    }
}

type EdgeProps = {
    name: string;
    across: boolean;  // true for an edge between two panels side by side, false for one between a panel and the one under it
    grows: 1 | -1;  // whether dragging right or down makes the panel bigger, or smaller
    size: number;
    onSize: (size: number) => void;
};

// The edge of a panel, dragged to resize it. The arrow keys move it too
function Edge({ name, across, grows, size, onSize }: EdgeProps) {
    function drag(e: React.PointerEvent) {
        e.preventDefault();

        const from = across ? e.clientX : e.clientY;
        const move = (now: PointerEvent) => onSize(size + grows * ((across ? now.clientX : now.clientY) - from));
        const stop = () => {
            window.removeEventListener('pointermove', move);
            window.removeEventListener('pointerup', stop);
            document.body.classList.remove('resizing');
        };

        window.addEventListener('pointermove', move);
        window.addEventListener('pointerup', stop);
        document.body.classList.add('resizing');
    }

    function nudge(e: React.KeyboardEvent) {
        const by = { ArrowRight: across ? 1 : 0, ArrowLeft: across ? -1 : 0, ArrowDown: across ? 0 : 1, ArrowUp: across ? 0 : -1 }[e.key];

        if (!by) return;

        e.preventDefault();
        onSize(size + grows * by * STEP);
    }

    return <div role="separator" tabIndex={0} aria-label={name} aria-orientation={across ? 'vertical' : 'horizontal'} className={`ideEdge ${across ? 'across' : 'down'}`} onPointerDown={drag} onKeyDown={nudge} />;
}

type CodeWindowProps = {
    project: Project;
    agents: Agent[];
    error: string;
    onChange: (project: Project) => void;
    onClose: () => void;
};

// A project, as one window: its files down the left, the code in the middle with the terminal under it, and the agents
// working in it down the right. Each of the three panels around the code opens and closes, and is as big as it was left
export default function CodeWindow({ project, agents, error, onChange, onClose }: CodeWindowProps) {
    const navigate = useNavigate();
    const [shape, setShape] = useState(remembered);
    const now = useRef(shape);

    now.current = shape;

    function reshape(change: Partial<Shape>) {
        const next = { ...now.current, ...change };

        now.current = next;
        setShape(next);

        try {
            window.localStorage.setItem(KEPT, JSON.stringify(next));
        } catch {
            // The window still works. It just opens the standard way next time
        }
    }

    // Opens a view down the left, or closes the panel when that view is the one already showing
    function show(id: string) {
        if (id === 'database') return showDatabase();  // it needs the room: it opens where files do, not down the left
        if (id === 'api') { setApi(true); return files.view('api'); }

        reshape(now.current.side === id ? { side: null } : { side: id, lastSide: id });
    }

    const toggles = {
        side: () => reshape({ side: now.current.side ? null : now.current.lastSide }),
        bottom: () => reshape({ bottom: !now.current.bottom }),
        right: () => reshape({ right: !now.current.right }),
    };

    const runner = useRef<RunHandle>(null);
    const [runError, setRunError] = useState('');

    const more: Command[] = [
        { name: shape.side ? 'Hide the left panel' : 'Show the left panel', keys: 'Ctrl+B', run: toggles.side },
        { name: shape.bottom ? 'Hide the terminal panel' : 'Show the terminal panel', keys: 'Ctrl+J', run: toggles.bottom },
        { name: shape.right ? 'Hide the agents panel' : 'Show the agents panel', keys: 'Ctrl+Alt+B', run: toggles.right },
        ...SIDES.filter(side => side.id !== shape.side).map(side => ({ name: `Show: ${side.name}`, run: () => show(side.id) })),
        { name: 'Start the servers, or start them again', run: () => { run.startAll(); } },
        { name: 'Stop the servers', run: () => { run.stopAll(); } },
        { name: 'Show the live view', run: () => showLive() },
        { name: 'Open the MCP library', run: () => setLibrary(true) },
        { name: 'Review what agents changed', run: () => reshape({ side: 'changes', lastSide: 'changes' }) },
        { name: 'Ask an agent to review my changes', run: () => reviewMine() },
        { name: 'Run the file that is open', keys: 'Ctrl+F5', run: () => runner.current?.runFile() },
        { name: 'Debug the file that is open', keys: 'F5', run: () => { const file = looking.current; if (file && debugging.current.debugs(file)) { reshape({ side: 'debug', lastSide: 'debug' }); debugging.current.start(file); } } },
        { name: 'Stop debugging', keys: 'Shift+F5', run: () => { if (debugging.current.live) debugging.current.go('stop'); } },
        { name: 'Run the tests', run: () => tests.run() },
        { name: 'All projects', run: () => leave('/code') },
        { name: 'Close this project', run: onClose },
        ...PAGES.filter(page => page.to !== '/code').map(page => ({ name: `Go to ${page.name}`, run: () => leave(page.to) })),
    ];

    const [terminal, setTerminal] = useState<{ id: string } | null>(null);  // the terminal the panel is asked to show
    const [live, setLive] = useState(false);  // whether the live view has a tab
    const [database, setDatabase] = useState(false);  // whether the database workbench has a tab
    const [api, setApi] = useState(false);  // whether trying the API has a tab
    const run = useServers(project.id, started => (started ? showTerminal(started.id) : setTerminal({ id: '' })));
    const addresses = run.going.filter(server => server.address).map(server => ({ name: serverLabel(server), address: server.address! }));
    const [diff, setDiff] = useState<{ jobId: string; path: string } | null>(null);  // the change that has a tab
    const changes = useChanges(project.id, shape.side === 'changes' || diff !== null);
    const pointing = usePointing(project.id);
    const intel = useIntel(project.id);  // what the language servers know about the project
    const [uses, setUses] = useState<{ path: string; line: number; column: number }[]>([]);  // every use of a name the owner asked about
    const [moreTab, setMoreTab] = useState('problems');
    const [problemsTurn, setProblemsTurn] = useState(0);  // goes up each time the list of problems is asked for
    const notes = useCodeNotes(project.id, signatureOf(changes.jobs));
    const tests = useProjectTests(project.id, shape.side === 'changes', started => started && showTerminal(started.id));
    // A block sent to the chat, from the editor or a terminal: it goes with the next message, the agents panel is
    // shown, and the cursor is put in the message box ready to say what to do with it
    const toChat = (item: Pointed) => {
        pointing.add(item);
        reshape({ right: true });
        window.setTimeout(() => document.querySelector<HTMLTextAreaElement>('.ideRight textarea')?.focus(), 50);
    };
    const sending = useRef(toChat);

    sending.current = toChat;

    useEffect(() => {
        const heard = (event: Event) => sending.current((event as CustomEvent<Pointed>).detail);

        window.addEventListener(SEND_TO_CHAT, heard);

        return () => window.removeEventListener(SEND_TO_CHAT, heard);
    }, []);

    const [ask, setAsk] = useState<{ id: number; text: string; context?: typeof pointing.items } | null>(null);  // a message for the agents panel to send
    const [library, setLibrary] = useState(false);  // the MCP library is open
    const [stepsOf, setStepsOf] = useState<string | null>(null);  // the job whose steps have a tab
    const [gitDiff, setGitDiff] = useState<{ path: string; staged: boolean } | null>(null);  // the changed file from the Git panel that has a tab
    const [gitTick, setGitTick] = useState(0);  // goes up when git or a replace may have changed files, so what is shown is read again
    const stepsJob = changes.jobs.find(job => job.id === stepsOf) ?? null;
    const watched = changes.jobs.find(job => job.working) ?? changes.jobs[0] ?? null;  // the job whose commands show in the terminal panel: the one at work, or else the last
    const diffFile = diff && (changes.jobs.find(job => job.id === diff.jobId)?.files.find(file => file.path === diff.path) ?? null);
    const opens = useRef<(path: string, line?: number) => void>(() => {});
    const shows = useRef<(id: string) => void>(() => {});
    const debug = useDebug(project.id, (path, line) => { opens.current(path, line); reshape({ side: 'debug', lastSide: 'debug' }); }, id => shows.current(id));  // where it stops is shown, with the debugger beside it, and its terminal when it starts
    const stoppedAt = debug.state.status === 'stopped' ? debug.state.frames?.find(frame => frame.mine) ?? null : null;
    const look = useRef({ theme: 'vs', fontSize: 14 });  // how the editor is set, for the side-by-side view to match
    const files = useProjectFiles(project, onChange, more, [
        ...(live ? [{ id: 'live', name: 'Live view', body: <LiveView addresses={addresses} ask={address => askAddress(project.id, address)} />, close: () => setLive(false) }] : []),
        ...(diff ? [{
            id: 'diff', name: `${nameOf(diff.path)} (changes)`, close: () => setDiff(null),
            body: (
                <LoadGuard message="The editor could not be loaded. Its package may not be installed yet: run start.bat restart, then open this page again.">
                    <Suspense fallback={<div className="editEmpty">Loading the change…</div>}>
                        <DiffView
                            key={`${diff.jobId} ${diff.path}`} projectId={project.id} jobId={diff.jobId} path={diff.path} file={diffFile} theme={look.current.theme} fontSize={look.current.fontSize}
                            moved={changes.moved} busy={changes.busy} left={changes.waiting} onAccept={() => settle('accept')} onReject={() => settle('reject')}
                            onSkip={following(changes.jobs, diff) ? () => setDiff(following(changes.jobs, diff)) : null}
                            onRejectBlock={(seen, block) => rejectBlock(seen, block)}
                        />
                    </Suspense>
                </LoadGuard>
            ),
        }] : []),
        ...(api ? [{ id: 'api', name: 'API requests', close: () => setApi(false), body: <ApiView projectId={project.id} /> }] : []),
        ...(database ? [{ id: 'database', name: 'Databases', close: () => setDatabase(false), body: <Suspense fallback={<div className="editEmpty">Loading…</div>}><DatabaseView projectId={project.id} theme={look.current.theme} fontSize={look.current.fontSize} /></Suspense> }] : []),
        ...(gitDiff ? [{
            id: 'git-diff', name: `${nameOf(gitDiff.path)} (${gitDiff.staged ? 'ready' : 'changed'})`, close: () => setGitDiff(null),
            body: (
                <LoadGuard message="The editor could not be loaded. Its package may not be installed yet: run start.bat restart, then open this page again.">
                    <Suspense fallback={<div className="editEmpty">Loading the change…</div>}>
                        <GitDiff key={`${gitDiff.path} ${gitDiff.staged}`} projectId={project.id} path={gitDiff.path} staged={gitDiff.staged} theme={look.current.theme} fontSize={look.current.fontSize} tick={gitTick} />
                    </Suspense>
                </LoadGuard>
            ),
        }] : []),
        ...(stepsJob ? [{ id: 'steps', name: `Steps: ${stepsJob.agent}`, close: () => setStepsOf(null), body: <StepsView key={stepsJob.id} projectId={project.id} job={stepsJob} /> }] : []),
    ], {
        touched: touchedBy(changes.jobs), tick: `${changes.moved} ${gitTick} ${signatureOf(changes.jobs)}`, notes: notes.notes, onResolveNote: notes.resolve,
        problems: intel.problems, onText: intel.tell,
        breaks: { points: debug.points, stopped: stoppedAt ? { path: stoppedAt.path, line: stoppedAt.line } : null, onToggle: debug.toggle },
        onUses: places => { setUses(places); setMoreTab('uses'); reshape({ bottom: true }); setProblemsTurn(Date.now()); },
        onSelection: chosen => toChat({ kind: 'selection', label: `${nameOf(chosen.path)}:${chosen.first}${chosen.last > chosen.first ? `-${chosen.last}` : ''}`, ...chosen }),
    });

    look.current = { theme: files.theme, fontSize: files.fontSize };

    function showTerminal(id: string) {
        setTerminal({ id });
        reshape({ bottom: true });
    }

    function showDatabase() {
        setDatabase(true);
        files.view('database');
    }

    function showLive() {
        setLive(true);
        files.view('live');
    }

    function showDiff(jobId: string, path: string) {
        setDiff({ jobId, path });
        files.view('diff');
    }

    // Asks the agent in the panel to review what the owner changed and has not committed. Its comments land on the lines
    function reviewMine() {
        reshape({ right: true });
        setAsk({ id: Date.now(), text: REVIEW_MINE, context: [MY_CHANGES] });
    }

    // Hands problems to the agent in the chat: what each one is and where, with the files they are in pointed at
    function fixWithAgent(wanted: Problem[]) {
        const listed = wanted.slice(0, 30).map(problem => `- ${problem.path}, line ${problem.line}: ${problem.message}${problem.code ? ` (${[problem.source, problem.code].filter(Boolean).join(' ')})` : ''}`).join('\n');
        const paths = [...new Set(wanted.map(problem => problem.path))].slice(0, 8);

        reshape({ right: true });
        setAsk({ id: Date.now(), text: `Fix ${wanted.length === 1 ? 'this problem' : 'these problems'} the editor reports, changing as little as you can and nothing else:\n${listed}`, context: paths.map(path => ({ kind: 'file' as const, label: path, path })) });
    }

    function showSteps(jobId: string) {
        setStepsOf(jobId);
        files.view('steps');
    }

    // Puts one block back. A file with nothing of the job left in it no longer waits, so the next one is shown
    async function rejectBlock(seen: string, block: Parameters<typeof changes.rejectBlock>[3]) {
        if (!diff) return;

        const after = await changes.rejectBlock(diff.jobId, diff.path, seen, block);
        const still = after?.find(job => job.id === diff.jobId)?.files.find(file => file.path === diff.path);

        if (after && still?.state === 'put back') setDiff(queue(after)[0] ?? null);
    }

    // Accepts the change that is shown or puts it back, then moves on to the next one that waits, so a job is worked
    // through without going back to the list. With nothing left, the tab closes
    async function settle(how: 'accept' | 'reject') {
        if (!diff) return;

        const after = await changes[how](diff.jobId, [diff.path]);

        if (after) setDiff(queue(after)[0] ?? null);
    }

    // The page of a server that has just come up is shown without being asked for
    const seen = useRef(new Set<string>());

    useEffect(() => {
        const fresh = run.going.filter(server => server.address && !seen.current.has(`${server.terminal} ${server.address}`));

        fresh.forEach(server => seen.current.add(`${server.terminal} ${server.address}`));
        if (fresh.length > 0) showLive();
    }, [addresses.map(found => found.address).join(' ')]);
    const unsaved = useRef(files.unsaved);

    unsaved.current = files.unsaved;

    // Goes to another page. Work that is not saved would be lost by that, so it asks first
    function leave(to: string) {
        const lost = unsaved.current;

        if (lost.length > 0 && !window.confirm(`Leave ${project.name}? What you changed in ${lost.join(', ')} and have not saved will be lost.`)) return;

        navigate(to);
    }

    useEffect(() => {
        function handleKey(e: KeyboardEvent) {
            if (!(e.ctrlKey || e.metaKey) || e.shiftKey) return;

            const key = e.key.toLowerCase();

            if (key === 'b') {
                e.preventDefault();
                (e.altKey ? toggles.right : toggles.side)();
            } else if (key === 'j' && !e.altKey) {
                e.preventDefault();
                toggles.bottom();
            }

            if (e.key === 'F5') {
                e.preventDefault();  // not the browser's reload
                runner.current?.runFile();
            }
        }

        // The debugger's keys, which are the ones every editor gives it
        function debugKey(e: KeyboardEvent) {
            const now = debugging.current;
            const stopped = now.state.status === 'stopped';
            const does = e.key === 'F5' && e.shiftKey ? (now.live ? () => now.go('stop') : null)
                : e.key === 'F5' && !e.ctrlKey && !e.metaKey ? (stopped ? () => now.go('continue') : !now.live && now.debugs(looking.current) ? () => { reshape({ side: 'debug', lastSide: 'debug' }); now.start(looking.current!); } : null)
                : e.key === 'F10' && stopped ? () => now.go('over')
                : e.key === 'F11' && stopped ? () => now.go(e.shiftKey ? 'out' : 'into')
                : null;

            if (e.key === 'F5' && !e.ctrlKey && !e.metaKey) e.preventDefault();  // never the browser's reload, which would lose what is open

            if (does) {
                e.preventDefault();
                does();
            }
        }

        window.addEventListener('keydown', handleKey);
        window.addEventListener('keydown', debugKey);
        return () => { window.removeEventListener('keydown', handleKey); window.removeEventListener('keydown', debugKey); };
    }, []);

    const debugging = useRef(debug);
    const looking = useRef<string | null>(null);

    debugging.current = debug;
    looking.current = files.looking?.path ?? null;
    opens.current = (path, line) => { files.open(path, line); };
    shows.current = showTerminal;

    const side = SIDES.find(found => found.id === shape.side);
    const size = (which: Size) => (wanted: number) => reshape({ [which]: within(which, wanted) });

    return (
        <div className={`ide ${files.dark ? 'dark' : ''}`}>
            <header className="ideTop">
                <div className="ideLeft">
                    <a href="/" className="ideLogo" onClick={e => { e.preventDefault(); leave('/'); }}><img src={logo} alt="AI Agent Service" /></a>
                    <nav className="ideNav" aria-label="Pages">
                        {PAGES.map(page => (
                            <NavLink key={page.to} to={page.to} end={page.to === '/'} title={page.to === '/code' ? 'All projects' : undefined} onClick={e => { e.preventDefault(); leave(page.to); }}>
                                <page.icon size={15} />
                                <span>{page.name}</span>
                            </NavLink>
                        ))}
                    </nav>
                </div>
                <button type="button" className="ideSearch" title="Find a file by name (Ctrl+P), or everything that can be done here (Ctrl+Shift+P)" onClick={files.find}>
                    <Search size={14} />
                    <span>Search files or run a command</span>
                </button>
                <div className="ideToggles">
                    {!project.missing && <RunControl ref={runner} projectId={project.id} file={files.looking?.path ?? null} onTerminal={id => { setRunError(''); showTerminal(id); }} onError={setRunError} />}
                    {!project.missing && <ServerControl run={run} onDetails={() => reshape({ side: 'servers', lastSide: 'servers' })} onLive={showLive} />}
                    <button type="button" className="ideButton" aria-label="Left panel" aria-pressed={Boolean(shape.side)} title="Show or hide the left panel (Ctrl+B)" onClick={toggles.side}><PanelLeft size={16} /></button>
                    <button type="button" className="ideButton" aria-label="Terminal panel" aria-pressed={shape.bottom} title="Show or hide the terminal panel (Ctrl+J)" onClick={toggles.bottom}><PanelBottom size={16} /></button>
                    <button type="button" className="ideButton" aria-label="Agents panel" aria-pressed={shape.right} title="Show or hide the agents panel (Ctrl+Alt+B)" onClick={toggles.right}><PanelRight size={16} /></button>
                </div>
            </header>

            <div className="ideBody">
                <nav className="ideRail" aria-label="Views">
                    {SIDES.map(found => (
                        <button key={found.id} type="button" className="ideButton" aria-label={found.name} aria-pressed={shape.side === found.id} title={found.name} onClick={() => show(found.id)}>
                            <found.icon size={18} />
                            {found.id === 'changes' && changes.waiting > 0 && <span className="ideCount" aria-label={`${changes.waiting} to review`}>{changes.waiting > 99 ? '99+' : changes.waiting}</span>}
                        </button>
                    ))}
                    <span className="ideRailSpace" />
                    <button type="button" className="ideButton" aria-label="MCP library" title="MCP library: the tool servers your agents can use" onClick={() => setLibrary(true)}><Plug size={18} /></button>
                    <button type="button" className="ideButton" aria-label="Editor settings" title="Editor settings" onClick={files.set}><Settings size={18} /></button>
                </nav>

                {side && (
                    <>
                        <div className="ideSide" style={{ width: shape.sideWidth }}>
                            {side.id === 'files' && (project.missing ? <h1 className="ideHead">{project.name}<span className="folderTag">Missing</span></h1> : files.tree)}
                            {side.id !== 'files' && <div className="ideHead">{side.name}</div>}
                            {side.id === 'changes' && <ChangesView problems={intel.problems} onProblems={() => { reshape({ bottom: true }); setMoreTab('problems'); setProblemsTurn(Date.now()); }} changes={changes} shown={diff} onShow={showDiff} onSteps={showSteps} tests={tests} onTerminal={showTerminal} notes={notes} onNote={note => files.open(note.path, note.line)} onReviewMine={project.agents.length > 0 ? reviewMine : null} />}
                            {side.id === 'search' && <SearchView projectId={project.id} onOpen={(path, line) => files.open(path, line)} onMoved={() => setGitTick(Date.now())} />}
                            {side.id === 'debug' && <DebugView projectId={project.id} debug={debug} file={files.looking?.path ?? null} onOpen={(path, line) => files.open(path, line)} />}
                            {side.id === 'tests' && (
                                <TestsView
                                    onDebug={(key, test) => { reshape({ side: 'debug', lastSide: 'debug' }); debug.startTest(key, test); }}
                                    projectId={project.id} saved={files.saved} onOpen={(path, line) => files.open(path, line)} onTerminal={showTerminal}
                                    onAsk={project.agents.length > 0 ? (text, paths) => { reshape({ right: true }); setAsk({ id: Date.now(), text, context: paths.map(path => ({ kind: 'file' as const, label: path, path })) }); } : null}
                                />
                            )}
                            {side.id === 'git' && <GitView project={project} onShow={(path, staged) => { setGitDiff({ path, staged }); files.view('git-diff'); }} onOpen={path => files.open(path)} onMoved={() => setGitTick(Date.now())} onAsk={project.agents.length > 0 ? (text, paths) => { reshape({ right: true }); setAsk({ id: Date.now(), text, context: paths.map(path => ({ kind: 'file' as const, label: path, path })) }); } : null} />}
                            {side.id === 'servers' && <ServersView run={run} onTerminal={showTerminal} />}
                            {side.id === 'locks' && <ProjectLocks project={project} onChange={onChange} />}
                            {side.id === 'agents' && <ProjectAgents project={project} agents={agents} onChange={onChange} />}
                        </div>
                        <Edge name="Width of the left panel" across grows={1} size={shape.sideWidth} onSize={size('sideWidth')} />
                    </>
                )}

                <div className="ideMain">
                    {error && <div className="agentError editNote" role="alert">{error}</div>}
                    {runError && <div className="agentError editNote" role="alert">{runError} <button type="button" className="linkButton" onClick={() => setRunError('')}>Dismiss</button></div>}
                    {project.missing ? <div className="editEmpty">This project's folder is no longer on this computer.</div> : files.editor}

                    {shape.bottom && !project.missing && (
                        <>
                            <Edge name="Height of the terminal panel" across={false} grows={-1} size={shape.bottomHeight} onSize={size('bottomHeight')} />
                            <section className="ideBottom" aria-label="Terminal" style={{ height: shape.bottomHeight }}>
                                <TerminalPanel projectId={project.id} dark={files.dark} fontSize={files.fontSize} show={terminal} showMore={problemsTurn ? { id: moreTab, turn: problemsTurn } : null} more={[...(uses.length ? [{ id: 'uses', name: `Uses (${uses.length})`, body: <ProblemsView title="Uses" empty="" problems={uses.map(place => ({ ...place, end_line: place.line, end_column: place.column, kind: 'info' as const, message: 'Used here', source: '', code: '' }))} missing={[]} onOpen={(path, line) => files.open(path, line)} onInstall={() => {}} /> }] : []), { id: 'problems', name: intel.problems.length ? `Problems (${intel.problems.length})` : 'Problems', body: <ProblemsView problems={intel.problems} missing={intel.missing} onAsk={project.agents.length > 0 ? fixWithAgent : null} onOpen={(path, line) => files.open(path, line)} onInstall={language => installLanguage(project.id, language).then(made => showTerminal(made.terminal.id)).catch(() => {})} /> }]} extra={watched ? { name: watched.working ? `${watched.agent} (working)` : `${watched.agent}'s commands`, body: <AgentCommands key={watched.id} projectId={project.id} job={watched} /> } : null} />
                            </section>
                        </>
                    )}
                </div>

                {shape.right && (
                    <>
                        <Edge name="Width of the agents panel" across grows={-1} size={shape.rightWidth} onSize={size('rightWidth')} />
                        <aside className="ideRight" aria-label="Agents" style={{ width: shape.rightWidth }}>
                            <Home
                                place={{
                                    projectId: project.id,
                                    projectName: project.name,
                                    agentIds: project.agents.map(agent => agent.id),
                                    point: pointing,
                                    onReview: () => reshape({ side: 'changes', lastSide: 'changes' }),
                                    ask,
                                    looking: files.viewing === 'diff' && diff ? { path: diff.path, line: 1, selected: null, unsaved: false } : files.looking,  // a change being reviewed is the open file too
                                    onWorkHere: agentId => setProjectAgent(project.id, agentId, true).then(onChange),
                                    empty: (
                                        <div className="ideNone">
                                            <div className="ideHead">Agents</div>
                                            <p className="ideNoneTitle">No agent is in this project yet.</p>
                                            <ProjectAgents project={project} agents={agents} onChange={onChange} />
                                        </div>
                                    ),
                                }}
                            />
                        </aside>
                    </>
                )}
            </div>

            <footer className="ideStatus">
                {files.status ?? <span className="statusSpace" />}
                <button type="button" className="statusItem statusButton" title="Show the problems the language servers found" onClick={() => { reshape({ bottom: true }); setMoreTab('problems'); setProblemsTurn(Date.now()); }}>{summary(intel.problems)}</button>
                <span className="statusItem">{project.agents.length === 1 ? '1 agent in this project' : `${project.agents.length} agents in this project`}</span>
            </footer>

            {files.extras}
            {library && <ToolLibrary onClose={() => setLibrary(false)} />}
        </div>
    );
}
