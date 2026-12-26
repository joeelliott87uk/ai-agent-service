import { useCallback, useEffect, useRef, useState } from 'react';
import { debugDo, getDebug, setDebugBreakpoints, startDebug, type DebugPoint, type DebugState } from './api';

const POLL_MS = 500;
const MOST_LINES = 3000;  // pieces of output kept on the page

export type Said = { kind: 'out' | 'error' | 'asked' | 'answer'; text: string };
type Points = Record<string, DebugPoint[]>;

function kept<T>(name: string, otherwise: T): T {
  try {
    return JSON.parse(window.localStorage.getItem(name) ?? 'null') ?? otherwise;
  } catch {
    return otherwise;
  }
}

function keep(name: string, value: unknown) {
  try { window.localStorage.setItem(name, JSON.stringify(value)); } catch { /* it still works, for this visit */ }
}

// The debugger as the Code window holds it: what is being debugged and where it is stopped, the breakpoints (kept on
// this computer, by project), and what the program has printed. onStopped is told each new place it stops
export function useDebug(projectId: string, onStopped: (path: string, line: number) => void, onTerminal?: (id: string) => void) {
  const [state, setState] = useState<DebugState>({ status: 'none', files: [] });
  const [points, setPoints] = useState<Points>(() => kept(`breakpoints ${projectId}`, {}));
  const [onError, setOnErrorNow] = useState<string>(() => kept(`debug-errors ${projectId}`, 'uncaught'));
  const [said, setSaid] = useState<Said[]>([]);
  const [error, setError] = useState('');
  const at = useRef(0);  // how much of what it printed has been read
  const last = useRef('');  // the place it was last seen stopped, so the editor is only taken there once
  const told = useRef(onStopped);
  const shows = useRef(onTerminal);
  const shown = useRef('');  // the terminal already brought forward, so it is only done once for each run

  told.current = onStopped;
  shows.current = onTerminal;

  const live = state.status === 'starting' || state.status === 'running' || state.status === 'stopped';

  // What it printed is only taken from the regular asking, which says where it has read to. The answer to an action
  // carries everything printed so far, and taking that too would show it twice
  const take = useCallback((next: DebugState, printed = false) => {
    if (printed && next.output?.length) setSaid(now => [...now, ...next.output!].slice(-MOST_LINES));
    if (printed && next.output_at !== undefined) at.current = next.output_at;

    const top = next.status === 'stopped' ? next.frames?.find(frame => frame.mine) : undefined;
    const place = top ? `${top.id} ${top.path} ${top.line}` : '';

    if (place && place !== last.current) told.current(top!.path, top!.line);

    if (next.terminal && next.terminal !== shown.current && next.status !== 'ended') {
      shown.current = next.terminal;
      shows.current?.(next.terminal);
    }

    last.current = place;
    setState(next);
  }, []);

  const read = useCallback(() => getDebug(projectId, at.current).then(next => take(next, true)).catch(() => {}), [projectId, take]);

  useEffect(() => { read(); }, [read]);

  useEffect(() => {
    if (!live) return;

    const timer = window.setInterval(read, POLL_MS);
    return () => window.clearInterval(timer);
  }, [live, read]);

  async function act(work: () => Promise<DebugState>) {
    setError('');

    try {
      take(await work());
    } catch (problem) {
      setError(problem instanceof Error ? problem.message : 'The debugger could not do that');
    }
  }

  function begin(what: { file: string } | { tests: string; test: string } | { server: string }) {
    at.current = 0;
    last.current = '';
    setSaid([]);

    return act(() => startDebug(projectId, what, points, onError));
  }

  // Sets one file's breakpoints, here and in a program that is being debugged
  function setFile(path: string, next: DebugPoint[]) {
    const all = { ...points, [path]: next };

    if (next.length === 0) delete all[path];

    setPoints(all);
    keep(`breakpoints ${projectId}`, all);
    if (live) act(() => setDebugBreakpoints(projectId, path, next));
  }

  return {
    state, live, points, said, error, onError,
    start: (file: string) => begin({ file }),
    startTest: (tests: string, test: string) => begin({ tests, test }),
    startServer: (server: string) => begin({ server }),
    go: (what: 'continue' | 'over' | 'into' | 'out' | 'pause' | 'stop') => act(() => debugDo(projectId, what)),
    toggle: (path: string, line: number) => setFile(path, (points[path] ?? []).some(point => point.line === line) ? (points[path] ?? []).filter(point => point.line !== line) : [...(points[path] ?? []), { line }].sort((a, b) => a.line - b.line)),
    condition: (path: string, line: number, condition: string) => setFile(path, (points[path] ?? []).map(point => (point.line === line ? { line, ...(condition.trim() ? { condition: condition.trim() } : {}) } : point))),
    setOnError: (next: string) => { setOnErrorNow(next); keep(`debug-errors ${projectId}`, next); },
    say: (line: Said) => setSaid(now => [...now, line].slice(-MOST_LINES)),
    debugs: (path: string | null) => path !== null && state.files.some(end => path.toLowerCase().endsWith(end)),
  };
}

export type Debugging = ReturnType<typeof useDebug>;
