import { resumeChat } from './background';
export { getJob, resumeChat } from './background';

export type Gender = 'female' | 'male' | 'non-binary';

export type Model = { id: string; provider: string; kind: string; capabilities: string[]; reasoning?: string[]; adult?: boolean };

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
  adult?: boolean;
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

// A structure the user wrote for an agent to follow: phases done in order, each with an optional gate before the next
export type Gate = 'none' | 'approval' | 'command';
export type Phase = { name: string; instructions: string; gate: Gate; command: string | null };
export type Workflow = {
  id: string; name: string; description: string; scope: string | null; phases: Phase[];
  max_changed_lines?: number | null;  // the most lines a job may add and remove, or null for no limit
  updated_at?: string;
};
export type NewWorkflow = Omit<Workflow, 'id' | 'updated_at'>;

// One part of a job a team is doing, as it stands on the task board
// One helper on the board: who it is, what it was asked to do, how it stands, and its report once it has one
export type Helper = { name: string; role: string; task: string; model: string; reasoning: string | null; state: 'working' | 'finished' | 'stopped' | 'failed'; steps: number; doing: string | null; detail: string | null; report: string | null; dollars: number; files: string[]; background: boolean; seconds: number };

export type TeamPart = { name: string; status: 'building' | 'checking' | 'merged' | 'failed' | 'conflict' | 'interrupted' | 'blocked'; files: string[]; model: string; note: string; dollars: number };

// The limits on agents delegating to helpers and leading teams. Every one is a setting, changed here and never in code
export type SwarmSettings = {
  enabled: boolean; confirm: boolean; max_helpers: number; max_depth: number; helper_budget_dollars: number; helper_steps: number;
  team_enabled: boolean; max_parts: number; check_rounds: number; builders_at_once: number;
  job_budget_dollars: number; spend_check_dollars: number; helper_own_workspace: boolean; checker_model: string;
  images_without_asking: number; image_model: string;
};

export async function getSwarmSettings(): Promise<SwarmSettings> {
  const response = await fetch('/api/settings/swarm');
  if (!response.ok) throw new Error('Could not load the settings');
  return response.json();
}

export async function saveSwarmSettings(settings: SwarmSettings): Promise<SwarmSettings> {
  const response = await fetch('/api/settings/swarm', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(settings),
  });
  if (!response.ok) throw await readError(response, 'Could not save the settings');
  return response.json();
}

// A real folder on this computer that an agent is trusted to work in. Removing one only ends the trust
export type TrustedFolder = { id: string; path: string; name: string; in_use: boolean; missing: boolean; project_id?: string | null };
export type FolderList = { folders: TrustedFolder[]; max_folders: number };
export type FolderBrowse = { path: string; name: string; parent: string | null; folders: { name: string; path: string }[]; roots: { name: string; path: string }[] };

export async function getFolders(agentId: string): Promise<FolderList> {
  const response = await fetch(`/api/agents/${agentId}/folders`);
  if (!response.ok) throw new Error('Could not load the folders');
  return response.json();
}

export async function browseFolders(path: string): Promise<FolderBrowse> {
  const response = await fetch(`/api/folders/browse?path=${encodeURIComponent(path)}`);
  if (!response.ok) throw await readError(response, 'Could not open that folder');
  return response.json();
}

// Only ever called after the person has answered yes to "do you trust this folder?"
export async function trustFolder(agentId: string, path: string): Promise<FolderList> {
  const response = await fetch(`/api/agents/${agentId}/folders`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ path, trusted: true }),
  });
  if (!response.ok) throw await readError(response, 'Could not add that folder');
  return response.json();
}

export async function putFolderInUse(agentId: string, folderId: string | null): Promise<FolderList> {
  const response = await fetch(`/api/agents/${agentId}/folders/use`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ folder_id: folderId }),
  });
  if (!response.ok) throw await readError(response, 'Could not change the folder');
  return response.json();
}

export async function forgetFolder(agentId: string, folderId: string): Promise<FolderList> {
  const response = await fetch(`/api/agents/${agentId}/folders/${folderId}`, { method: 'DELETE' });
  if (!response.ok) throw await readError(response, 'Could not remove that folder');
  return response.json();
}

// A folder of the owner's that is open to work in. Any of their agents can be let into it, and what is locked in it
// agents can read and never change. Closing one never touches the folder
export type Project = {
  id: string;
  name: string;
  path: string;
  missing: boolean;
  locked: { path: string; missing: boolean }[];
  agents: { id: string; in_use: boolean }[];
  opened_at: string;
};

export async function getProjects(): Promise<Project[]> {
  const response = await fetch('/api/projects');
  if (!response.ok) throw new Error('Could not load the projects');
  return response.json();
}

export async function openProject(path: string): Promise<Project> {
  const response = await fetch('/api/projects', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ path }),
  });
  if (!response.ok) throw await readError(response, 'Could not open that folder');
  return response.json();
}

export async function closeProject(id: string): Promise<void> {
  const response = await fetch(`/api/projects/${id}`, { method: 'DELETE' });
  if (!response.ok) throw await readError(response, 'Could not close the project');
}

// inside true lets the agent into the project and puts it to work there. false takes it out again
export async function setProjectAgent(id: string, agentId: string, inside: boolean): Promise<Project> {
  const response = await fetch(`/api/projects/${id}/agents/${agentId}`, { method: inside ? 'PUT' : 'DELETE' });
  if (!response.ok) throw await readError(response, inside ? 'Could not let the agent in' : 'Could not take the agent out');
  return response.json();
}

// One folder of a project: what is in it, and for each entry the lock that covers it, if one does
export type ProjectEntry = { name: string; path: string; kind: 'folder' | 'file'; size: number | null; locked_by: string | null };
export type ProjectFolder = { path: string; entries: ProjectEntry[]; more: boolean };

export async function getProjectFiles(id: string, path: string): Promise<ProjectFolder> {
  const response = await fetch(`/api/projects/${id}/files?path=${encodeURIComponent(path)}`);
  if (!response.ok) throw await readError(response, 'Could not open that folder');
  return response.json();
}

// A text file of a project as the editor holds it. version is what the file looked like on disk when it was read:
// a save hands it back, and is refused if the file has changed since
export type ProjectFile = { path: string; name: string; content: string; version: string; bom: boolean; locked_by: string | null };
export type SavedFile = { path: string; name: string; version: string; locked_by: string | null };

// The file was changed on disk after it was opened, so it was not saved over
export class FileChanged extends Error {}

export async function getProjectFile(id: string, path: string): Promise<ProjectFile> {
  const response = await fetch(`/api/projects/${id}/file?path=${encodeURIComponent(path)}`);
  if (!response.ok) throw await readError(response, 'Could not open that file');
  return response.json();
}

// version null saves over whatever is on disk. create makes a new file, and never replaces one
export async function saveProjectFile(id: string, file: { path: string; content: string; version: string | null; bom?: boolean; create?: boolean }): Promise<SavedFile> {
  const response = await fetch(`/api/projects/${id}/file`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(file),
  });
  if (response.status === 409) throw new FileChanged((await readError(response, 'The file was changed on disk after you opened it.')).message);
  if (!response.ok) throw await readError(response, 'Could not save the file');
  return response.json();
}

export async function findProjectFiles(id: string, query: string): Promise<{ files: string[]; more: boolean }> {
  const response = await fetch(`/api/projects/${id}/find?query=${encodeURIComponent(query)}`);
  if (!response.ok) throw await readError(response, 'Could not search the project');
  return response.json();
}

