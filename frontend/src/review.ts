import { useEffect, useState } from 'react';
import {
  findProjectFiles, getCodeNotes, getProjectTests, getTerminals, resolveCodeNote, runProjectTests,
  type CodeNote, type Pointed, type ProjectTests, type TerminalInfo,
} from './api';

const WATCH_MS = 3000;
const MOST_POINTED = 12;  // as many as the server takes with one message
const MOST_OFFERED = 10;

export const REVIEW_MINE = 'Review my changes that are not committed yet. Leave a comment on each line that is worth one, then tell me in a few lines what matters most.';
export const MY_CHANGES: Pointed = { kind: 'changes', label: 'My changes' };

function reason(problem: unknown, fallback: string) {
  return problem instanceof Error ? problem.message : fallback;
}

// The project's tests and how each last ended, kept up to date while they are in front of the owner or running
export function useProjectTests(projectId: string, watching: boolean, onStarted: (terminal: TerminalInfo | null) => void) {
  const [tests, setTests] = useState<ProjectTests[]>([]);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const running = tests.some(found => found.state === 'running');

  function look() {
    return getProjectTests(projectId).then(setTests).catch(() => {});
  }

  useEffect(() => {
    setTests([]);
    look();
  }, [projectId]);

  useEffect(() => {
    if (!watching && !running) return;

    const timer = setInterval(() => { if (!document.hidden) look(); }, WATCH_MS);

    return () => clearInterval(timer);
  }, [projectId, watching, running]);

  async function run(key: string | null = null) {
    setBusy(true);
    setError('');

    try {
      const started = await runProjectTests(projectId, key);

      onStarted(started[started.length - 1] ?? null);
    } catch (problem) {
      setError(reason(problem, 'Could not run the tests'));
    } finally {
      setBusy(false);
      look();
    }
  }

  return { tests, error, busy, run };
}

export type Tests = ReturnType<typeof useProjectTests>;

// How a set of tests stands, in a few words
export function testsState(found: ProjectTests) {
  if (found.state === 'never') return found.ready ? 'Not run yet' : 'Cannot run yet';
  if (found.state === 'running') return 'Running';

  const how = found.state === 'passed' ? 'Passed' : `Failed${found.code ? ` (code ${found.code})` : ''}`;

  return found.covers_now ? `${how}, on the files as they are now` : `${how}, before the last change`;
}

// The comments agents left on the project's code, kept up to date. tick changes when an agent has been at work, since
// that is when new ones arrive
export function useCodeNotes(projectId: string, tick: string) {
  const [notes, setNotes] = useState<CodeNote[]>([]);

  function look() {
    return getCodeNotes(projectId).then(setNotes).catch(() => {});
  }

  useEffect(() => { setNotes([]); }, [projectId]);
  useEffect(() => { look(); }, [projectId, tick]);

  useEffect(() => {
    const timer = setInterval(() => { if (!document.hidden) look(); }, WATCH_MS * 2);

    return () => clearInterval(timer);
  }, [projectId]);

  return {
    notes,
    resolve: (id: string) => {
      setNotes(now => now.filter(note => note.id !== id));  // gone from the page at once. If it could not be resolved, the next look brings it back
      resolveCodeNote(projectId, id).catch(() => {}).finally(look);
    },
  };
}

// What the owner points at for the next message to an agent, and what can be found to point at
export function usePointing(projectId: string) {
  const [items, setItems] = useState<Pointed[]>([]);

  useEffect(() => { setItems([]); }, [projectId]);

  return {
    items,
    add: (item: Pointed) => setItems(now => (now.some(other => other.kind === item.kind && other.label === item.label) ? now : [...now, item].slice(-MOST_POINTED))),
    remove: (index: number) => setItems(now => now.filter((_, at) => at !== index)),
    clear: () => setItems([]),
    // Files and the folders they are in by a few letters of their name, and always the owner's own changes and what
    // each terminal last printed
    find: async (query: string): Promise<Pointed[]> => {
      const wanted = query.toLowerCase();
      const [found, open] = await Promise.all([
        query ? findProjectFiles(projectId, query).then(result => result.files).catch(() => []) : Promise.resolve([] as string[]),
        getTerminals(projectId).then(result => result.terminals).catch(() => []),
      ]);
      const folders = [...new Set(found.flatMap(path => path.split('/').slice(0, -1).map((_, at, parts) => parts.slice(0, at + 1).join('/'))))]
        .filter(path => path.slice(path.lastIndexOf('/') + 1).toLowerCase().includes(wanted));
      const always: Pointed[] = [MY_CHANGES, ...open.map(terminal => ({ kind: 'terminal' as const, label: `Terminal: ${terminal.name}`, terminal: terminal.id }))];

      return [
        ...found.map(path => ({ kind: 'file' as const, label: path, path })),
        ...folders.map(path => ({ kind: 'folder' as const, label: path, path })),
        ...always.filter(item => item.label.toLowerCase().includes(wanted)),
      ].slice(0, MOST_OFFERED);
    },
  };
}
