import { useEffect, useRef, useState } from 'react';
import { acceptJobFiles, getProjectJobs, rejectJobFiles, undoProjectJob, type ProjectJob } from './api';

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

  current.current = projectId;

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

  async function act(work: () => Promise<ProjectJob>, fallback: string) {
    setBusy(true);
    setError('');

    try {
      const job = await work();

      setJobs(now => now.map(found => (found.id === job.id ? job : found)));
      setMoved(count => count + 1);
    } catch (problem) {
      setError(reason(problem, fallback));
      look();
    } finally {
      setBusy(false);
    }
  }

  return {
    jobs, error, busy, moved,
    waiting: jobs.reduce((total, job) => total + job.waiting, 0),
    look,
    accept: (jobId: string, paths: string[]) => act(() => acceptJobFiles(projectId, jobId, paths), 'Could not accept that'),
    reject: (jobId: string, paths: string[]) => act(() => rejectJobFiles(projectId, jobId, paths), 'Could not put that back'),
    undo: (jobId: string) => act(() => undoProjectJob(projectId, jobId), 'Could not undo that job'),
  };
}

export type Changes = ReturnType<typeof useChanges>;

export function nameOf(path: string) {
  return path.slice(path.lastIndexOf('/') + 1);
}

export function folderOf(path: string) {
  return path.includes('/') ? path.slice(0, path.lastIndexOf('/')) : '';
}
