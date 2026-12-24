import { getTerminals } from './api';

const RETRY_MS = 1000;  // how long to wait before listening again after the connection drops
const MOST_SENT = 50_000;  // characters sent in one go. A bigger paste goes in pieces, in order

// A command a shell said it ran, and how it ended: 0 for well, anything else for not
export type Ran = { command: string; code: number };

const SAID = /\x1b\]633;E;([^\x07\x1b]*)\x07\x1b\]133;D;(\d+)\x07/g;
const STARTED = '\x1b]633;E;';

// Finds the commands a shell said it ran in what it printed. A shell that is asked to (see the server's terminals) says
// each one as it shows its next prompt, in a way that draws nothing. What it says can arrive in two pieces, so the
// start of one that has not finished yet is handed back as carry, to be put in front of the next piece
export function readRan(carry: string, text: string): { ran: Ran[]; carry: string } {
  const all = carry + text;
  const ran = [...all.matchAll(SAID)].map(found => ({ command: found[1].replace(/\\(n|\\)/g, (_, what) => (what === 'n' ? '\n' : '\\')), code: Number(found[2]) }));
  const open = all.lastIndexOf(STARTED);
  const unfinished = open !== -1 && !SAID.test(all.slice(open));

  SAID.lastIndex = 0;

  return { ran, carry: unfinished ? all.slice(open) : '' };
}

export type Joined = {
  send: (text: string) => void;
  resize: (cols: number, rows: number) => void;
  leave: () => void;
};

// Joins the page to a terminal that is running on the server. What the terminal prints arrives over one open
// connection, and every piece says how far it goes, so after a dropped connection the page asks again from exactly
// there: nothing is shown twice and nothing is missed. What is typed is sent one request at a time, so it always
// arrives in the order it was typed. onEnded is called once: with how the shell ended, or with gone true when the
// terminal is no longer on the server at all, having been closed from somewhere else. onRan is told each command the
// shell says it ran, once: what is shown again after the page comes back is not told again.
function readKept(name: string) {
  try {
    return window.sessionStorage.getItem(name);
  } catch {
    return null;
  }
}

function keepFor(name: string, value: string) {
  try {
    window.sessionStorage.setItem(name, value);
  } catch {
    // Then a command may be told twice after a reload, which the history drops
  }
}

type Draws = { write: (bytes: Uint8Array, done?: () => void) => void };

// Stands between a drawn terminal and its shell. A shell asks its terminal questions in what it prints, and the terminal
// answers by "typing". That is right the first time, but when old output is drawn again after a reload the same answers
// would be typed into the shell as text. So while old output is being drawn, nothing is passed on
export function replayGuard(send: (text: string) => void) {
  let replaying = 0;

  return {
    print(terminal: Draws, bytes: Uint8Array, old: boolean) {
      if (!old) {
        terminal.write(bytes);
        return;
      }

      replaying += 1;
      terminal.write(bytes, () => { replaying -= 1; });
    },
    typed(text: string) {
      if (replaying === 0) send(text);
    },
  };
}

export function joinTerminal(
  projectId: string, id: string, onData: (bytes: Uint8Array, old: boolean) => void, onEnded: (code: number | null, gone: boolean) => void, onRan?: (ran: Ran) => void,
): Joined {
  const base = `/api/projects/${projectId}/terminals/${id}`;
  let at = 0;
  let left = false;
  let source: EventSource | null = null;
  let retry: ReturnType<typeof setTimeout> | null = null;
  let waiting = '';
  let sending = false;
  let carry = '';
  const reader = new TextDecoder();
  const toldKey = `code-ran-${id}`;  // how far into what it printed the commands have been told, kept while this browser tab is
  let told = Number(readKept(toldKey)) || 0;

  function end(code: number | null, gone: boolean) {
    if (left) return;

    leave();
    onEnded(code, gone);
  }

  function listen() {
    if (left) return;

    source = new EventSource(`${base}/stream?after=${at}`);

    source.onmessage = event => {
      const message = JSON.parse(event.data);

      if (message.ended) {
        end(message.code ?? null, false);
        return;
      }

      const bytes = Uint8Array.from(atob(message.data), letter => letter.charCodeAt(0));

      at = message.at;
      onData(bytes, message.old === true);  // old: a page was sent this before, so it is drawn and not answered

      if (onRan && at > told) {
        const found = readRan(carry, reader.decode(bytes, { stream: true }));

        carry = found.carry;
        found.ran.forEach(onRan);
        told = at;
        keepFor(toldKey, String(at));
      }
    };

    // The browser would reconnect by itself, but from the start. So the page reconnects, from where it got to, and
    // first makes sure the terminal is still there
    source.onerror = () => {
      source?.close();
      source = null;
      if (left) return;

      getTerminals(projectId)
        .then(found => (found.terminals.some(terminal => terminal.id === id) ? again() : end(null, true)))
        .catch(() => again());
    };
  }

  function again() {
    if (!left) retry = setTimeout(listen, RETRY_MS);
  }

  async function flush() {
    if (sending || left || !waiting) return;

    sending = true;
    const data = waiting.slice(0, MOST_SENT);
    waiting = waiting.slice(MOST_SENT);

    try {
      await fetch(`${base}/input`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ data }) });
    } catch {
      // The connection dropped. What is printed says whether it arrived, and typing it again is always safe
    } finally {
      sending = false;
      flush();
    }
  }

  function leave() {
    left = true;
    source?.close();
    if (retry !== null) clearTimeout(retry);
  }

  listen();

  return {
    send(text) {
      waiting += text;
      flush();
    },
    resize(cols, rows) {
      if (left) return;

      fetch(`${base}/size`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ cols, rows }) }).catch(() => {});
    },
    leave,
  };
}

// The web addresses in a line a terminal printed, each with where it starts and ends, so they can be clicked. What
// usually follows an address in a sentence, such as a full stop or a closing bracket, is not part of it
export function linksIn(line: string): { start: number; end: number; url: string }[] {
    const found: { start: number; end: number; url: string }[] = [];

    for (const match of line.matchAll(/https?:\/\/[^\s"'<>`]+/g)) {
        const url = match[0].replace(/[.,;:!?)\]}]+$/, '');

        if (url.length > 'https://'.length) found.push({ start: match.index, end: match.index + url.length, url });
    }

    return found;
}
