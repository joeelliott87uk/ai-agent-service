import { getActivity, getApprovals } from './api';
import type { Activity, Approval } from './api';

// What an agent at work is doing, and what it is waiting for a yes or no on. Either can arrive without the other
export type Live = { approvals?: Approval[]; activity?: Activity };

// Keeps the page up to date with an agent that is working. The server sends each change as it happens over one open
// connection, so a step shows the moment it starts. Where that is not possible (an old browser, or the connection has
// dropped and the browser is still getting it back) the page asks instead, every askEveryMs, so nothing is ever missed.
// Returns a function that stops it.
export function watchAgent(agentId: string, onChange: (live: Live) => void, askEveryMs: number): () => void {
  let stopped = false;
  let timer: ReturnType<typeof setInterval> | null = null;
  let source: EventSource | null = null;

  async function ask() {
    try {
      const approvals = await getApprovals(agentId);
      if (!stopped) onChange({ approvals });
    } catch {
      // Try again on the next tick
    }

    try {
      const activity = await getActivity(agentId);
      if (!stopped) onChange({ activity });
    } catch {
      // The activity line is a nicety, so a missed check is fine
    }
  }

  function startAsking() {
    if (stopped || timer !== null) return;

    ask();
    timer = setInterval(ask, askEveryMs);
  }

  function stopAsking() {
    if (timer === null) return;

    clearInterval(timer);
    timer = null;
  }

  if (typeof EventSource === 'undefined') {
    startAsking();
  } else {
    source = new EventSource(`/api/agents/${agentId}/stream`);

    source.onmessage = event => {
      if (stopped) return;

      let live: Live;

      try {
        live = JSON.parse(event.data);
      } catch {
        return;  // a message that arrived broken is skipped. The next one has everything in it anyway
      }

      stopAsking();
      onChange({ approvals: live.approvals, activity: live.activity });
    };

    // The browser reconnects by itself. Until it has, ask the old way
    source.onerror = startAsking;
  }

  return () => {
    stopped = true;
    stopAsking();
    source?.close();
  };
}
