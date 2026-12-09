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

export async function getChat(
  message: string,
  history: { role: string; content: string }[],
  agentId?: string,
): Promise<{ text: string; image: string | null }> {
  const response = await fetch('/api/chat', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ message: message, history: history, agent_id: agentId }),
  });
  if (!response.ok) throw await readError(response, 'Chat request failed');
  const data = await response.json();
  return { text: data.response, image: data.image };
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