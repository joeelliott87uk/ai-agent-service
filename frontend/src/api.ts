export type Gender = 'female' | 'male' | 'non-binary';

export type Model = { id: string; provider: string; kind: string; capabilities: string[] };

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

export type SavedMessage = { role: 'user' | 'assistant'; content: string; image: string | null; images: string[] };

export async function getChat(
  message: string,
  agentId: string,
  conversationId: string | null,
  images: string[] = [],
): Promise<{ text: string; image: string | null; conversationId: string; log?: WorkLog | null }> {
  const response = await fetch('/api/chat', {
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
  const data = await response.json();
  return { text: data.response, image: data.image, conversationId: data.conversation_id, ...(data.log ? { log: data.log } : {}) };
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

export async function deleteConversation(id: string): Promise<void> {
  const response = await fetch(`/api/conversations/${id}`, { method: 'DELETE' });
  if (!response.ok) throw new Error('Could not delete that chat');
}

export type Approval = { id: string; tool: string; arguments: Record<string, string | number | boolean> };

export async function getApprovals(agentId: string): Promise<Approval[]> {
  const response = await fetch(`/api/agents/${agentId}/approvals`);
  if (!response.ok) throw new Error('Could not check for approvals');
  return response.json();
}

export async function decideApproval(id: string, approved: boolean): Promise<void> {
  const response = await fetch(`/api/approvals/${id}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ approved }),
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