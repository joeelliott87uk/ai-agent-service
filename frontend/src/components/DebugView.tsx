import { useEffect, useRef, useState } from 'react';
import { ArrowDownToLine, ArrowUpFromLine, ChevronDown, ChevronRight, Pause, Play, Redo2, Square, X } from 'lucide-react';
import { debugEvaluate, getDebugScopes, getDebugValues, type DebugValue } from '../api';
import type { Debugging } from '../debug';

type DebugViewProps = {
    projectId: string;
    debug: Debugging;
    file: string | null;  // the file that is open, to offer to debug it
    onOpen: (path: string, line?: number) => void;
};

const STOPS = [['uncaught', 'Errors nothing catches'], ['all', 'Every error raised'], ['none', 'No errors']];

function kept(name: string): string[] {
    try { return JSON.parse(window.localStorage.getItem(name) ?? '[]'); } catch { return []; }
}

// One value and, when it has parts, the way to open it. Its parts are asked for when it is opened, not before
function Value({ projectId, value, frame, depth }: { projectId: string; value: DebugValue; frame: number | null; depth: number }) {
    const [parts, setParts] = useState<DebugValue[] | null>(null);
    const [open, setOpen] = useState(false);

    function toggle() {
        setOpen(!open);
        if (!open && parts === null) getDebugValues(projectId, value.ref, frame).then(setParts).catch(() => setParts([]));
    }

    return (
        <li>
            <div className="debugValue" style={{ paddingLeft: `${depth * 0.75}rem` }} title={`${value.name}: ${value.type}\n${value.value}`}>
                {value.ref ? <button type="button" className="treeButton" aria-label={`${open ? 'Close' : 'Open'} ${value.name}`} aria-expanded={open} onClick={toggle}>{open ? <ChevronDown size={12} /> : <ChevronRight size={12} />}</button> : <span className="debugNoTwist" />}
                <span className="debugName">{value.name}</span>
                <span className="debugIs">{value.value}</span>
            </div>
            {open && parts && <ul className="debugValues">{parts.map(part => <Value key={part.name} projectId={projectId} value={part} frame={frame} depth={depth + 1} />)}{parts.length === 0 && <li className="headshotHint debugNone" style={{ paddingLeft: `${(depth + 1) * 0.75 + 1.25}rem` }}>Nothing inside.</li>}</ul>}
        </li>
    );
}

