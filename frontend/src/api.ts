import { resumeChat } from './background';
export { getJob, resumeChat } from './background';

export type Gender = 'female' | 'male' | 'non-binary';

export type Model = { id: string; provider: string; kind: string; capabilities: string[]; reasoning?: string[] };

export type ToolInfo = { name: string; description: string; requires: string };

export type Agent = {
  id: string;
  name: string;
  description: string;
  gender: Gender;
  model_id: string;
  voice_id: string | null;
  headshot: string;
  system_prompt: string;
  tools: string[];
  autonomous?: boolean;
  reasoning?: string | null;
};

export type NewAgent = Omit<Agent, 'id' | 'tools'> & { tools?: string[] };

export type HeadshotRequest =
  | { mode: 'random'; name: string; description: string; gender: Gender }
  | { mode: 'prompt'; prompt: string; gender?: Gender };

export function mediaUrl(path: string): string {
  return path.startsWith('/media/') ? `/api${path}` : path;
}

async function readError(response: Response, fallback: string): Promise<Error> {
  const data = await response.json().catch(() => null);
  if (typeof data?.detail === 'string') return new Error(data.detail);
  if (Array.isArray(data?.detail) && data.detail.some((item: { type?: string }) => item.type === 'string_too_long')) {
    return new Error('That message is too long to send.');
  }
  return new Error(fallback);
}

export async function getHealth(): Promise<{ status: string }> {
  const response = await fetch('/api/health');
  if (!response.ok) throw new Error('API unavailable');
  return response.json();
}

export type ChatSummary = { id: string; title: string; updated_at: string };

export type SavedMessage = {
  id?: number;
  role: 'user' | 'assistant';
  content: string;
  image: string | null;
  images: string[];
  created_at?: string | null;
  feedback?: 'up' | 'down' | null;
};

export async function getChat(
  message: string,
  agentId: string,
  conversationId: string | null,
  images: string[] = [],
): Promise<{ text: string; image: string | null; conversationId: string; log?: WorkLog | null }> {
  const response = await fetch('/api/chat/start', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      message,
      agent_id: agentId,
      conversation_id: conversationId ?? undefined,
      images: images.length ? images : undefined,
    }),
  });
  if (!response.ok) throw await readError(response, 'Chat request failed');
  // The run carries on at the server whatever happens to this page, so follow it from here
  return resumeChat(agentId);
}

export async function getConversations(agentId: string): Promise<ChatSummary[]> {
  const response = await fetch(`/api/agents/${agentId}/conversations`);
  if (!response.ok) throw new Error('Could not load chats');
  return response.json();
}

export async function getConversation(id: string): Promise<{ id: string; title: string; messages: SavedMessage[] }> {
  const response = await fetch(`/api/conversations/${id}`);
  if (!response.ok) throw new Error('Could not open that chat');
  return response.json();
}

export async function setMessageFeedback(id: number, value: 'up' | 'down' | null): Promise<void> {
  const response = await fetch(`/api/messages/${id}/feedback`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ value }),
  });
  if (!response.ok) throw new Error('Could not save that rating');
}

export async function deleteConversation(id: string): Promise<void> {
  const response = await fetch(`/api/conversations/${id}`, { method: 'DELETE' });
  if (!response.ok) throw new Error('Could not delete that chat');
}

export type Approval = { id: string; tool: string; can_remember?: boolean; arguments: Record<string, string | number | boolean> };

export async function getApprovals(agentId: string): Promise<Approval[]> {
  const response = await fetch(`/api/agents/${agentId}/approvals`);
  if (!response.ok) throw new Error('Could not check for approvals');
  return response.json();
}

