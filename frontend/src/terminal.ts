import { getTerminals } from './api';

const RETRY_MS = 1000;  // how long to wait before listening again after the connection drops
const MOST_SENT = 50_000;  // characters sent in one go. A bigger paste goes in pieces, in order

export type Joined = {
  send: (text: string) => void;
  resize: (cols: number, rows: number) => void;
  leave: () => void;
};

// Joins the page to a terminal that is running on the server. What the terminal prints arrives over one open
// connection, and every piece says how far it goes, so after a dropped connection the page asks again from exactly
// there: nothing is shown twice and nothing is missed. What is typed is sent one request at a time, so it always
// arrives in the order it was typed. onEnded is called once: with how the shell ended, or with gone true when the
// terminal is no longer on the server at all, having been closed from somewhere else.
export function joinTerminal(projectId: string, id: string, onData: (bytes: Uint8Array) => void, onEnded: (code: number | null, gone: boolean) => void): Joined {
  const base = `/api/projects/${projectId}/terminals/${id}`;
  let at = 0;
  let left = false;
  let source: EventSource | null = null;
  let retry: ReturnType<typeof setTimeout> | null = null;
  let waiting = '';
  let sending = false;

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

      at = message.at;
      onData(Uint8Array.from(atob(message.data), letter => letter.charCodeAt(0)));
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