async function projectPost<T>(id: string, what: string, body: object, fallback: string): Promise<T> {
  const response = await fetch(`/api/projects/${id}/${what}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!response.ok) throw await readError(response, fallback);
  return response.json();
}

export function makeProjectFolder(id: string, path: string) {
  return projectPost<{ path: string; name: string }>(id, 'folder', { path }, 'Could not make that folder');
}

// Renames or moves something inside the project. Locks move with it, so the project comes back as it now stands
export function moveInProject(id: string, source: string, target: string) {
  return projectPost<{ from: string; to: string; kind: 'folder' | 'file'; project: Project }>(id, 'move', { source, target }, 'Could not move that');
}

// What is deleted is kept for a week. The id that comes back puts it where it was
export function deleteFromProject(id: string, path: string) {
  return projectPost<{ id: string; path: string }>(id, 'delete', { path }, 'Could not delete that');
}

export function restoreToProject(id: string, deleted: string) {
  return projectPost<{ path: string; kind: 'folder' | 'file' }>(id, 'restore', { id: deleted }, 'Could not put that back');
}

// How the owner likes the editor. The same in every window
// assist_model is the model that suggests and rewrites in the editor, from any provider; with none chosen neither is
// offered. suggest turns on suggestions while typing, each of which is a paid question to that model
export type CodeSettings = { theme: string; font_size: number; tab_size: number; word_wrap: boolean; minimap: boolean; autosave: boolean; type_checking: string; assist_model: string; suggest: boolean; format_on_save: boolean };  // format_on_save formats a file with its language's formatter when it is saved with Ctrl+S
export const CODE_DEFAULTS: CodeSettings = { theme: 'vs', font_size: 13, tab_size: 4, word_wrap: false, minimap: true, autosave: false, type_checking: 'off', assist_model: '', suggest: false, format_on_save: false };

// What the chosen model would write next at the cursor. Empty when it has nothing to add
export async function suggestCode(projectId: string, path: string, before: string, after: string, signal?: AbortSignal): Promise<string> {
  const response = await fetch(`/api/projects/${projectId}/suggest`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ path, before: before.slice(-20_000), after: after.slice(0, 5_000) }),
    signal,
  });
  if (!response.ok) throw await readError(response, 'Could not get a suggestion');
  return (await response.json()).text;
}

// The selected text rewritten by the chosen model as asked
export async function rewriteCode(projectId: string, path: string, before: string, selected: string, after: string, instruction: string): Promise<string> {
  const response = await fetch(`/api/projects/${projectId}/rewrite`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ path, before: before.slice(-20_000), selected, after: after.slice(0, 5_000), instruction }),
  });
  if (!response.ok) throw await readError(response, 'Could not rewrite that');
  return (await response.json()).text;
}

export async function getCodeSettings(): Promise<CodeSettings> {
  const response = await fetch('/api/settings/code');
  if (!response.ok) throw new Error('Could not load the editor settings');
  return response.json();
}

export async function saveCodeSettings(settings: CodeSettings): Promise<CodeSettings> {
  const response = await fetch('/api/settings/code', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(settings),
  });
  if (!response.ok) throw await readError(response, 'Could not save the editor settings');
  return response.json();
}

// The whole list of what is locked, replacing the one before
export async function setProjectLocks(id: string, paths: string[]): Promise<Project> {
  const response = await fetch(`/api/projects/${id}/locks`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ paths }),
  });
  if (!response.ok) throw await readError(response, 'Could not change what is locked');
  return response.json();
}

// Where a run has got to in its workflow
export type WorkflowState = { name: string; phase: number; phases: number; finished: boolean; current: string | null; names?: string[] };

export async function getWorkflows(): Promise<Workflow[]> {
  const response = await fetch('/api/workflows');
  if (!response.ok) throw new Error('Could not load workflows');
  return response.json();
}

export async function saveWorkflow(workflow: NewWorkflow, id?: string): Promise<Workflow> {
  const response = await fetch(id ? `/api/workflows/${id}` : '/api/workflows', {
    method: id ? 'PUT' : 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(workflow),
  });
  if (!response.ok) throw await readError(response, 'Could not save the workflow');
  return response.json();
}

export async function deleteWorkflow(id: string): Promise<void> {
  const response = await fetch(`/api/workflows/${id}`, { method: 'DELETE' });
  if (!response.ok) throw new Error('Could not delete the workflow');
}

// What the owner has in front of them in Code: the file, the line the cursor is on, the lines selected if any, and
// whether what they see has not been saved yet
// One thing the user points at with a message in Code: a file, a folder, lines they selected, the end of what a
// terminal printed, or their own changes that are not committed. label is how it reads on its chip
export type Pointed = {
  kind: 'file' | 'folder' | 'selection' | 'terminal' | 'changes';
  label: string;
  path?: string;
  first?: number;
  last?: number;
  text?: string;
  terminal?: string;
};

export type LookingAt = { path: string; line: number; selected: [number, number] | null; unsaved: boolean };

export async function getChat(
  message: string,
  agentId: string,
  conversationId: string | null,
  images: string[] = [],
  workflowId: string | null = null,
  maxChangedLines: number | null = null,
  documents: { name: string; data: string }[] = [],
  budget: number | null = null,  // the most this job may spend, in dollars. null for the amount in the settings
  lookingAt: LookingAt | null = null,  // the file open in Code as this is sent, and where in it
  context: Pointed[] = [],  // what the user points at with this message
  planFirst = false,  // the agent must have a workflow approved before it changes anything
): Promise<{ text: string; image: string | null; conversationId: string; log?: WorkLog | null; workflow?: WorkflowState | null; team?: TeamPart[]; helpers?: Helper[] }> {
  const response = await fetch('/api/chat/start', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      message,
      agent_id: agentId,
      conversation_id: conversationId ?? undefined,
      images: images.length ? images : undefined,
      documents: documents.length ? documents : undefined,
      budget_dollars: budget ?? undefined,
      workflow_id: workflowId ?? undefined,
      max_changed_lines: maxChangedLines ?? undefined,
      looking_at: lookingAt ?? undefined,
      plan_first: planFirst || undefined,
      context: context.length ? context.map(({ label: _label, ...item }) => item) : undefined,  // the label is only how it reads on the page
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

// worker is who is asking: the agent itself, or a helper or builder working for it
export type Approval = { id: string; tool: string; can_remember?: boolean; worker?: string | null; waiting_seconds?: number; arguments: Record<string, string | number | boolean | string[] | Record<string, string | number | boolean | string[] | null>[] | null> };

export async function getApprovals(agentId: string): Promise<Approval[]> {
  const response = await fetch(`/api/agents/${agentId}/approvals`);
  if (!response.ok) throw new Error('Could not check for approvals');
  return response.json();
}

// An outside coding tool that can be run in a project's terminal, such as Claude Code or Codex. asks_first says it checks
// with this app before it changes a file, so a locked file is refused before it is touched
// where is where it was found, said is where the owner said it is, install is the command that installs it when there
// is one, and own marks a tool the owner added themselves
// can_sign_in says its own sign-in can be started from here, and as_agent that it can be the model behind an agent
export type OutsideTool = { id: string; title: string; installed: boolean; asks_first: boolean; where?: string; said?: string; install?: string; own?: boolean; can_sign_in?: boolean; as_agent?: boolean; models?: string[]; takes_models?: boolean };  // models are the ones of its maker's the owner chose to pick between
export type ToolChoices = { tools: OutsideTool[]; paths: Record<string, string>; added: { title: string; line: string }[]; models?: Record<string, string[]> };

export async function getToolChoices(): Promise<ToolChoices> {
  const response = await fetch('/api/settings/coding-tools');
  if (!response.ok) throw new Error('Could not load the coding tools');
  return response.json();
}

export async function saveToolChoices(paths: Record<string, string>, added: { title: string; line: string }[], models?: Record<string, string[]>): Promise<ToolChoices> {
  const response = await fetch('/api/settings/coding-tools', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ paths, added, models }),
  });
  if (!response.ok) throw await readError(response, 'Could not save that');
  return response.json();
}

// Runs a tool's own sign-in in a terminal in the project
export async function signInOutside(projectId: string, tool: string): Promise<{ terminal: TerminalInfo }> {
  const response = await fetch(`/api/projects/${projectId}/outside/sign-in`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ tool }),
  });
  if (!response.ok) throw await readError(response, 'Could not start the sign-in');
  return response.json();
}

// Runs a tool's install command in a terminal in the project
export async function installOutside(projectId: string, tool: string): Promise<{ terminal: TerminalInfo }> {
  const response = await fetch(`/api/projects/${projectId}/outside/install`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ tool }),
  });
  if (!response.ok) throw await readError(response, 'Could not start the install');
  return response.json();
}

// A lock an outside tool ran into: the change was refused before it was made, or made and put back
export type OutsideFlag = { path: string; what: 'refused' | 'put back'; at: string };

// One tool running in the project now, in the terminal named, with what it is waiting for the owner to answer
export type Sitting = {
  id: string; tool: string; title: string; terminal: string; asks_first: boolean; approvals: Approval[]; flags: OutsideFlag[];
  plan: { name: string; phase: number; phases: { name: string; instructions: string; review: boolean }[] } | null;
};

export async function getOutside(projectId: string): Promise<{ tools: OutsideTool[]; sittings: Sitting[] }> {
  const response = await fetch(`/api/projects/${projectId}/outside`);
  if (!response.ok) throw new Error('Could not load the coding tools');
  return response.json();
}

export async function startOutside(projectId: string, tool: string): Promise<{ id: string; terminal: TerminalInfo }> {
  const response = await fetch(`/api/projects/${projectId}/outside`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ tool }),
  });
  if (!response.ok) throw await readError(response, 'Could not start that tool');
  return response.json();
}

// A change to one phase of a proposed workflow, made as it is approved. review is whether the job stops there for the user
export type PhaseEdit = { index: number; name?: string; instructions?: string; review?: boolean; remove?: boolean };

// more: why not, which the agent is told, or changes to a proposed workflow's phases, made as it is approved
export async function decideApproval(id: string, approved: boolean, remember = false, more: { reason?: string; edits?: PhaseEdit[] } = {}): Promise<void> {
  const response = await fetch(`/api/approvals/${id}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ approved, remember, reason: more.reason || undefined, edits: more.edits?.length ? more.edits : undefined }),
  });
  if (!response.ok) throw new Error('That request is no longer waiting');
}

