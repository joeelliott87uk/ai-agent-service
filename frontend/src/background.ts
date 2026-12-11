import type { TeamPart, WorkLog, WorkflowState } from './api';

export type ChatReply = { text: string; image: string | null; conversationId: string; log?: WorkLog | null; workflow?: WorkflowState | null; team?: TeamPart[] };

export type JobState =
  | { status: 'none' }
  | { status: 'running'; message: string; conversation_id: string | null }
  | {
      status: 'done';
      message: string;
      conversation_id: string | null;
      result: { response: string; image: string | null; conversation_id: string; log?: WorkLog | null; workflow?: WorkflowState | null; team?: TeamPart[] };
    }
  | { status: 'failed'; message: string; conversation_id: string | null; error: string };

const POLL_MS = 1000;
const GIVE_UP_MS = 120_000;

export async function getJob(agentId: string): Promise<JobState> {
  const response = await fetch(`/api/agents/${agentId}/job`);
  if (!response.ok) throw new Error('Could not check on the run');
  return response.json();
}

function pause(ms: number) {
  return new Promise<void>(resolve => setTimeout(resolve, ms));
}

// Follows a run that is going on the server until it ends. A dropped connection is retried,
// so a sleeping laptop or a wobbly network does not lose the reply.
export async function resumeChat(agentId: string, pollMs = POLL_MS): Promise<ChatReply> {
  let lastContact = Date.now();

  for (;;) {
    let job: JobState;

    try {
      job = await getJob(agentId);
      lastContact = Date.now();
    } catch {
      if (Date.now() - lastContact > GIVE_UP_MS) {
        throw new Error('Lost contact with the server. The run may still be going, so reload the page to check.');
      }
      await pause(pollMs);
      continue;
    }

    if (job.status === 'running') {
      await pause(pollMs);
      continue;
    }

    if (job.status === 'done') {
      const { result } = job;
      return { text: result.response, image: result.image, conversationId: result.conversation_id, ...(result.log ? { log: result.log } : {}), ...(result.workflow ? { workflow: result.workflow } : {}), ...(result.team?.length ? { team: result.team } : {}) };
    }

    if (job.status === 'failed') throw new Error(job.error);

    throw new Error('The server restarted, so the run was interrupted.');
  }
}
