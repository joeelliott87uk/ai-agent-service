import { useEffect, useRef, useState } from 'react';
import { acceptJobFiles, getProjectJobs, rejectJobBlock, rejectJobFiles, undoProjectJob, type Block, type JobFile, type ProjectJob } from './api';

const WATCH_MS = 3000;  // how often the page asks while an agent is working or the list is in front of the owner
const IDLE_MS = 15000;  // and how often otherwise, which is only for the count beside the icon

function reason(problem: unknown, fallback: string) {
  return problem instanceof Error ? problem.message : fallback;
}

// What agents have changed in a project, job by job, kept up to date, and what the owner can do about it: accept a file,
// put a file back as it was before the job, or undo a whole job. watching is true while the list is in front of the owner
export function useChanges(projectId: string, watching: boolean) {
  const [jobs, setJobs] = useState<ProjectJob[]>([]);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [moved, setMoved] = useState(0);  // goes up each time a file was accepted or put back, so a change being shown is read again
  const working = jobs.some(job => job.working);
  const current = useRef(projectId);
  const latest = useRef(jobs);  // the list as last read, for what follows an accept or a put back to be worked out at once

  current.current = projectId;
  latest.current = jobs;

  function look() {
    return getProjectJobs(projectId).then(found => { if (current.current === projectId) setJobs(found); }).catch(() => {});  // a look that failed is made again at the next one
  }

  useEffect(() => {
    setJobs([]);
    look();
  }, [projectId]);

  useEffect(() => {
    const timer = setInterval(() => { if (!document.hidden) look(); }, watching || working ? WATCH_MS : IDLE_MS);

    return () => clearInterval(timer);
  }, [projectId, watching, working]);

  // Does one thing to a job and gives back the list as it stands after, or null when it could not be done
  async function act(work: () => Promise<ProjectJob>, fallback: string) {
    setBusy(true);
    setError('');

    try {
      const job = await work();
      const after = latest.current.map(found => (found.id === job.id ? job : found));

      latest.current = after;
      setJobs(after);
      setMoved(count => count + 1);

      return after;
    } catch (problem) {
      setError(reason(problem, fallback));
      look();

      return null;
    } finally {
      setBusy(false);
    }
  }

  // Accepts everything that waits, one job after another, for clearing what was there before reviewing began
  async function acceptAll() {
    const waits = queue(latest.current);

    for (const jobId of [...new Set(waits.map(found => found.jobId))]) {
      const done = await act(() => acceptJobFiles(projectId, jobId, waits.filter(found => found.jobId === jobId).map(found => found.path)), 'Could not accept that');

      if (!done) return;
    }
  }

  return {
    jobs, error, busy, moved,
    waiting: queue(jobs).length,  // what can be reviewed now: a job still working is not counted until it stops
    look, acceptAll,
    accept: (jobId: string, paths: string[]) => act(() => acceptJobFiles(projectId, jobId, paths), 'Could not accept that'),
    reject: (jobId: string, paths: string[]) => act(() => rejectJobFiles(projectId, jobId, paths), 'Could not put that back'),
    rejectBlock: (jobId: string, path: string, seen: string, block: Block) => act(() => rejectJobBlock(projectId, jobId, path, seen, block), 'Could not put that block back'),
    undo: (jobId: string) => act(() => undoProjectJob(projectId, jobId), 'Could not undo that job'),
  };
}

export type Changes = ReturnType<typeof useChanges>;

// Every file agents changed that still waits, by its path, with how it stands. The newest job to touch a file speaks for it
export function touchedBy(jobs: ProjectJob[]) {
  const touched: Record<string, string> = {};

  for (const job of jobs) {
    for (const file of job.files) {
      if (waits(file) && !(file.path in touched)) touched[file.path] = file.state;
    }
  }

  return touched;
}

// A few characters that differ whenever anything about the agents' work does, for what is drawn from it to be read again
export function signatureOf(jobs: ProjectJob[]) {
  return jobs.map(job => `${job.id}${job.status}${job.files.map(file => `${file.path}${file.state}${file.added}${file.removed}${file.accepted}`).join()}`).join('|');
}

export function nameOf(path: string) {
  return path.slice(path.lastIndexOf('/') + 1);
}

export function folderOf(path: string) {
  return path.includes('/') ? path.slice(0, path.lastIndexOf('/')) : '';
}

export type Waiting = { jobId: string; path: string };

// Whether a file still waits for the owner: neither accepted nor put back
export function waits(file: JobFile) {
  return file.state !== 'put back' && !file.accepted;
}

// What waits for the owner, in the order to work through it: the job that finished first on top. A job that is still
// working is left out until it stops, so nothing is reviewed that the agent may yet change again
export function queue(jobs: ProjectJob[]): Waiting[] {
  return [...jobs].reverse().filter(job => !job.working).flatMap(job => job.files.filter(waits).map(file => ({ jobId: job.id, path: file.path })));
}

// The one to show after this one: the next in the queue, round to the first again. null when nothing else waits
export function following(jobs: ProjectJob[], from: Waiting): Waiting | null {
  const all = queue(jobs);
  const at = all.findIndex(found => found.jobId === from.jobId && found.path === from.path);
  const rest = [...all.slice(at + 1), ...all.slice(0, Math.max(at, 0))];

  return rest[0] ?? null;
}