export type WorkEvent =
  | { kind: 'told'; text: string }  // something the user said to the agent while it worked, once it has been given it
  | { kind: 'say'; text: string; worker?: string }  // worker: the helper that said or did it, when it was not the agent itself
  | {
      kind: 'tool';
      tool: string;
      detail: string | null;
      status: 'running' | 'ok' | 'failed' | 'exited';  // exited: the command ran and ended with an exit code other than 0
      note: string | null;
      seconds: number | null;
      worker?: string;
      files?: { made?: string; changed?: string; removed?: string };  // what a command left behind
    };

// What a run cost, with what it was expected to cost before it started. dollars is null when the model reported no token counts
export type RunCost = {
  dollars: number | null;
  estimate: number | null;
  high: number | null;
  basis: string | null;
  over: boolean;
  price_is_a_guess: boolean;
  extras?: Record<string, number>;  // what images and web searches cost. It is already part of dollars
};

export type WorkLog = { seconds: number; steps: number; events: WorkEvent[]; cost?: RunCost | null };

export type Estimate = { dollars: number; high: number; basis: string; runs: number; cap: number | null; price_is_a_guess: boolean };

export async function getEstimate(agentId: string): Promise<Estimate> {
  const response = await fetch(`/api/agents/${agentId}/estimate`);
  if (!response.ok) throw new Error('Could not estimate the cost');
  return response.json();
}

export type Suggestion = {
  pick: { model: string; reasoning: string | null; runs: number; passed: number; pass_rate: number; cost_per_finished: number | null } | null;
  confident: boolean;
  basis: string;
};

export async function getSuggestion(size: 'small' | 'medium' | 'large'): Promise<Suggestion> {
  const response = await fetch(`/api/bench/suggest?size=${size}`);
  if (!response.ok) throw new Error('Could not get a suggestion');
  return response.json();
}

// The currency costs are shown in and how many of it one dollar buys. Every figure from the server is in dollars
export type Currency = { code: string; rate: number };

let currency: Currency = { code: 'USD', rate: 1 };

export function setCurrency(next: Currency) {
  currency = next;
}

export async function getCurrency(): Promise<Currency> {
  const response = await fetch('/api/currency');
  if (!response.ok) throw new Error('Could not load the currency');
  return response.json();
}

function formatter(code: string, digits: number) {
  return new Intl.NumberFormat(undefined, {
    style: 'currency', currency: code, currencyDisplay: 'narrowSymbol', minimumFractionDigits: digits, maximumFractionDigits: digits,
  });
}

function format(amount: number, digits: number): string {
  try {
    return formatter(currency.code, digits).format(amount);
  } catch {
    return formatter('USD', digits).format(amount / (currency.rate || 1));  // a currency code the browser does not know
  }
}

// A cost in the user's currency, always to the penny, so a small job reads as $0.14 and never as a row of zeros
export function money(dollars: number): string {
  const amount = dollars * currency.rate;

  return amount > 0 && amount < 0.005 ? `<${format(0.01, 2)}` : format(amount, 2);
}

// A round figure such as a spending cap: $20 when it is whole, $15.36 when it is not
export function roundMoney(dollars: number): string {
  const amount = Math.round(dollars * currency.rate * 100) / 100;

  return format(amount, Number.isInteger(amount) ? 0 : 2);
}

// waiting is set while a failed model request waits to be tried again; asked is how many seconds the model has had the current request
export type Waiting = { reason: string; attempt: number; of: number; retry_in: number };

export type Activity = { steps: number; tool: string | null; detail: string | null; seconds: number; step_seconds?: number; waiting?: Waiting; asked?: number; events?: WorkEvent[]; running?: boolean; workflow?: WorkflowState; team?: TeamPart[]; helpers?: Helper[] };

export async function getActivity(agentId: string): Promise<Activity> {
  const response = await fetch(`/api/agents/${agentId}/activity`);
  if (!response.ok) throw new Error('Could not check what the agent is doing');
  return response.json();
}

// Tell a working agent something without stopping it. It reads it at its next step
export async function tellAgent(agentId: string, message: string): Promise<void> {
  const response = await fetch(`/api/agents/${agentId}/say`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ message }),
  });
  if (!response.ok) throw new Error((await response.json().catch(() => null))?.detail ?? 'Could not reach the agent');
}

export async function stopRun(agentId: string): Promise<void> {
  const response = await fetch(`/api/agents/${agentId}/stop`, { method: 'POST' });
  if (!response.ok) throw new Error('Nothing is running');
}

export type PausedRun = { id: string; goal: string; status: string; reason: string | null; conversationId: string | null; spent?: number | null };

