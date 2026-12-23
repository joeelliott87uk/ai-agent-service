import { useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { Bot, Files, Home as HomeIcon, LayoutGrid, Lock, PanelBottom, PanelLeft, PanelRight, Search, Settings, Users, type LucideIcon } from 'lucide-react';
import { setProjectAgent, type Agent, type Project } from '../api';
import Home from '../pages/Home';
import type { Command } from './CommandPalette';
import { ProjectAgents, ProjectLocks } from './ProjectAccess';
import { useProjectFiles } from './ProjectFiles';

// What the panel down the left can show. A new view is one more line here and one more case where the panel is drawn
const SIDES: { id: string; name: string; icon: LucideIcon }[] = [
    { id: 'files', name: 'Files', icon: Files },
    { id: 'locks', name: 'Locked files', icon: Lock },
    { id: 'agents', name: 'Agents in this project', icon: Users },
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
        reshape(now.current.side === id ? { side: null } : { side: id, lastSide: id });
    }

    const toggles = {
        side: () => reshape({ side: now.current.side ? null : now.current.lastSide }),
        bottom: () => reshape({ bottom: !now.current.bottom }),
        right: () => reshape({ right: !now.current.right }),
    };

    const more: Command[] = [
        { name: shape.side ? 'Hide the left panel' : 'Show the left panel', keys: 'Ctrl+B', run: toggles.side },
        { name: shape.bottom ? 'Hide the terminal panel' : 'Show the terminal panel', keys: 'Ctrl+J', run: toggles.bottom },
        { name: shape.right ? 'Hide the agents panel' : 'Show the agents panel', keys: 'Ctrl+Alt+B', run: toggles.right },
        ...SIDES.filter(side => side.id !== shape.side).map(side => ({ name: `Show: ${side.name}`, run: () => show(side.id) })),
        { name: 'All projects', run: () => navigate('/code') },
        { name: 'Close this project', run: onClose },
        { name: 'Go to Home', run: () => navigate('/') },
        { name: 'Go to Agents', run: () => navigate('/agents') },
    ];

    const files = useProjectFiles(project, onChange, more);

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
        }

        window.addEventListener('keydown', handleKey);
        return () => window.removeEventListener('keydown', handleKey);
    }, []);

    const side = SIDES.find(found => found.id === shape.side);
    const size = (which: Size) => (wanted: number) => reshape({ [which]: within(which, wanted) });

    return (
        <div className={`ide ${files.dark ? 'dark' : ''}`}>
            <header className="ideTop">
                <h1 className="ideName" title={project.path}>{project.name}{project.missing && <span className="folderTag">Missing</span>}</h1>
                <button type="button" className="ideSearch" title="Find a file by name (Ctrl+P), or everything that can be done here (Ctrl+Shift+P)" onClick={files.find}>
                    <Search size={14} />
                    <span>Search files or run a command</span>
                </button>
                <div className="ideToggles">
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
                        </button>
                    ))}
                    <span className="ideRailSpace" />
                    <button type="button" className="ideButton" aria-label="All projects" title="All projects" onClick={() => navigate('/code')}><LayoutGrid size={18} /></button>
                    <button type="button" className="ideButton" aria-label="Home" title="Home" onClick={() => navigate('/')}><HomeIcon size={18} /></button>
                    <button type="button" className="ideButton" aria-label="Agents" title="Agents" onClick={() => navigate('/agents')}><Bot size={18} /></button>
                    <button type="button" className="ideButton" aria-label="Editor settings" title="Editor settings" onClick={files.set}><Settings size={18} /></button>
                </nav>

                {side && (
                    <>
                        <div className="ideSide" style={{ width: shape.sideWidth }}>
                            {side.id === 'files' && (project.missing ? <div className="codeNone">This project's folder is no longer on this computer.</div> : files.tree)}
                            {side.id !== 'files' && <div className="ideHead">{side.name}</div>}
                            {side.id === 'locks' && <ProjectLocks project={project} onChange={onChange} />}
                            {side.id === 'agents' && <ProjectAgents project={project} agents={agents} onChange={onChange} />}
                        </div>
                        <Edge name="Width of the left panel" across grows={1} size={shape.sideWidth} onSize={size('sideWidth')} />
                    </>
                )}

                <div className="ideMain">
                    {error && <div className="agentError editNote" role="alert">{error}</div>}
                    {project.missing ? <div className="editEmpty">This project's folder is no longer on this computer.</div> : files.editor}

                    {shape.bottom && (
                        <>
                            <Edge name="Height of the terminal panel" across={false} grows={-1} size={shape.bottomHeight} onSize={size('bottomHeight')} />
                            <section className="ideBottom" aria-label="Terminal" style={{ height: shape.bottomHeight }}>
                                <div className="ideHead">Terminal</div>
                                <div className="ideSoon">The terminal is the next thing to be built. It will run here, under your code.</div>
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
                <span className="statusItem">{project.agents.length === 1 ? '1 agent in this project' : `${project.agents.length} agents in this project`}</span>
            </footer>

            {files.extras}
        </div>
    );
}
