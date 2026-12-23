import type { Ran } from './terminal';

// The commands run in a project's terminals, newest last, kept in this browser so they are there after a reload or a
// restart. It is a list to pick from, not a log: the same command twice in a row is kept once
export type Past = Ran & { when: number };

const MOST = 300;
const name = (projectId: string) => `code-history-${projectId}`;

export function recall(projectId: string): Past[] {
  try {
    const kept = JSON.parse(window.localStorage.getItem(name(projectId)) ?? '[]');

    return Array.isArray(kept) ? kept.filter(one => typeof one?.command === 'string') : [];
  } catch {
    return [];
  }
}

export function remember(projectId: string, ran: Ran, when = Date.now()) {
  const command = ran.command.trim();

  if (!command) return;

  const past = recall(projectId);
  const kept = past.length > 0 && past[past.length - 1].command === command ? past.slice(0, -1) : past;

  try {
    window.localStorage.setItem(name(projectId), JSON.stringify([...kept, { command, code: ran.code, when }].slice(-MOST)));
  } catch {
    // The terminal works the same without it
  }
}