export async function getPausedRuns(agentId: string): Promise<PausedRun[]> {
  const response = await fetch(`/api/agents/${agentId}/paused`);
  if (!response.ok) throw new Error('Could not load paused runs');
  const runs: { id: string; goal: string; status: string; reason: string | null; conversation_id: string | null; spent?: number | null }[] = await response.json();
  return runs.map(run => ({ id: run.id, goal: run.goal, status: run.status, reason: run.reason, conversationId: run.conversation_id, spent: run.spent ?? null }));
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

// A tool server the user has connected, such as their hosting company's. Its tools are offered to every agent
// url is set for a server at an address on the internet, and command for one that is a program on this computer.
// signed_in says whether the owner has signed in to a server at an address, and is null for a program.
// enabled false keeps it connected and offers none of its tools to agents
export type ToolServer = { name: string; command: string; secrets: string[]; url?: string | null; enabled?: boolean; signed_in?: boolean | null; key_at?: string | null; key_note?: string | null };  // key_note is what to know about making a key for it, such as what the key must allow

// A service known to run a tool server of its own, to connect with one press. connected_as is its name here once it is
export type CatalogEntry = { name: string; title: string; url: string; about: string; connected_as: string | null };

// How connecting a server at an address went: connected, with what it offers, or the address of the service's own sign-in page
// needs_key says the service has no sign-in an app can use, and wants a key made there; key_at is where to make one, when known
export type RemoteConnect = { name: string; connected: boolean; tools?: ServerTool[]; sign_in?: string; needs_key?: boolean; key_at?: string | null; key_note?: string | null };

export async function getToolCatalog(): Promise<CatalogEntry[]> {
  const response = await fetch('/api/mcp/catalog');
  if (!response.ok) throw new Error('Could not load the services');
  return response.json();
}

// Saves a server by its address and connects it in the same go. secret is the name of the secret that holds its key,
// for a service that is connected with a pasted key and not by signing in
export async function connectToolServer(url: string, name: string | null = null, secret: string | null = null, key: string | null = null): Promise<RemoteConnect> {
  const response = await fetch('/api/mcp/remote', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ url, name: name ?? undefined, secret: secret ?? undefined, key: key ?? undefined }),  // a pasted key is kept as a secret on the server and never sent back
  });
  if (!response.ok) throw await readError(response, 'Could not connect that server');
  return response.json();
}

export async function switchToolServer(name: string, enabled: boolean): Promise<ToolServer[]> {
  const response = await fetch(`/api/mcp/${encodeURIComponent(name)}/enabled`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ enabled }),
  });
  if (!response.ok) throw await readError(response, 'Could not change that server');
  return response.json();
}
export type ServerTool = { name: string; kind: 'read' | 'change' | 'destroy' };

export async function getToolServers(): Promise<ToolServer[]> {
  const response = await fetch('/api/mcp');
  if (!response.ok) throw new Error('Could not load the tool servers');
  return response.json();
}

export async function saveToolServer(name: string, command: string, secrets: string[]): Promise<ToolServer[]> {
  const response = await fetch(`/api/mcp/${encodeURIComponent(name)}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ command, secrets }),
  });
  if (!response.ok) throw await readError(response, 'Could not save the tool server');
  return response.json();
}

export async function checkToolServer(name: string): Promise<ServerTool[]> {
  const response = await fetch(`/api/mcp/${encodeURIComponent(name)}/check`, { method: 'POST' });
  if (!response.ok) throw await readError(response, 'The tool server is not working');
  return (await response.json()).tools;
}

export async function deleteToolServer(name: string): Promise<ToolServer[]> {
  const response = await fetch(`/api/mcp/${encodeURIComponent(name)}`, { method: 'DELETE' });
  if (!response.ok) throw await readError(response, 'Could not remove the tool server');
  return response.json();
}

// A secret the user entered for the apps their agents build. Only its name ever comes back: a value cannot be read again
export type SecretName = { name: string; updated_at: string };

export async function getSecrets(): Promise<SecretName[]> {
  const response = await fetch('/api/secrets');
  if (!response.ok) throw new Error('Could not load the secrets');
  return response.json();
}

export async function saveSecret(name: string, value: string): Promise<SecretName[]> {
  const response = await fetch(`/api/secrets/${encodeURIComponent(name)}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ value }),
  });
  if (!response.ok) throw await readError(response, 'Could not save the secret');
  return response.json();
}

export async function deleteSecret(name: string): Promise<SecretName[]> {
  const response = await fetch(`/api/secrets/${encodeURIComponent(name)}`, { method: 'DELETE' });
  if (!response.ok) throw await readError(response, 'Could not delete the secret');
  return response.json();
}

// The panel beside the chat: what the agent's browser saw lately, and the documents and checklists it wrote
export type PanelView = { tool: string; path: string; text: string; image: string; at: number };
export type PanelDoc = { id: string; title: string; kind: 'doc' | 'checklist'; content: string; items: { text: string; done: boolean }[]; updated_at: string; held?: boolean; yours?: boolean; shared?: boolean; from?: string };  // from: the agent a shared document was started by, when that is not this one

// What the user typed into a document: its title, its text and its lines
export type DocDraft = { title: string; content: string; items: { text: string; done: boolean }[] };
export type Panel = { views: PanelView[]; docs: PanelDoc[] };

// The user's own photographs and logo, given on the card that asks how many images a job may make
export async function givePictures(approvalId: string, files: { name: string; data: string }[]): Promise<string[]> {
  const response = await fetch(`/api/approvals/${approvalId}/pictures`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ files }),
  });
  if (!response.ok) throw new Error((await response.json().catch(() => null))?.detail ?? 'Could not add those pictures');
  return (await response.json()).saved;
}

export async function getPanel(agentId: string): Promise<Panel> {
  const response = await fetch(`/api/agents/${agentId}/panel`);
  if (!response.ok) throw new Error('Could not load the panel');
  return response.json();
}