export async function decideApproval(id: string, approved: boolean, remember = false): Promise<void> {
  const response = await fetch(`/api/approvals/${id}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ approved, remember }),
  });
  if (!response.ok) throw new Error('That request is no longer waiting');
}

export type WorkEvent =
  | { kind: 'say'; text: string }
  | {
      kind: 'tool';
      tool: string;
      detail: string | null;
      status: 'running' | 'ok' | 'failed';
      note: string | null;
      seconds: number | null;
    };

export type WorkLog = { seconds: number; steps: number; events: WorkEvent[] };

export type Activity = { steps: number; tool: string | null; detail: string | null; seconds: number; events?: WorkEvent[]; running?: boolean };

export async function getActivity(agentId: string): Promise<Activity> {
  const response = await fetch(`/api/agents/${agentId}/activity`);
  if (!response.ok) throw new Error('Could not check what the agent is doing');
  return response.json();
}

export async function stopRun(agentId: string): Promise<void> {
  const response = await fetch(`/api/agents/${agentId}/stop`, { method: 'POST' });
  if (!response.ok) throw new Error('Nothing is running');
}

export type PausedRun = { id: string; goal: string; status: string; reason: string | null; conversationId: string | null };

export async function getPausedRuns(agentId: string): Promise<PausedRun[]> {
  const response = await fetch(`/api/agents/${agentId}/paused`);
  if (!response.ok) throw new Error('Could not load paused runs');
  const runs: { id: string; goal: string; status: string; reason: string | null; conversation_id: string | null }[] = await response.json();
  return runs.map(run => ({ id: run.id, goal: run.goal, status: run.status, reason: run.reason, conversationId: run.conversation_id }));
}

export type RunSummary = { id: string; goal: string; status: string; updated_at: string };
export type RunStep = { step: number; role: 'user' | 'assistant' | 'tool'; text: string; tools: string[] };

export async function getAgentRuns(agentId: string): Promise<RunSummary[]> {
  const response = await fetch(`/api/agents/${agentId}/runs`);
  if (!response.ok) throw new Error('Could not load runs');
  return response.json();
}

export async function getRunSteps(runId: string): Promise<RunStep[]> {
  const response = await fetch(`/api/runs/${runId}/steps`);
  if (!response.ok) throw new Error('Could not load the steps');
  return response.json();
}

export type ForkOptions = { from_step: number; agent_id: string; instruction: string; restore_files: boolean };

export async function forkRun(
  runId: string,
  options: ForkOptions,
): Promise<{ run: string; agent_id: string; from_step: number; steps_kept: number; files: string | null }> {
  const response = await fetch(`/api/runs/${runId}/fork`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(options),
  });
  if (!response.ok) throw await readError(response, 'Could not create the branch');
  return response.json();
}

export async function resumeRun(runId: string, agentId: string) {
  const response = await fetch(`/api/runs/${runId}/resume`, { method: 'POST' });
  if (!response.ok) throw await readError(response, 'Could not resume that run');
  // Like a new chat, the run carries on at the server, so follow it from here
  return resumeChat(agentId);
}

export async function discardRun(runId: string): Promise<void> {
  const response = await fetch(`/api/runs/${runId}/discard`, { method: 'POST' });
  if (!response.ok) throw new Error('Could not discard that run');
}

export type Note = { id: number; text: string; source: 'agent' | 'user'; created_at: string };

export async function getNotes(agentId: string): Promise<Note[]> {
  const response = await fetch(`/api/agents/${agentId}/notes`);
  if (!response.ok) throw new Error('Could not load notes');
  return response.json();
}

export async function addNote(agentId: string, text: string): Promise<Note> {
  const response = await fetch(`/api/agents/${agentId}/notes`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ text }),
  });
  if (!response.ok) throw await readError(response, 'Could not add that note');
  return response.json();
}

export async function updateNote(id: number, text: string): Promise<Note> {
  const response = await fetch(`/api/notes/${id}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ text }),
  });
  if (!response.ok) throw await readError(response, 'Could not save that note');
  return response.json();
}

export async function deleteNote(id: number): Promise<void> {
  const response = await fetch(`/api/notes/${id}`, { method: 'DELETE' });
  if (!response.ok) throw new Error('Could not delete that note');
}

export type Permissions = { change_model: boolean };

export async function getPermissions(): Promise<Permissions> {
  const response = await fetch('/api/permissions');
  if (!response.ok) throw new Error('Could not load permissions');
  return response.json();
}

export async function setAgentModel(id: string, modelId: string): Promise<Agent> {
  const response = await fetch(`/api/agents/${id}/model`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ model_id: modelId }),
  });
  if (!response.ok) throw await readError(response, 'Could not change the model');
  return response.json();
}

export async function setAgentReasoning(id: string, level: string | null): Promise<Agent> {
  const response = await fetch(`/api/agents/${id}/reasoning`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ level }),
  });
  if (!response.ok) throw await readError(response, 'Could not change the reasoning level');
  return response.json();
}

export async function getModels(kind?: string): Promise<Model[]> {
  const query = kind ? `?kind=${kind}` : '';
  const response = await fetch(`/api/models${query}`);
  if (!response.ok) throw new Error('Could not load models');
  return response.json();
}

export async function getTools(): Promise<ToolInfo[]> {
  const response = await fetch('/api/tools');
  if (!response.ok) throw new Error('Could not load tools');
  return response.json();
}

export async function getAgents(): Promise<Agent[]> {
  const response = await fetch('/api/agents');
  if (!response.ok) throw new Error('Could not load agents');
  return response.json();
}

export async function createAgent(agent: NewAgent): Promise<Agent> {
  const response = await fetch('/api/agents', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(agent),
  });
  if (!response.ok) throw await readError(response, 'Could not create agent');
  return response.json();
}

export async function updateAgent(id: string, agent: NewAgent): Promise<Agent> {
  const response = await fetch(`/api/agents/${id}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(agent),
  });
  if (!response.ok) throw await readError(response, 'Could not save agent');
  return response.json();
}

export async function deleteAgent(id: string): Promise<void> {
  const response = await fetch(`/api/agents/${id}`, { method: 'DELETE' });
  if (!response.ok) throw new Error('Could not delete agent');
}

export async function generateHeadshot(request: HeadshotRequest): Promise<{ url: string }> {
  const response = await fetch('/api/headshots', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(request),
  });
  if (!response.ok) throw await readError(response, 'Could not generate headshot');
  return response.json();
}