import { useEffect, useRef, useState } from 'react';
import { proveServers, fixServer, getServers, setOwnServers, startServer, stopServer, type OwnServer, type ProjectServer, type TerminalInfo } from './api';

const LOOK_MS = 2000;  // how often the page asks how the servers stand: whether each is ready, running, and where

function reason(problem: unknown, fallback: string) {
  return problem instanceof Error ? problem.message : fallback;
}

// A project's servers, kept up to date, and everything that can be done with them. After each thing done, onTerminal is
// told which terminal a server or a set-up command has just started in, so the page can show it, or null when the
// terminals only changed
export function useServers(projectId: string, onTerminal: (terminal: TerminalInfo | null) => void) {
  const [servers, setServers] = useState<ProjectServer[]>([]);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const told = useRef(onTerminal);

  told.current = onTerminal;

  function look() {
    return getServers(projectId).then(setServers).catch(() => {});  // a look that failed is made again at the next one
  }

  useEffect(() => {
    setServers([]);
    look();

    const timer = setInterval(() => { if (!document.hidden) look(); }, LOOK_MS);

    return () => clearInterval(timer);
  }, [projectId]);

  // Does each thing in turn, shows the terminal of the last one, and then looks at how things stand
  async function act(work: (() => Promise<TerminalInfo | void>)[], fallback: string) {
    setBusy(true);
    setError('');

    try {
      let last: TerminalInfo | void = undefined;

      for (const step of work) last = (await step()) ?? last;

      told.current(last ?? null);
    } catch (problem) {
      setError(reason(problem, fallback));
    } finally {
      setBusy(false);
      look();
    }
  }

  const going = servers.filter(server => server.state === 'running');
  const startable = servers.filter(server => server.ready && server.state !== 'setting up');

  return {
    servers, error, busy, going, startable,
    start: (key: string) => act([() => startServer(projectId, key)], 'Could not start the server'),
    stop: (key: string) => act([() => stopServer(projectId, key)], 'Could not stop the server'),
    // Tries every server: starts it, waits for it to answer, stops it. What was found shows with each one
    prove: () => act([() => proveServers(projectId).then(() => undefined)], 'Could not check the servers'),
    fix: (key: string, need: string) => act([() => fixServer(projectId, key, need)], 'Could not run that'),
    // Every server that is ready, started or started again with one press
    startAll: () => act(startable.map(server => () => startServer(projectId, server.key)), 'Could not start the servers'),
    stopAll: () => act(going.map(server => () => stopServer(projectId, server.key)), 'Could not stop the servers'),
    setOwn: (own: OwnServer[]) => act([() => setOwnServers(projectId, own).then(setServers)], 'Could not save your servers'),
  };
}

export type Servers = ReturnType<typeof useServers>;

export function serverLabel(server: ProjectServer) {
  return server.folder ? `${server.name} (${server.folder})` : server.name;
}

// How a server stands, in a few words
export function serverState(server: ProjectServer) {
  if (server.state === 'running' && server.address && server.answers === false) return `Started, but nothing is answering at ${server.address}`;
  if (server.state === 'running') return server.address ? `Running at ${server.address}` : 'Starting';
  if (server.state === 'setting up') return 'Setting up';
  if (server.state === 'ended') return server.code ? `Stopped with an error (code ${server.code})` : 'Stopped';

  return server.ready ? 'Ready to start' : 'Not ready';
}