export async function tickPanelLine(docId: string, index: number, done: boolean): Promise<PanelDoc> {
  const response = await fetch(`/api/panel/docs/${docId}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ index, done }),
  });
  if (!response.ok) throw await readError(response, 'Could not save that tick');
  return response.json();
}

// Saves what the user typed into a document, or starts a new one of theirs when there is no id
export async function savePanelDoc(agentId: string, docId: string | null, draft: DocDraft): Promise<PanelDoc> {
  const response = await fetch(docId ? `/api/panel/docs/${docId}` : `/api/agents/${agentId}/panel/docs`, {
    method: docId ? 'PUT' : 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(draft),
  });
  if (!response.ok) throw await readError(response, 'Could not save the document');
  return response.json();
}

// Opens a document to all of the user's agents, or closes it again
export async function sharePanelDoc(docId: string, shared: boolean): Promise<PanelDoc> {
  const response = await fetch(`/api/panel/docs/${docId}/share`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ shared }),
  });
  if (!response.ok) throw await readError(response, 'Could not change who can see the document');
  return response.json();
}

export async function deletePanelDoc(docId: string): Promise<void> {
  const response = await fetch(`/api/panel/docs/${docId}`, { method: 'DELETE' });
  if (!response.ok) throw await readError(response, 'Could not delete the document');
}

// The owner's own terminals in a project: real shells on this computer, which carry on while the page is away
// kept is one that ran a single command, such as a server: it stays, with what it printed, after that command has ended
export type TerminalInfo = { id: string; name: string; number: number; kept: boolean; ended: boolean };
export type TerminalList = { terminals: TerminalInfo[]; shells: string[] };

export async function getTerminals(projectId: string): Promise<TerminalList> {
  const response = await fetch(`/api/projects/${projectId}/terminals`);
  if (!response.ok) throw await readError(response, 'Could not load the terminals');
  return response.json();
}

// shell is one of the names getTerminals gave, or null for the first of them
export async function startTerminal(projectId: string, shell: string | null): Promise<TerminalInfo> {
  const response = await fetch(`/api/projects/${projectId}/terminals`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ shell }),
  });
  if (!response.ok) throw await readError(response, 'Could not start a terminal');
  return response.json();
}

export async function closeTerminal(projectId: string, id: string): Promise<void> {
  const response = await fetch(`/api/projects/${projectId}/terminals/${id}`, { method: 'DELETE' });
  if (!response.ok && response.status !== 404) throw await readError(response, 'Could not close the terminal');
}

// What in a project can be run as a server. needs is what it must have before it can start, each with the command that
// would put it right when there is one. light is the three of a traffic light
export type ServerNeed = { name: string; met: boolean; fix: string | null };
export type ProjectServer = {
  key: string;
  name: string;
  folder: string;
  command: string;
  own: boolean;  // added by hand, not found by its files
  needs: ServerNeed[];
  ready: boolean;
  light: 'green' | 'amber' | 'red';
  state: 'stopped' | 'running' | 'setting up' | 'ended';
  code: number | null;
  terminal: string | null;
  address: string | null;
  answers: boolean | null;  // whether anything answers at its address while it runs. null until it has said where it is
  proof: ServerProof | null;  // what was found the last time it was proved to start
};
// Whether a server started and answered when it was tried, and what it printed last if it did not
export type ServerProof = { answered: boolean; address: string | null; why: string | null };
export type OwnServer = { name: string; folder: string; command: string };

async function sendServers<T>(projectId: string, what: string, method: string, body: object, fallback: string): Promise<T> {
  const response = await fetch(`/api/projects/${projectId}/servers${what}`, { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  if (!response.ok) throw await readError(response, fallback);
  return (response.status === 204 ? undefined : await response.json()) as T;
}

export async function getServers(projectId: string): Promise<ProjectServer[]> {
  const response = await fetch(`/api/projects/${projectId}/servers`);
  if (!response.ok) throw await readError(response, 'Could not load the servers');
  return response.json();
}

// How an address on this computer answers: whether anything is there, with what, and whether it lets itself be shown inside another page
export type AddressAnswer = { answers: boolean; status: number | null; shows_inside: boolean };

export async function askAddress(projectId: string, address: string): Promise<AddressAnswer> {
  const response = await fetch(`/api/projects/${projectId}/servers/answering?address=${encodeURIComponent(address)}`);
  if (!response.ok) throw await readError(response, 'Could not look at that address');
  return response.json();
}

// Starts a server, or starts it again if it is running. Answers with the terminal it runs in
export const startServer = (projectId: string, key: string) => sendServers<TerminalInfo>(projectId, '/start', 'POST', { key }, 'Could not start the server');
// Starts each server that is not running, waits for it to answer, and stops it again
export const proveServers = (projectId: string) => sendServers<unknown>(projectId, '/prove', 'POST', {}, 'Could not check the servers');
export const stopServer = (projectId: string, key: string) => sendServers<void>(projectId, '/stop', 'POST', { key }, 'Could not stop the server');
export const fixServer = (projectId: string, key: string, need: string) => sendServers<TerminalInfo>(projectId, '/fix', 'POST', { key, need }, 'Could not run that');
export const setOwnServers = (projectId: string, servers: OwnServer[]) => sendServers<ProjectServer[]>(projectId, '/own', 'PUT', { servers }, 'Could not save your servers');

// What a new project can be started as. missing is the programs a stack needs that are not on this computer, and steps
// is what one of the owner's own runs. home is the folder new projects go in, when one is known
// packages is the kind of package a stack takes, listed is what it comes with and extra is what the owner adds to every
// new project of it. parts are the stacks a stack is made of
export type Stack = { name: string; about: string; own: boolean; steps: string[]; missing: string[]; packages: string | null; listed: string[]; extra: string[]; parts: string[] };
// A kind of package, and whether it is kept once for the whole computer: its installer is there. plain is what is used when not
export type PackageStore = { kind: string; title: string; installer: string; plain: string; shared: boolean };
export type Stacks = { home: string | null; store: PackageStore[]; stacks: Stack[] };

// The packages that go into every new project of one stack: the whole list
export async function setStackPackages(stack: string, packages: string[]): Promise<Stacks> {
  const response = await fetch('/api/stacks/extra', { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ stack, packages }) });
  if (!response.ok) throw await readError(response, 'Could not save those packages');
  return response.json();
}

// Installs the program that keeps one kind of package once for the whole computer
export async function sharePackages(kind: string): Promise<Stacks> {
  const response = await fetch(`/api/stacks/store/${encodeURIComponent(kind)}`, { method: 'POST' });
  if (!response.ok) throw await readError(response, 'Could not set that up');
  return response.json();
}

export async function getStacks(): Promise<Stacks> {
  const response = await fetch('/api/stacks');
  if (!response.ok) throw await readError(response, 'Could not load the stacks');
  return response.json();
}

// The owner's own stacks: the whole list, replacing the one before
export async function setOwnStacks(stacks: { name: string; steps: string[] }[]): Promise<Stacks> {
  const response = await fetch('/api/stacks/own', { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ stacks }) });
  if (!response.ok) throw await readError(response, 'Could not save your stacks');
  return response.json();
}

// Makes the folder, opens it as a project and starts setting it up
export async function newProject(name: string, stack: string, where: string, git: boolean): Promise<{ project: Project; terminal: TerminalInfo | null }> {
  const response = await fetch('/api/projects/new', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name, stack, where, git }) });
  if (!response.ok) throw await readError(response, 'Could not make the project');
  return response.json();
}

// One file a job touched, and how it stands now against how it was before the job
export type JobFile = {
  path: string;
  state: 'added' | 'changed' | 'deleted' | 'put back';
  added: number | null;  // lines. null for a file that is not text
  removed: number | null;
  text: boolean;
  accepted: boolean;
  changed_since: boolean;  // changed again after the job stopped, by the owner or a later job
  locked_by: string | null;
};

// A job an agent or an outside coding tool did in a project, with the files it changed. waiting is how many the owner has neither accepted nor put back
export type ProjectJob = {
  id: string;
  agent_id: string | null;  // none for a job an outside tool did
  agent: string;
  outside?: boolean;  // done by an outside coding tool, such as Claude Code, and not by one of this app's agents
  goal: string;
  status: string;
  working: boolean;
  started_at: string;
  files: JobFile[];
  waiting: number;
};

export type ChangedFile = { path: string; before: string | null; after: string | null; cannot_show: 'too large' | 'not text' | null; seen: string };  // seen names what the file held when it was read, and goes back with a block to be put back

// The lines of a file an agent changed that still wait for the owner. lines are runs of added or changed lines, first and
// last. removed_after are the lines after which the agent took something out
export type FileMarks = { job_id: string; agent: string; working: boolean; lines: [number, number][]; removed_after: number[] };

// One thing a job did. A tool step carries what it was given and what came back, whole
export type JobStep =
  | { kind: 'say'; seq: number; text: string }
  | {
      kind: 'tool'; seq: number; id: string; tool: string; detail: string | null; arguments: Record<string, unknown>;
      result: string | null; cut: boolean; status: 'running' | 'ok' | 'failed' | 'exited'; note: string | null;
    };

// One block of a changed file: its lines before the job and now, each first and last, with last 0 for none
export type Block = { was: [number, number]; now: [number, number] };

export async function getProjectJobs(id: string): Promise<ProjectJob[]> {
  const response = await fetch(`/api/projects/${id}/jobs`);
  if (!response.ok) throw await readError(response, 'Could not load what the agents changed');
  return response.json();
}

export async function getChangedFile(id: string, jobId: string, path: string): Promise<ChangedFile> {
  const response = await fetch(`/api/projects/${id}/jobs/${jobId}/file?path=${encodeURIComponent(path)}`);
  if (!response.ok) throw await readError(response, 'Could not show that change');
  return response.json();
}

async function reviewJob(id: string, jobId: string, what: 'accept' | 'reject' | 'undo', paths?: string[]): Promise<ProjectJob> {
  const response = await fetch(`/api/projects/${id}/jobs/${jobId}/${what}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: paths ? JSON.stringify({ paths }) : undefined,
  });
  if (!response.ok) throw await readError(response, 'That could not be done');

  const data = await response.json();

  return what === 'accept' ? data : data.job;
}

export async function getFileMarks(id: string, path: string): Promise<FileMarks | null> {
  const response = await fetch(`/api/projects/${id}/marks?path=${encodeURIComponent(path)}`);
  if (!response.ok) throw await readError(response, 'Could not load what the agents changed');
  return response.json();
}

export async function getJobSteps(id: string, jobId: string): Promise<JobStep[]> {
  const response = await fetch(`/api/projects/${id}/jobs/${jobId}/steps`);
  if (!response.ok) throw await readError(response, 'Could not load the steps of that job');
  return response.json();
}

// Puts one block of a changed file back as it was before the job. The rest of the file is left as it is
export async function rejectJobBlock(id: string, jobId: string, path: string, seen: string, block: Block): Promise<ProjectJob> {
  const response = await fetch(`/api/projects/${id}/jobs/${jobId}/reject-block`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ path, seen, was: block.was, now: block.now }),
  });
  if (!response.ok) throw await readError(response, 'Could not put that block back');
  return response.json();
}