// The debugger down the left: start and step, the calls that led to where it is stopped, the values there, values
// watched, the breakpoints, and what the program printed with a box to work things out in
export default function DebugView({ projectId, debug, file, onOpen }: DebugViewProps) {
    const { state, live, points, said } = debug;
    const stopped = state.status === 'stopped';
    const frames = state.frames ?? [];
    const [chosen, setChosen] = useState<number | null>(null);  // the call whose values are shown
    const [scopes, setScopes] = useState<{ name: string; ref: number; values: DebugValue[] }[]>([]);
    const [watched, setWatched] = useState<string[]>(() => kept(`debug-watch ${projectId}`));
    const [results, setResults] = useState<Record<string, string>>({});
    const [watching, setWatching] = useState('');
    const [asking, setAsking] = useState('');
    const [editing, setEditing] = useState<{ key: string; value: string } | null>(null);  // the breakpoint whose condition is being typed
    const end = useRef<HTMLDivElement>(null);

    const frame = frames.find(found => found.id === chosen) ?? frames[0] ?? null;
    const place = frame ? `${frame.id} ${frame.line}` : '';

    // The values of the chosen call, read again each time the program stops somewhere new
    useEffect(() => {
        if (!stopped || !frame) return setScopes([]);

        let current = true;

        getDebugScopes(projectId, frame.id)
            .then(found => Promise.all(found.filter(scope => !scope.expensive).slice(0, 2).map(async scope => ({ name: scope.name, ref: scope.ref, values: await getDebugValues(projectId, scope.ref, frame.id) }))))
            .then(found => { if (current) setScopes(found); })
            .catch(() => { if (current) setScopes([]); });

        return () => { current = false; };
    }, [projectId, stopped, place]);  // eslint-disable-line react-hooks/exhaustive-deps

    useEffect(() => {
        if (!stopped || !frame) return setResults({});

        let current = true;

        Promise.all(watched.map(expression => debugEvaluate(projectId, expression, frame.id, true).then(found => [expression, found.result], problem => [expression, problem instanceof Error ? problem.message : 'Could not be worked out'])))
            .then(found => { if (current) setResults(Object.fromEntries(found)); });

        return () => { current = false; };
    }, [projectId, stopped, place, watched.join('\n')]);  // eslint-disable-line react-hooks/exhaustive-deps

    useEffect(() => { end.current?.scrollIntoView?.({ block: 'nearest' }); }, [said.length]);

    function watch(next: string[]) {
        setWatched(next);
        try { window.localStorage.setItem(`debug-watch ${projectId}`, JSON.stringify(next)); } catch { /* for this visit only */ }
    }

    async function ask(e: React.FormEvent) {
        e.preventDefault();

        const expression = asking.trim();

        if (!expression) return;

        setAsking('');
        debug.say({ kind: 'asked', text: expression });

        try {
            debug.say({ kind: 'answer', text: (await debugEvaluate(projectId, expression, frame?.id ?? null)).result });
        } catch (problem) {
            debug.say({ kind: 'error', text: `${problem instanceof Error ? problem.message : 'Could not be worked out'}\n` });
        }
    }

    const name = file?.split('/').pop() ?? '';
    const status = state.status === 'stopped' ? `Stopped${frame ? ` in ${frame.name}, ${frame.path.split('/').pop()}:${frame.line}` : ''}${state.reason === 'exception' ? `: ${state.text || 'an error'}` : state.reason && state.reason !== 'step' ? ` (${state.reason})` : ''}`
        : state.status === 'running' ? `${state.name} is running…` : state.status === 'starting' ? 'Starting…'
        : state.status === 'ended' ? `${state.name} ended${state.code === null || state.code === undefined ? '' : ` with code ${state.code}`}.` : '';
    const all = Object.entries(points).flatMap(([path, lines]) => lines.map(point => ({ path, ...point })));

    return (
        <div className="gitView debugView">
            {live ? (
                <div className="debugBar" role="toolbar" aria-label="Debugger">
                    <button type="button" className="ideButton" aria-label="Continue" title="Continue (F5)" disabled={!stopped} onClick={() => debug.go('continue')}><Play size={15} /></button>
                    <button type="button" className="ideButton" aria-label="Step over" title="Step over: run this line (F10)" disabled={!stopped} onClick={() => debug.go('over')}><Redo2 size={15} /></button>
                    <button type="button" className="ideButton" aria-label="Step into" title="Step into the call on this line (F11)" disabled={!stopped} onClick={() => debug.go('into')}><ArrowDownToLine size={15} /></button>
                    <button type="button" className="ideButton" aria-label="Step out" title="Step out of this call (Shift+F11)" disabled={!stopped} onClick={() => debug.go('out')}><ArrowUpFromLine size={15} /></button>
                    <button type="button" className="ideButton" aria-label="Pause" title="Pause it where it is" disabled={state.status !== 'running'} onClick={() => debug.go('pause')}><Pause size={15} /></button>
                    <button type="button" className="ideButton" aria-label="Stop" title="Stop debugging (Shift+F5)" onClick={() => debug.go('stop')}><Square size={14} /></button>
                </div>
            ) : (
                <button type="button" className="primaryButton gitHubWide" disabled={!debug.debugs(file)} title={debug.debugs(file) ? 'Runs it and stops at your breakpoints (F5)' : file ? 'There is no debugger set up for this kind of file yet. Python has one' : 'Open a file to debug it'} onClick={() => file && debug.start(file)}>
                    Debug {debug.debugs(file) ? name : 'the open file'}
                </button>
            )}
            {!live && (state.servers ?? []).map(server => (
                <button key={server.key} type="button" className="secondaryButton gitHubWide" title="Starts this server under the debugger, in place of the one that is running. It runs without reloading on save while it is debugged" onClick={() => debug.startServer(server.key)}>Debug the {server.name} server</button>
            ))}
            {status && <p className="debugStatus" role="status">{status}</p>}
            {debug.error && <div className="agentError" role="alert">{debug.error}</div>}
            <label className="debugStops">Stop on<select aria-label="Stop on" value={debug.onError} title="Takes effect the next time debugging starts" onChange={e => debug.setOnError(e.target.value)}>{STOPS.map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>

            {stopped && (
                <section aria-label="Call stack">
                    <div className="jobSection">Call stack</div>
                    <ul className="debugList">
                        {frames.map(found => (
                            <li key={found.id}>
                                <button type="button" className={`debugFrame ${found.id === frame?.id ? 'active' : ''} ${found.mine ? '' : 'other'}`} title={found.mine ? `${found.path}, line ${found.line}` : `${found.path}, which is not in this project`} onClick={() => { setChosen(found.id); if (found.mine) onOpen(found.path, found.line); }}>
                                    <span>{found.name}</span><span className="testTook">{found.path.split(/[\\/]/).pop()}:{found.line}</span>
                                </button>
                            </li>
                        ))}
                    </ul>
                </section>
            )}

            {stopped && scopes.map(scope => (
                <section key={scope.name} aria-label={scope.name}>
                    <div className="jobSection">{scope.name}</div>
                    <ul className="debugValues">{scope.values.map(value => <Value key={value.name} projectId={projectId} value={value} frame={frame?.id ?? null} depth={0} />)}</ul>
                </section>
            ))}

            <section aria-label="Watch">
                <div className="jobSection">Watch</div>
                <ul className="debugList">
                    {watched.map(expression => (
                        <li key={expression} className="debugValue">
                            <button type="button" className="treeButton" aria-label={`Stop watching ${expression}`} onClick={() => watch(watched.filter(one => one !== expression))}><X size={12} /></button>
                            <span className="debugName">{expression}</span>
                            <span className="debugIs">{stopped ? results[expression] ?? '…' : ''}</span>
                        </li>
                    ))}
                </ul>
                <form onSubmit={e => { e.preventDefault(); if (watching.trim() && !watched.includes(watching.trim())) watch([...watched, watching.trim()]); setWatching(''); }}>
                    <input className="debugBox" aria-label="Watch an expression" placeholder="An expression to watch, such as len(rows)" value={watching} spellCheck={false} onChange={e => setWatching(e.target.value)} />
                </form>
            </section>

            <section aria-label="Breakpoints">
                <div className="jobSection">Breakpoints</div>
                {all.length === 0 && <p className="headshotHint">None yet. Click to the left of a line's number to stop there.</p>}
                <ul className="debugList">
                    {all.map(point => {
                        const key = `${point.path}:${point.line}`;
                        const made = state.breakpoints?.[point.path]?.find(one => one.line === point.line);

                        return (
                            <li key={key}>
                                <div className="debugPoint">
                                    <span className={`light ${live && made && !made.verified ? 'amber' : 'red'}`} role="img" aria-label={live && made && !made.verified ? 'Not set' : 'Breakpoint'} title={live && made && !made.verified ? made.message || 'The debugger could not stop here' : 'Breakpoint'} />
                                    <button type="button" className="testName" title={`${point.path}, line ${point.line}`} onClick={() => onOpen(point.path, point.line)}>{point.path.split('/').pop()}:{point.line}</button>
                                    <button type="button" className="linkButton" title="Stop here only when this is true" onClick={() => setEditing({ key, value: point.condition ?? '' })}>{point.condition ? `if ${point.condition}` : 'if…'}</button>
                                    <button type="button" className="treeButton" aria-label={`Remove the breakpoint at ${key}`} onClick={() => debug.toggle(point.path, point.line)}><X size={12} /></button>
                                </div>
                                {editing?.key === key && (
                                    <form onSubmit={e => { e.preventDefault(); debug.condition(point.path, point.line, editing.value); setEditing(null); }}>
                                        <input className="debugBox" autoFocus aria-label={`Condition for ${key}`} placeholder="Stop only when this is true, such as price > 100. Empty is always" value={editing.value} spellCheck={false} onChange={e => setEditing({ key, value: e.target.value })} onKeyDown={e => { if (e.key === 'Escape') setEditing(null); }} />
                                    </form>
                                )}
                            </li>
                        );
                    })}
                </ul>
            </section>

            <section aria-label="Debug console">
                <div className="jobSection">Console</div>
                <pre className="debugSaid" aria-label="What the program printed">
                    {said.length === 0 && <span className="debugQuiet">The program prints in its own terminal tab, where it can be typed into. What you work out below shows here.</span>}
                    {said.map((line, index) => <span key={index} className={line.kind}>{line.kind === 'asked' ? `> ${line.text}\n` : line.kind === 'answer' ? `${line.text}\n` : line.text}</span>)}
                    <div ref={end} />
                </pre>
                <form onSubmit={ask}>
                    <input className="debugBox" aria-label="Work out an expression" placeholder={stopped ? 'Work something out here, such as rows[0]' : 'Works while the program is stopped'} disabled={!stopped} value={asking} spellCheck={false} onChange={e => setAsking(e.target.value)} />
                </form>
            </section>
        </div>
    );
}