// Accepting only notes that the owner has seen the files as they are. Nothing on disk changes
export const acceptJobFiles = (id: string, jobId: string, paths: string[]) => reviewJob(id, jobId, 'accept', paths);

// Puts the files back as they were before the job. The present is saved first, so it can be undone
export const rejectJobFiles = (id: string, jobId: string, paths: string[]) => reviewJob(id, jobId, 'reject', paths);

// Puts every file the job touched back as it was before the job
export const undoProjectJob = (id: string, jobId: string) => reviewJob(id, jobId, 'undo');

// A set of the project's tests, with how its last run ended and whether that run was on the files as they are now
export type ProjectTests = {
  key: string;
  name: string;
  folder: string;
  command: string;
  needs: ServerNeed[];
  ready: boolean;
  state: 'never' | 'running' | 'passed' | 'failed';
  code: number | null;
  terminal: string | null;
  covers_now: boolean;
};

export async function getProjectTests(id: string): Promise<ProjectTests[]> {
  const response = await fetch(`/api/projects/${id}/tests`);
  if (!response.ok) throw await readError(response, 'Could not load the tests');
  return response.json();
}

// Runs the project's tests, or one set of them, in terminals the owner can read
export async function runProjectTests(id: string, key: string | null = null): Promise<TerminalInfo[]> {
  const response = await fetch(`/api/projects/${id}/tests/run`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ key }) });
  if (!response.ok) throw await readError(response, 'Could not run the tests');
  return response.json();
}

// Trying a project's API. A request is kept as a file in the project; {{name}} in it is filled from an environment
export type ApiPair = { name: string; value: string; on: boolean };
export type ApiCheck = { kind: string; path: string; value: string };
export type ApiRequest = { method: string; url: string; query: ApiPair[]; headers: ApiPair[]; body: { kind: string; text: string }; checks: ApiCheck[] };
export type ApiValue = { value: string; private: boolean };  // a private one is shown as *** and kept out of git
export type ApiRequests = { requests: { path: string; collection: string; name: string; method: string; url: string }[]; environments: Record<string, Record<string, ApiValue>>; methods: string[]; checks: string[] };
export type ApiAnswer = {
  status: number; reason: string; ms: number; size: number; cut: boolean; kind: string; address: string; body: string; binary: boolean;
  headers: { name: string; value: string }[]; checks: (ApiCheck & { held: boolean; found: string })[];
};
export type ApiRoute = { server: string; method: string; path: string; about: string; request: ApiRequest };

async function requests<T>(id: string, what: string, method: string, body: unknown, fallback: string): Promise<T> {
  const response = await fetch(`/api/projects/${id}/requests${what}`, { method, headers: { 'Content-Type': 'application/json' }, body: body === undefined ? undefined : JSON.stringify(body) });
  if (!response.ok) throw await readError(response, fallback);
  return response.json();
}

export const getApiRequests = (id: string) => requests<ApiRequests>(id, '', 'GET', undefined, 'Could not load the requests');
export const readApiRequest = (id: string, path: string) => requests<ApiRequest>(id, '/read', 'POST', { path }, 'Could not open that request');
export const saveApiRequest = (id: string, path: string, request: ApiRequest) => requests<ApiRequests>(id, '', 'PUT', { path, request }, 'Could not save that request');
export const removeApiRequest = (id: string, path: string) => requests<ApiRequests>(id, '/remove', 'POST', { path }, 'Could not delete that request');
export const setApiEnvironments = (id: string, environments: Record<string, Record<string, ApiValue>>) => requests<ApiRequests>(id, '/environments', 'PUT', { environments }, 'Could not save those values');
export const sendApiRequest = (id: string, request: ApiRequest, environment: string | null) => requests<ApiAnswer>(id, '/send', 'POST', { request, environment }, 'Could not send that');
export type ApiRunResult = { path: string; method: string; status: number | null; ms: number | null; checks: number; failed: string[]; error: string };
// Sends every saved request, or one collection of them, and says how each went
export const runApiRequests = (id: string, collection: string | null, environment: string | null) => requests<ApiRunResult[]>(id, '/run', 'POST', { collection, environment }, 'Could not run those');
// Brings a Postman collection in as request files
export const importApiRequests = (id: string, text: string) => requests<ApiRequests & { made: number }>(id, '/import', 'POST', { text }, 'Could not bring that in');
export const getApiRoutes = (id: string) => requests<ApiRoute[]>(id, '/routes', 'GET', undefined, 'Could not look for routes');

// The debugger. A frame is one call on the stack where the program is stopped; mine says its file is in the project
export type DebugFrame = { id: number; name: string; path: string; line: number; mine: boolean };
export type DebugPoint = { line: number; condition?: string | null };
export type DebugState = {
  status: 'none' | 'starting' | 'running' | 'stopped' | 'ended'; files: string[];  // files is what a file's name can end in for it to be debugged
  name?: string; code?: number | null; reason?: string; text?: string; frames?: DebugFrame[];
  output?: { kind: 'out' | 'error'; text: string }[]; output_at?: number;  // what it printed since the place asked from, and the place to ask from next
  breakpoints?: Record<string, { line: number; verified: boolean; message: string }[]>;
  terminal?: string | null;  // the terminal tab the program runs in, where it prints and can be typed into
  servers?: { key: string; name: string }[];  // the project's servers that can be started under the debugger
};
export type DebugValue = { name: string; value: string; type: string; ref: number };  // ref is not 0 when it has parts to open

async function debugging<T>(id: string, what: string, body?: unknown): Promise<T> {
  const response = await fetch(`/api/projects/${id}/debug${what}`, body === undefined ? undefined : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  if (!response.ok) throw await readError(response, 'The debugger could not do that');
  return response.json();
}

export const getDebug = (id: string, since = 0) => debugging<DebugState>(id, `?since=${since}`);
export const startDebug = (id: string, what: { file: string } | { tests: string; test: string } | { server: string }, breakpoints: Record<string, DebugPoint[]>, onError: string) => debugging<DebugState>(id, '/start', { ...what, breakpoints, on_error: onError });
export const debugDo = (id: string, what: 'continue' | 'over' | 'into' | 'out' | 'pause' | 'stop') => debugging<DebugState>(id, '/do', { what });
export const setDebugBreakpoints = (id: string, path: string, breakpoints: DebugPoint[]) => debugging<DebugState>(id, '/breakpoints', { path, breakpoints });
export const getDebugScopes = (id: string, frame: number) => debugging<{ name: string; ref: number; expensive: boolean }[]>(id, `/scopes?frame=${frame}`);
export const getDebugValues = (id: string, ref: number, frame: number | null) => debugging<DebugValue[]>(id, `/variables?ref=${ref}${frame === null ? '' : `&frame=${frame}`}`);
export const debugEvaluate = (id: string, expression: string, frame: number | null, watch = false) => debugging<{ result: string; type: string; ref: number }>(id, '/evaluate', { expression, frame, watch });

// A database of the project. address has any password hidden; own says the owner connected it by hand
export type ProjectDatabase = { key: string; name: string; kind: string; address: string; own: boolean };
export type SavedQuery = { name: string; key: string; sql: string };
export type Databases = { databases: ProjectDatabase[]; queries: SavedQuery[]; kinds: string[] };
export type DbTable = { name: string; kind: 'table' | 'view'; columns: { name: string; type: string; key: boolean; nullable: boolean }[] };
export type DbCell = string | number | boolean | null;
export type DbRows = { columns: string[]; rows: DbCell[][]; total: number; keys: string[]; offset: number; limit: number };
export type DbAnswer = { columns: string[]; rows: DbCell[][]; cut: boolean; changed: number | null; seconds: number };
export type RowsAsk = { table: string; offset?: number; limit?: number; order?: string | null; descending?: boolean; column?: string | null; contains?: string | null };

// Thrown when the database would be changed and this was the first press: sending it again as meant does it
export class NeedsSure extends Error {}

async function database<T>(id: string, what: string, method: string, body: unknown, fallback: string): Promise<T> {
  const response = await fetch(`/api/projects/${id}/databases${what}`, { method, headers: { 'Content-Type': 'application/json' }, body: body === undefined ? undefined : JSON.stringify(body) });

  if (response.status === 409) throw new NeedsSure((await readError(response, fallback)).message);
  if (!response.ok) throw await readError(response, fallback);
  return response.json();
}

export const getDatabases = (id: string) => database<Databases>(id, '', 'GET', undefined, 'Could not load the databases');
// The databases the owner connected by hand: the whole list. A password of *** means the one already kept
export const setOwnDatabases = (id: string, connections: { name: string; url: string }[]) => database<Databases>(id, '/own', 'PUT', { connections }, 'Could not save that database');
export const setSavedQueries = (id: string, queries: SavedQuery[]) => database<Databases>(id, '/queries', 'PUT', { queries }, 'Could not save that query');
export const getDbTables = (id: string, key: string) => database<DbTable[]>(id, '/tables', 'POST', { key }, 'Could not open that database');
export const getDbRows = (id: string, key: string, ask: RowsAsk) => database<DbRows>(id, '/rows', 'POST', { key, ...ask }, 'Could not read that table');
// Runs one query. One that changes something throws NeedsSure until sure is set
export const runDbQuery = (id: string, key: string, sql: string, sure = false, limit?: number) => database<DbAnswer>(id, '/query', 'POST', { key, sql, sure, ...(limit ? { limit } : {}) }, 'Could not run that query');
// Adds one row. A column left out gets the table's own default
export const addDbRow = (id: string, key: string, table: string, values: Record<string, DbCell>) => database<{ changed: number }>(id, '/row/add', 'POST', { key, table, values, sure: true }, 'Could not add that row');
// Changes one row, named by its key, or deletes it when no values are given
export const changeDbRow = (id: string, key: string, table: string, where: Record<string, DbCell>, values: Record<string, DbCell> | null) => database<{ changed: number }>(id, '/row', 'POST', { key, table, where, ...(values ? { values } : {}), sure: true }, 'Could not change that row');

// A folder of the project that takes packages, the kind it takes and the ones it lists
export type PackagePlace = { folder: string; kind: string; title: string; listed: string[] };

export async function getPackagePlaces(id: string): Promise<PackagePlace[]> {
  const response = await fetch(`/api/projects/${id}/packages`);
  if (!response.ok) throw await readError(response, 'Could not load the packages');
  return response.json();
}

// Adds packages to a project that already exists, or updates the ones it has, in a terminal
export async function changePackages(id: string, place: { folder: string; kind: string }, packages: string[], update = false): Promise<TerminalInfo> {
  const response = await fetch(`/api/projects/${id}/packages`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ folder: place.folder, kind: place.kind, packages, update }) });
  if (!response.ok) throw await readError(response, 'Could not do that');
  return response.json();
}

// A command the project has to run: found by its files, or one of the owner's own
export type RunCommand = { key: string; name: string; folder: string; command: string; own: boolean };
// files is what a file's name can end in for it to be run by itself
export type Runs = { commands: RunCommand[]; files: string[] };

export async function getRuns(id: string): Promise<Runs> {
  const response = await fetch(`/api/projects/${id}/runs`);
  if (!response.ok) throw await readError(response, 'Could not load the commands');
  return response.json();
}

// The owner's own commands: the whole list, replacing the one before
export async function setOwnRuns(id: string, commands: { name: string; folder: string; command: string }[]): Promise<Runs> {
  const response = await fetch(`/api/projects/${id}/runs/own`, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ commands }) });
  if (!response.ok) throw await readError(response, 'Could not save your commands');
  return response.json();
}

export async function startRun(id: string, key: string): Promise<TerminalInfo> {
  const response = await fetch(`/api/projects/${id}/runs/start`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ key }) });
  if (!response.ok) throw await readError(response, 'Could not run that');
  return response.json();
}

// Runs one file of the project, by its kind
export async function runFile(id: string, path: string): Promise<TerminalInfo> {
  const response = await fetch(`/api/projects/${id}/runs/file`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ path }) });
  if (!response.ok) throw await readError(response, 'Could not run that file');
  return response.json();
}

// One test: where it starts, how it last ended, and for a failure why and the line it stopped on
export type TreeTest = { id: string; name: string; line: number | null; state: 'none' | 'passed' | 'failed' | 'skipped'; message: string; at: number | null; seconds: number | null };
// A set of tests, as one test runner in one folder sees them. found says its tests have been looked for, and covers_now
// that no file has changed since the results shown
export type TestSet = {
  key: string; runner: string; title: string; folder: string; needs: ServerNeed[]; ready: boolean; found: boolean; running: boolean; terminal: string | null; covers_now: boolean;
  counts: { passed: number; failed: number; skipped: number; none: number };
  errors: { file: string; message: string }[];
  files: { path: string; tests: TreeTest[] }[];
};

export async function getTestTree(id: string): Promise<TestSet[]> {
  const response = await fetch(`/api/projects/${id}/test-tree`);
  if (!response.ok) throw await readError(response, 'Could not load the tests');
  return response.json();
}

// Asks a set's runner which tests it has, without running them
export async function findTests(id: string, key: string): Promise<TestSet[]> {
  const response = await fetch(`/api/projects/${id}/test-tree/find`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ key }) });
  if (!response.ok) throw await readError(response, 'Could not look for the tests');
  return response.json();
}

// Runs a set of tests in a terminal: all of it, the tests or files named, or the ones that failed last time
export async function runTestTree(id: string, key: string, what: { tests?: string[]; files?: string[]; failed?: boolean } = {}): Promise<{ terminal: TerminalInfo; tests: TestSet[] }> {
  const response = await fetch(`/api/projects/${id}/test-tree/run`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ key, ...what }) });
  if (!response.ok) throw await readError(response, 'Could not run the tests');
  return response.json();
}

// A comment an agent left on lines of a file, when asked to review the owner's code
export type CodeNote = { id: string; path: string; line: number; end_line: number; text: string; author: string; created_at: string };

export async function getCodeNotes(id: string): Promise<CodeNote[]> {
  const response = await fetch(`/api/projects/${id}/comments`);
  if (!response.ok) throw await readError(response, 'Could not load the comments');
  return response.json();
}

export async function resolveCodeNote(id: string, noteId: string): Promise<void> {
  const response = await fetch(`/api/projects/${id}/comments/${noteId}/resolve`, { method: 'POST' });
  if (!response.ok) throw await readError(response, 'Could not resolve that comment');
}

// One thing a language server says is wrong with the code: where, how bad, and why. Lines and columns count from 1
export type Problem = { path: string; line: number; column: number; end_line: number; end_column: number; kind: 'error' | 'warning' | 'info' | 'hint'; message: string; source: string; code: string };

// A language this app can understand, with whether its server is on this computer and how it is installed
export type IntelLanguage = { id: string; title: string; endings: string[]; installed: boolean; running: boolean; install: string };

export async function getIntel(projectId: string): Promise<{ languages: IntelLanguage[]; problems: Problem[] }> {
  const response = await fetch(`/api/projects/${projectId}/intel`);
  if (!response.ok) throw new Error('Could not load the problems');
  return response.json();
}

// Tells the language servers what a file holds in the editor now, saved or not. Says which language it is, when one
// claims it, and whether that language's server is here
export async function showInIntel(projectId: string, path: string, text: string): Promise<{ language: string | null; installed: boolean; missing?: string[] }> {
  const response = await fetch(`/api/projects/${projectId}/intel/file`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ path, text }),
  });
  if (!response.ok) throw await readError(response, 'Could not check that file');
  return response.json();
}

export async function installLanguage(projectId: string, language: string): Promise<{ terminal: TerminalInfo }> {
  const response = await fetch(`/api/projects/${projectId}/intel/install`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ language }),
  });
  if (!response.ok) throw await readError(response, 'Could not start the install');
  return response.json();
}

// Asks the language servers something about a place in a file: what a name is, where it is defined, what could come
// next. The answer is the servers' own, with each file in it also named by its path in the project
export async function askIntel<T = unknown>(projectId: string, path: string, method: string, params: Record<string, unknown> = {}, signal?: AbortSignal): Promise<T | null> {
  try {
    const response = await fetch(`/api/projects/${projectId}/intel/ask`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path, method, params }),
      signal,
    });
    if (!response.ok) return null;
    return (await response.json()).result;
  } catch {
    return null;  // the editor moved on and dropped the question, or the server could not be reached: no answer either way
  }
}

// Makes changes a server worked out, such as a rename, to files on disk
export async function applyIntel(projectId: string, files: { path: string; edits: unknown[] }[]): Promise<string[]> {
  const response = await fetch(`/api/projects/${projectId}/intel/apply`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ files }),
  });
  if (!response.ok) throw await readError(response, 'Could not make that change');
  return (await response.json()).changed;
}

// Whether the owner is signed in to GitHub in this app. installed says GitHub's own program is on this computer, which
// the sign-in is done through, and install is the command that puts it there
export type GitHubStatus = { host: string; title: string; installed: boolean; signed_in: boolean; login: string; install: string };

// Where a project lives on GitHub, when it does
export type ProjectRemote = { is_repository: boolean; remote: string; name: string; address?: string; private?: boolean; kept_out?: string[]; not_sent?: number };  // not_sent counts changed files that were not committed, and so were not sent
export type Repository = { name: string; private: boolean; about: string; updated: string; address: string };

export async function getGitHub(fresh = false): Promise<GitHubStatus> {
  const response = await fetch(`/api/github${fresh ? '?fresh=true' : ''}`);
  if (!response.ok) throw new Error('Could not check the GitHub sign-in');
  return response.json();
}

// Begins GitHub's own sign-in: the short code to approve on GitHub, and where
export async function signInGitHub(): Promise<{ code: string; address: string }> {
  const response = await fetch('/api/github/sign-in', { method: 'POST' });
  if (!response.ok) throw await readError(response, 'Could not start the sign-in');
  return response.json();
}

export async function signOutGitHub(): Promise<GitHubStatus> {
  const response = await fetch('/api/github/sign-out', { method: 'POST' });
  if (!response.ok) throw await readError(response, 'Could not sign out');
  return response.json();
}

export async function getRepositories(): Promise<Repository[]> {
  const response = await fetch('/api/github/repositories');
  if (!response.ok) throw await readError(response, 'Could not list your repositories');
  return response.json();
}

export async function getProjectRemote(projectId: string): Promise<ProjectRemote> {
  const response = await fetch(`/api/projects/${projectId}/github`);
  if (!response.ok) throw new Error('Could not check where the project is');
  return response.json();
}

// Puts a project on GitHub as a new repository, private unless asked otherwise
export async function publishProject(projectId: string, name: string, isPrivate = true): Promise<ProjectRemote> {
  const response = await fetch(`/api/projects/${projectId}/github`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name, private: isPrivate }),
  });
  if (!response.ok) throw await readError(response, 'Could not put the project on GitHub');
  return response.json();
}

// Brings a repository down into a folder of its own under `where`, and opens it as a project
export async function cloneRepository(repo: string, where: string): Promise<{ id: string; name: string; path: string }> {
  const response = await fetch('/api/github/clone', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ repo, where }),
  });
  if (!response.ok) throw await readError(response, 'Could not bring that repository down');
  return response.json();
}

// ---- git for a project, and searching it ----

export type GitFile = { path: string; state: string };

// Where a project stands in git. staged is what is ready to commit, changed is what is not, conflicts are files two
// people changed in the same place, and merging says a merge is waiting to be finished
export type GitState = {
  is_repository: boolean; branch?: string; upstream?: string; ahead?: number; behind?: number; has_remote?: boolean; default_branch?: string;
  staged?: GitFile[]; changed?: GitFile[]; conflicts?: GitFile[]; merging?: boolean;
};
export type GitBranch = { name: string; current: boolean; remote: boolean; when: string; subject: string };
export type GitCommit = { id: string; short: string; who: string; when: string; subject: string; refs: string };
export type GitDiff = { path: string; before?: string; after?: string; cannot_show?: string };
export type PullRequest = { number: number; title: string; from: string; into: string; address: string; draft: boolean; checks: 'none' | 'passing' | 'failing' | 'running'; by: string; review: string };
export type Found = { files: { path: string; lines: { line: number; text: string; hits: [number, number][] }[] }[]; count: number; cut: boolean };
export type SearchHow = { regex: boolean; case: boolean; word: boolean; only: string };

async function gitCall<T>(projectId: string, rest: string, method = 'GET', body?: unknown, fallback = 'Git could not do that'): Promise<T> {
  const response = await fetch(`/api/projects/${projectId}/${rest}`, { method, headers: body === undefined ? undefined : { 'Content-Type': 'application/json' }, body: body === undefined ? undefined : JSON.stringify(body) });
  if (!response.ok) throw await readError(response, fallback);
  return response.json();
}

export const getGit = (projectId: string) => gitCall<GitState>(projectId, 'git');
export const getGitDiff = (projectId: string, path: string, staged: boolean) => gitCall<GitDiff>(projectId, `git/diff?path=${encodeURIComponent(path)}&staged=${staged}`);
export const gitStage = (projectId: string, paths: string[]) => gitCall<GitState>(projectId, 'git/stage', 'POST', { paths });
export const gitUnstage = (projectId: string, paths: string[]) => gitCall<GitState>(projectId, 'git/unstage', 'POST', { paths });
export const gitDiscard = (projectId: string, paths: string[]) => gitCall<GitState>(projectId, 'git/discard', 'POST', { paths });
export const gitCommit = (projectId: string, message: string) => gitCall<GitState>(projectId, 'git/commit', 'POST', { message });
export const gitDo = (projectId: string, what: 'push' | 'pull' | 'sync' | 'finish-merge' | 'abandon-merge') => gitCall<GitState>(projectId, `git/${what}`, 'POST');
export const getGitBranches = (projectId: string) => gitCall<GitBranch[]>(projectId, 'git/branches');
export const gitSwitch = (projectId: string, name: string, isNew = false) => gitCall<GitState>(projectId, 'git/branch', 'PUT', { name, new: isNew });
export const gitMerge = (projectId: string, name: string) => gitCall<GitState>(projectId, 'git/merge', 'PUT', { name });
export const gitSettle = (projectId: string, path: string, take: 'mine' | 'theirs' | 'as it is') => gitCall<GitState>(projectId, 'git/conflict', 'PUT', { path, take });
export const getGitHistory = (projectId: string) => gitCall<GitCommit[]>(projectId, 'git/history');
export const getPullRequests = (projectId: string) => gitCall<PullRequest[]>(projectId, 'pull-requests');
export const openPullRequest = (projectId: string, title: string, body = '') => gitCall<{ address: string }>(projectId, 'pull-requests', 'POST', { title, body });
export const mergePullRequest = (projectId: string, number: number) => gitCall<PullRequest[]>(projectId, `pull-requests/${number}/merge`, 'POST');
export const searchProject = (projectId: string, query: string, how: SearchHow) => gitCall<Found>(projectId, 'search', 'POST', { query, ...how }, 'Could not search');
export const replaceInProject = (projectId: string, query: string, replacement: string, how: SearchHow, paths?: string[]) => gitCall<{ changed: string[]; count: number }>(projectId, 'replace', 'POST', { query, new: replacement, ...how, paths }, 'Could not replace');
