import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import Home from './Home';
import * as api from '../api';
import type { Agent, Model } from '../api';

vi.mock('../api', async importOriginal => ({
  ...(await importOriginal<typeof import('../api')>()),
  getAgents: vi.fn(),
  getApprovals: vi.fn(),
  decideApproval: vi.fn(),
  getChat: vi.fn(),
  getModels: vi.fn(),
  getConversations: vi.fn(),
  getConversation: vi.fn(),
  deleteConversation: vi.fn(),
  getEstimate: vi.fn(),
  getSuggestion: vi.fn(),
  getCurrency: vi.fn(),
  getWorkflows: vi.fn(),
  getFolders: vi.fn(),
  browseFolders: vi.fn(),
  getPanel: vi.fn(),
  tickPanelLine: vi.fn(),
  deletePanelDoc: vi.fn(),
  tellAgent: vi.fn(),
}));

function agent(id: string, name: string): Agent {
  return {
    id, name, description: `${name} description`, gender: 'female',
    model_id: 'm', voice_id: null, headshot: '', system_prompt: 'x', tools: [],
  };
}

function model(capabilities: string[]): Model {
  return { id: 'm', provider: 'p', kind: 'chat', capabilities };
}

function picture(name = 'shot.png', type = 'image/png') {
  return new File(['pixels'], name, { type });
}

const luna = agent('1', 'Luna');
const miles = agent('2', 'Miles');
const saved = { id: 'c-9', title: 'Trip planning', updated_at: '2026-12-01T10:00:00+00:00' };

function renderHome(path = '/') {
  render(<MemoryRouter initialEntries={[path]}><Home /></MemoryRouter>);
}

async function send(user: ReturnType<typeof userEvent.setup>, name: string, text: string) {
  await user.type(await screen.findByPlaceholderText(`Message ${name}...`), text);
  await user.click(screen.getByRole('button', { name: 'Send' }));
}

beforeEach(() => {
  vi.mocked(api.getAgents).mockResolvedValue([luna, miles]);
  vi.mocked(api.getConversations).mockResolvedValue([]);
  vi.mocked(api.getApprovals).mockResolvedValue([]);
  vi.mocked(api.getPanel).mockResolvedValue({ views: [], docs: [] });
  vi.mocked(api.getModels).mockResolvedValue([model(['tool_use', 'vision'])]);
  vi.mocked(api.getEstimate).mockRejectedValue(new Error('no estimate'));
  vi.mocked(api.getSuggestion).mockRejectedValue(new Error('no suggestion'));
  vi.mocked(api.getCurrency).mockRejectedValue(new Error('no currency'));
  vi.mocked(api.getWorkflows).mockResolvedValue([]);
  vi.mocked(api.getFolders).mockResolvedValue({ folders: [], max_folders: 1 });
  vi.mocked(api.browseFolders).mockResolvedValue({ path: '/home/joe', name: 'joe', parent: '/home', folders: [], roots: [] });
});

describe('Home', () => {
  it('has a plus button that offers to add files or a folder', async () => {
    const user = userEvent.setup();
    renderHome();
    await screen.findByPlaceholderText('Message Luna...');

    expect(screen.queryByRole('menu')).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Add' }));

    const menu = screen.getByRole('menu');
    expect(within(menu).getByRole('menuitem', { name: 'Add files' })).toBeInTheDocument();
    await user.click(within(menu).getByRole('menuitem', { name: 'Add a folder' }));

    expect(screen.queryByRole('menu')).not.toBeInTheDocument();
    expect(await screen.findByRole('dialog', { name: 'Add a folder' })).toBeInTheDocument();
  });

  it('shows the folder the agent works in beside the dials, and opens the folders from it', async () => {
    vi.mocked(api.getFolders).mockResolvedValue({ folders: [{ id: 'f-1', path: '/home/joe/shop', name: 'shop', in_use: true, missing: false }], max_folders: 1 });
    const user = userEvent.setup();
    renderHome();

    const chip = await screen.findByRole('button', { name: 'shop' });
    expect(chip).toHaveAttribute('title', 'Luna works in /home/joe/shop');
    expect(api.getFolders).toHaveBeenCalledWith('1');

    await user.click(chip);
    expect(await screen.findByRole('dialog', { name: 'Add a folder' })).toBeInTheDocument();
  });

  it('shows no folder when none is in use', async () => {
    vi.mocked(api.getFolders).mockResolvedValue({ folders: [{ id: 'f-1', path: '/home/joe/shop', name: 'shop', in_use: false, missing: false }], max_folders: 1 });
    renderHome();
    await screen.findByPlaceholderText('Message Luna...');

    expect(screen.queryByRole('button', { name: 'shop' })).not.toBeInTheDocument();
  });

  it('opens the agent named in the address, or the first agent', async () => {
    renderHome('/?agent=2');

    expect(await screen.findByPlaceholderText('Message Miles...')).toBeInTheDocument();
  });

  it('sends a message to the agent and renders the reply as markdown', async () => {
    vi.mocked(api.getChat).mockResolvedValue({ text: 'This is **bold**', image: null, conversationId: 'c-1' });
    const user = userEvent.setup();
    renderHome();

    await send(user, 'Luna', 'hello');

    expect(await screen.findByText('bold')).toContainHTML('<strong>bold</strong>');
    expect(api.getChat).toHaveBeenCalledWith('hello', '1', null, []);
  });

  it('continues the same conversation on the next message', async () => {
    vi.mocked(api.getChat)
      .mockResolvedValueOnce({ text: 'First', image: null, conversationId: 'c-1' })
      .mockResolvedValueOnce({ text: 'Second', image: null, conversationId: 'c-1' });
    const user = userEvent.setup();
    renderHome();

    await send(user, 'Luna', 'one');
    await screen.findByText('First');
    await send(user, 'Luna', 'two');
    await screen.findByText('Second');

    expect(vi.mocked(api.getChat).mock.calls[1]).toEqual(['two', '1', 'c-1', []]);
  });

  it('does not start a conversation when the first exchange fails', async () => {
    vi.mocked(api.getChat)
      .mockRejectedValueOnce(new Error('That message is too long to send.'))
      .mockResolvedValueOnce({ text: 'Fine', image: null, conversationId: 'c-1' });
    const user = userEvent.setup();
    renderHome();

    await send(user, 'Luna', 'a huge paste');
    expect(await screen.findByText('That message is too long to send.')).toBeInTheDocument();

    await send(user, 'Luna', 'a normal message');
    await screen.findByText('Fine');

    expect(vi.mocked(api.getChat).mock.calls[1]).toEqual(['a normal message', '1', null, []]);
  });

  it('shows a generated image from its saved link', async () => {
    vi.mocked(api.getChat).mockResolvedValue({ text: 'Here', image: '/media/chat/a.png', conversationId: 'c-1' });
    const user = userEvent.setup();
    renderHome();

    await send(user, 'Luna', 'draw');

    expect(await screen.findByAltText('Generated')).toHaveAttribute('src', '/api/media/chat/a.png');
  });
});

describe('saved chats', () => {
  it('lists the agent’s saved chats and reopens one with its messages', async () => {
    vi.mocked(api.getConversations).mockResolvedValue([saved]);
    vi.mocked(api.getConversation).mockResolvedValue({
      id: 'c-9', title: 'Trip planning',
      messages: [
        { role: 'user', content: 'Where should we go?', image: null, images: [] },
        { role: 'assistant', content: 'Lisbon', image: null, images: [] },
      ],
    });
    const user = userEvent.setup();
    renderHome();

    await user.click(await screen.findByRole('button', { name: /Chats/ }));
    await user.click(await screen.findByText('Trip planning'));

    expect(await screen.findByText('Where should we go?')).toBeInTheDocument();
    expect(screen.getByText('Lisbon')).toBeInTheDocument();
    expect(api.getConversations).toHaveBeenCalledWith('1');
  });

  it('keeps writing into a reopened chat', async () => {
    vi.mocked(api.getConversations).mockResolvedValue([saved]);
    vi.mocked(api.getConversation).mockResolvedValue({
      id: 'c-9', title: 'Trip planning', messages: [{ role: 'user', content: 'Where?', image: null, images: [] }],
    });
    vi.mocked(api.getChat).mockResolvedValue({ text: 'Porto', image: null, conversationId: 'c-9' });
    const user = userEvent.setup();
    renderHome();

    await user.click(await screen.findByRole('button', { name: /Chats/ }));
    await user.click(await screen.findByText('Trip planning'));
    await screen.findByText('Where?');
    await send(user, 'Luna', 'and then?');
    await screen.findByText('Porto');

    expect(api.getChat).toHaveBeenCalledWith('and then?', '1', 'c-9', []);
  });

  it('starts a fresh conversation from New chat', async () => {
    vi.mocked(api.getChat).mockResolvedValue({ text: 'Hi back', image: null, conversationId: 'c-1' });
    const user = userEvent.setup();
    renderHome();

    await send(user, 'Luna', 'hello');
    await screen.findByText('Hi back');
    await user.click(screen.getByRole('button', { name: /Chats/ }));
    await user.click(screen.getByText('New chat'));

    expect(screen.queryByText('Hi back')).not.toBeInTheDocument();
    await send(user, 'Luna', 'second chat');
    await vi.waitFor(() => expect(api.getChat).toHaveBeenLastCalledWith('second chat', '1', null, []));
  });

  it('deletes a chat after confirming', async () => {
    vi.mocked(api.getConversations).mockResolvedValue([saved]);
    vi.mocked(api.deleteConversation).mockResolvedValue(undefined);
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    const user = userEvent.setup();
    renderHome();

    await user.click(await screen.findByRole('button', { name: /Chats/ }));
    const row = (await screen.findByText('Trip planning')).closest('.pickerOption') as HTMLElement;
    await user.click(within(row).getByRole('button', { name: 'Delete Trip planning' }));

    expect(api.deleteConversation).toHaveBeenCalledWith('c-9');
    expect(screen.queryByText('Trip planning')).not.toBeInTheDocument();
  });

  it('keeps a chat when the delete is not confirmed', async () => {
    vi.mocked(api.getConversations).mockResolvedValue([saved]);
    vi.spyOn(window, 'confirm').mockReturnValue(false);
    const user = userEvent.setup();
    renderHome();

    await user.click(await screen.findByRole('button', { name: /Chats/ }));
    await user.click(await screen.findByRole('button', { name: 'Delete Trip planning' }));

    expect(api.deleteConversation).not.toHaveBeenCalled();
    expect(screen.getByText('Trip planning')).toBeInTheDocument();
  });
});


describe('images in chat', () => {
  async function chooseFile(user: ReturnType<typeof userEvent.setup>, file: File) {
    await screen.findByPlaceholderText('Message Luna...');
    await user.upload(screen.getByTestId('file-input'), file);
  }

  it('attaches a picked image as a thumbnail that can be removed', async () => {
    const user = userEvent.setup();
    renderHome();

    await chooseFile(user, picture());
    expect(await screen.findByAltText('Attachment preview')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Remove image' }));
    expect(screen.queryByAltText('Attachment preview')).not.toBeInTheDocument();
  });

  it('sends the pictures with the message and shows them in the chat', async () => {
    vi.mocked(api.getChat).mockResolvedValue({ text: 'A cat', image: null, conversationId: 'c-1' });
    const user = userEvent.setup();
    renderHome();

    await chooseFile(user, picture());
    await screen.findByAltText('Attachment preview');
    await user.type(screen.getByPlaceholderText('Message Luna...'), 'what is this?');
    await user.click(screen.getByRole('button', { name: 'Send' }));

    expect(await screen.findByText('A cat')).toBeInTheDocument();
    const [text, agentId, conversationId, sent] = vi.mocked(api.getChat).mock.calls[0];
    const images = sent ?? [];
    expect([text, agentId, conversationId]).toEqual(['what is this?', '1', null]);
    expect(images).toHaveLength(1);
    expect(images[0]).not.toContain('data:');
    expect(screen.getByAltText('Attached')).toBeInTheDocument();
    expect(screen.queryByAltText('Attachment preview')).not.toBeInTheDocument();
  });

  it('can send a picture with no words', async () => {
    vi.mocked(api.getChat).mockResolvedValue({ text: 'Looks nice', image: null, conversationId: 'c-1' });
    const user = userEvent.setup();
    renderHome();

    await chooseFile(user, picture());
    await screen.findByAltText('Attachment preview');
    await user.click(screen.getByRole('button', { name: 'Send' }));

    expect(await screen.findByText('Looks nice')).toBeInTheDocument();
    expect(vi.mocked(api.getChat).mock.calls[0][0]).toBe('');
  });

  it('attaches an image pasted into the message box', async () => {
    renderHome();
    const box = await screen.findByPlaceholderText('Message Luna...');

    fireEvent.paste(box, { clipboardData: { files: [picture('pasted.png')] } });

    expect(await screen.findByAltText('Attachment preview')).toBeInTheDocument();
  });

  it('leaves pasted text alone', async () => {
    renderHome();
    const box = await screen.findByPlaceholderText('Message Luna...');

    fireEvent.paste(box, { clipboardData: { files: [] } });

    expect(screen.queryByAltText('Attachment preview')).not.toBeInTheDocument();
  });

  it('attaches an image dropped on the chat and shows the drop zone while dragging', async () => {
    renderHome();
    await screen.findByPlaceholderText('Message Luna...');
    const chat = screen.getByTestId('chat');

    fireEvent.dragOver(chat, { dataTransfer: { types: ['Files'], files: [] } });
    expect(screen.getByText('Drop to attach')).toBeInTheDocument();

    fireEvent.drop(chat, { dataTransfer: { types: ['Files'], files: [picture('dropped.png')] } });

    expect(await screen.findByAltText('Attachment preview')).toBeInTheDocument();
    expect(screen.queryByText('Drop to attach')).not.toBeInTheDocument();
  });

  it('refuses files that are not supported images', async () => {
    renderHome();
    const box = await screen.findByPlaceholderText('Message Luna...');

    fireEvent.paste(box, { clipboardData: { files: [picture('notes.png', 'image/bmp')] } });
    expect(screen.queryByAltText('Attachment preview')).not.toBeInTheDocument();

    fireEvent.drop(screen.getByTestId('chat'), {
      dataTransfer: { types: ['Files'], files: [picture('photo.bmp', 'image/bmp')] },
    });
    expect(await screen.findByText('Images must be PNG, JPEG, WebP or GIF.')).toBeInTheDocument();
  });

  it('keeps the chat and the message box on screen when a file is refused', async () => {
    renderHome();
    const box = await screen.findByPlaceholderText('Message Luna...');

    fireEvent.drop(screen.getByTestId('chat'), {
      dataTransfer: { types: ['Files'], files: [picture('song.mp3', 'audio/mpeg')] },
    });

    const problem = await screen.findByRole('alert');

    expect(problem).toHaveTextContent('song.mp3 cannot be attached. Images, PDF, Word (.docx) and text files can.');
    expect(problem.closest('form')).toBe(box.closest('form'));  // it sits with the message box, not across the page
  });

  it('attaches a dropped document, sends it with the message and shows it by name', async () => {
    const user = userEvent.setup();
    vi.mocked(api.getChat).mockResolvedValue({ text: 'It opens at nine.', image: null, conversationId: 'c-1' });
    renderHome();
    const box = await screen.findByPlaceholderText('Message Luna...');

    fireEvent.drop(screen.getByTestId('chat'), {
      dataTransfer: { types: ['Files'], files: [picture('plan.pdf', 'application/pdf')] },
    });

    expect(await screen.findByText('plan.pdf')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Remove plan.pdf' })).toBeInTheDocument();

    await user.type(box, 'When does it open?{Enter}');

    expect(await screen.findByText('It opens at nine.')).toBeInTheDocument();
    expect(api.getChat).toHaveBeenCalledWith('When does it open?', '1', null, [], null, null, [{ name: 'plan.pdf', data: btoa('pixels') }], null);
    expect(screen.getByText('plan.pdf')).toBeInTheDocument();  // now on the sent message
    expect(screen.queryByRole('button', { name: 'Remove plan.pdf' })).not.toBeInTheDocument();
  });

  it('allows at most four images', async () => {
    const user = userEvent.setup();
    renderHome();
    await screen.findByPlaceholderText('Message Luna...');

    await user.upload(screen.getByTestId('file-input'), [1, 2, 3, 4, 5].map(n => picture(`${n}.png`)));

    expect(await screen.findAllByAltText('Attachment preview')).toHaveLength(4);
    expect(screen.getByText('You can attach up to 4 images.')).toBeInTheDocument();
  });

  it('takes images whatever the model can do itself', async () => {
    vi.mocked(api.getModels).mockResolvedValue([model(['tool_use'])]);
    const user = userEvent.setup();
    renderHome();

    await screen.findByPlaceholderText('Message Luna...');
    await vi.waitFor(() => expect(api.getModels).toHaveBeenCalled());
    await user.upload(screen.getByTestId('file-input'), picture());

    expect(await screen.findByAltText('Attachment preview')).toBeInTheDocument();
    expect(screen.queryByText(/cannot look at images/)).not.toBeInTheDocument();
  });

  it('opens a picture full size and closes it again', async () => {
    vi.mocked(api.getConversations).mockResolvedValue([saved]);
    vi.mocked(api.getConversation).mockResolvedValue({
      id: 'c-9', title: 'Trip planning',
      messages: [{ role: 'user', content: 'Look', image: null, images: ['/media/chat/a.png'] }],
    });
    const user = userEvent.setup();
    renderHome();

    await user.click(await screen.findByRole('button', { name: /Chats/ }));
    await user.click(await screen.findByText('Trip planning'));
    await user.click(await screen.findByRole('button', { name: 'View image' }));

    expect(screen.getByAltText('Full size')).toHaveAttribute('src', '/api/media/chat/a.png');

    await user.click(screen.getByRole('button', { name: 'Close image' }));
    expect(screen.queryByAltText('Full size')).not.toBeInTheDocument();
  });
});


describe('approvals', () => {
  const writeRequest = {
    id: 'a-1',
    tool: 'write_file',
    arguments: { path: 'plan.txt', content: 'step one', overwrite: true },
  };

  function waitingReply() {
    let finish: (reply: { text: string; image: null; conversationId: string }) => void = () => {};
    vi.mocked(api.getChat).mockReturnValue(new Promise(resolve => { finish = resolve; }));
    return (text: string) => finish({ text, image: null, conversationId: 'c-1' });
  }

  it('asks before the agent writes a file and shows exactly what it will write', async () => {
    vi.mocked(api.getApprovals).mockResolvedValue([writeRequest]);
    waitingReply();
    const user = userEvent.setup();
    renderHome();

    await send(user, 'Luna', 'write it');

    expect(await screen.findByText('Luna wants to write a file')).toBeInTheDocument();
    expect(screen.getByText('plan.txt')).toBeInTheDocument();
    expect(screen.getByText('step one')).toBeInTheDocument();
    expect(screen.getByText('This replaces the file if it already exists.')).toBeInTheDocument();
    expect(api.getApprovals).toHaveBeenCalledWith('1');
  });

  it('shows one card at a time, in the name of whoever asked, and says in the tab title that one is waiting', async () => {
    const second = { ...writeRequest, id: 'a-2', worker: "Luna's tester", tool: 'run_command', arguments: { command: 'npm test', network: false } };
    vi.mocked(api.getApprovals).mockResolvedValue([{ ...writeRequest, worker: 'Luna' }, second]);
    waitingReply();
    const user = userEvent.setup();
    document.title = 'AI Agent Service';
    renderHome();

    await send(user, 'Luna', 'write it');

    expect(await screen.findByText('Luna wants to write a file')).toBeInTheDocument();
    expect(screen.getByText('1 of 2 waiting')).toBeInTheDocument();
    expect(screen.queryByText("Luna's tester wants to run a command")).not.toBeInTheDocument();
    expect(screen.getAllByRole('group', { name: 'Approval needed' })).toHaveLength(1);
    expect(document.title).toBe('(2) Approval needed · AI Agent Service');
  });

  it('sends the answer and takes the card away when approved', async () => {
    vi.mocked(api.getApprovals).mockResolvedValue([writeRequest]);
    vi.mocked(api.decideApproval).mockResolvedValue(undefined);
    const reply = waitingReply();
    const user = userEvent.setup();
    renderHome();

    await send(user, 'Luna', 'write it');
    await user.click(await screen.findByRole('button', { name: 'Approve' }));

    expect(api.decideApproval).toHaveBeenCalledWith('a-1', true);
    expect(screen.queryByText('Luna wants to write a file')).not.toBeInTheDocument();

    reply('Written');
    expect(await screen.findByText('Written')).toBeInTheDocument();
  });

  it('sends a no when denied', async () => {
    vi.mocked(api.getApprovals).mockResolvedValue([writeRequest]);
    vi.mocked(api.decideApproval).mockResolvedValue(undefined);
    waitingReply();
    const user = userEvent.setup();
    renderHome();

    await send(user, 'Luna', 'write it');
    await user.click(await screen.findByRole('button', { name: 'Deny' }));

    expect(api.decideApproval).toHaveBeenCalledWith('a-1', false);
    expect(screen.queryByText('Luna wants to write a file')).not.toBeInTheDocument();
  });

  it('does not bring a card back that was already answered', async () => {
    vi.mocked(api.getApprovals).mockResolvedValue([writeRequest]);
    vi.mocked(api.decideApproval).mockResolvedValue(undefined);
    waitingReply();
    const user = userEvent.setup();
    renderHome();

    await send(user, 'Luna', 'write it');
    await user.click(await screen.findByRole('button', { name: 'Approve' }));
    const checks = vi.mocked(api.getApprovals).mock.calls.length;
    await vi.waitFor(() => expect(vi.mocked(api.getApprovals).mock.calls.length).toBeGreaterThan(checks), { timeout: 3000 });

    expect(screen.queryByText('Luna wants to write a file')).not.toBeInTheDocument();
  });

  it('does not look for approvals when nothing is being sent', async () => {
    renderHome();
    await screen.findByPlaceholderText('Message Luna...');

    expect(api.getApprovals).not.toHaveBeenCalled();
  });

  it('shows a card the moment the server sends it, without asking for it', async () => {
    const made: { url: string; onmessage: ((event: { data: string }) => void) | null; onerror: (() => void) | null; closed: boolean }[] = [];

    class FakeSource {
      onmessage: ((event: { data: string }) => void) | null = null;
      onerror: (() => void) | null = null;
      closed = false;

      constructor(public url: string) {
        made.push(this);
      }

      close() {
        this.closed = true;
      }
    }

    vi.stubGlobal('EventSource', FakeSource);

    try {
      const reply = waitingReply();
      const user = userEvent.setup();
      renderHome();

      await send(user, 'Luna', 'write it');
      await vi.waitFor(() => expect(made).toHaveLength(1));

      expect(made[0].url).toBe('/api/agents/1/stream');

      const live = { activity: { running: true, steps: 1, tool: 'write_file', detail: 'notes.txt', seconds: 2, events: [] }, approvals: [writeRequest], job: { status: 'running' } };
      act(() => made[0].onmessage?.({ data: JSON.stringify(live) }));

      expect(await screen.findByText('Luna wants to write a file')).toBeInTheDocument();
      expect(api.getApprovals).not.toHaveBeenCalled();

      reply('Written');

      expect(await screen.findByText('Written')).toBeInTheDocument();
      await vi.waitFor(() => expect(made[0].closed).toBe(true));  // nobody listens once the reply is in
    } finally {
      vi.unstubAllGlobals();
    }
  });
});

describe('Home costs', () => {
  const estimate = { dollars: 0.2, high: 0.3, basis: '3 earlier chat messages by this agent on this model', runs: 3, cap: null, price_is_a_guess: false };

  afterEach(() => {
    api.setCurrency({ code: 'USD', rate: 1 });
  });

  it('shows the likely cost of the next message as a compact pill in the message box', async () => {
    vi.mocked(api.getEstimate).mockResolvedValue(estimate);
    renderHome();

    const pill = await screen.findByTestId('estimate');

    expect(pill.childNodes[0].textContent).toBe('Est: ~$0.20 – $0.30');
    expect(pill.closest('form')).toHaveClass('composer');
    expect(screen.getByRole('tooltip', { hidden: true })).toHaveTextContent('From 3 earlier chat messages by this agent on this model.');
    expect(api.getEstimate).toHaveBeenCalledWith('1');
  });

  it('shows the cap for an autonomous agent', async () => {
    vi.mocked(api.getAgents).mockResolvedValue([{ ...luna, autonomous: true }]);
    vi.mocked(api.getEstimate).mockResolvedValue({ ...estimate, dollars: 2.5, high: 3.75, cap: 20, runs: 0 });
    renderHome();

    expect(await screen.findByTestId('estimate')).toHaveTextContent('Est: ~$2.50 – $3.75 · Cap: $20');
    expect(screen.getByRole('tooltip', { hidden: true })).toHaveTextContent('Baseline estimate (medium task)');
  });

  it('sends a job with the budget typed beside the estimate', async () => {
    const user = userEvent.setup();
    vi.mocked(api.getAgents).mockResolvedValue([{ ...luna, autonomous: true }]);
    vi.mocked(api.getEstimate).mockResolvedValue({ ...estimate, cap: 20 });
    vi.mocked(api.getChat).mockResolvedValue({ text: 'Done.', image: null, conversationId: 'c-1' });
    renderHome();

    const box = await screen.findByLabelText('Budget for this job in US dollars');

    await vi.waitFor(() => expect(box).toHaveAttribute('placeholder', 'Budget $20'));

    await user.type(box, '5');
    await user.type(screen.getByPlaceholderText('Message Luna...'), 'build it{Enter}');

    expect(await screen.findByText('Done.')).toBeInTheDocument();
    expect(api.getChat).toHaveBeenCalledWith('build it', '1', null, [], null, null, [], 5);
  });

  it('offers no budget for an agent that only chats', async () => {
    renderHome();
    await screen.findByPlaceholderText('Message Luna...');

    expect(screen.queryByLabelText('Budget for this job in US dollars')).not.toBeInTheDocument();
  });

  it('shows costs in the currency the service is set to', async () => {
    vi.mocked(api.getCurrency).mockResolvedValue({ code: 'GBP', rate: 0.5 });
    vi.mocked(api.getEstimate).mockResolvedValue(estimate);
    renderHome();

    await vi.waitFor(() => expect(screen.getByTestId('estimate').childNodes[0].textContent).toBe('Est: ~£0.10 – £0.15'));
  });

  it('shows no estimate when there is none to show', async () => {
    renderHome();
    await screen.findByPlaceholderText('Message Luna...');

    expect(screen.queryByTestId('estimate')).not.toBeInTheDocument();
  });

  it('shows what a reply cost, and works the estimate out again afterwards', async () => {
    vi.mocked(api.getEstimate).mockResolvedValue(estimate);
    vi.mocked(api.getChat).mockResolvedValue({
      text: 'done', image: null, conversationId: 'c-1',
      log: { seconds: 3, steps: 0, events: [], cost: { dollars: 0.04, estimate: 0.2, high: 0.3, basis: 'x', over: false, price_is_a_guess: false } },
    });
    const user = userEvent.setup();
    renderHome();
    await screen.findByTestId('estimate');
    const before = vi.mocked(api.getEstimate).mock.calls.length;

    await send(user, 'Luna', 'hello');

    expect(await screen.findByText('Cost $0.04 · estimate $0.20')).toBeInTheDocument();
    await vi.waitFor(() => expect(vi.mocked(api.getEstimate).mock.calls.length).toBeGreaterThan(before));
  });
});

describe('Home workflows', () => {
  const ship = { id: 'w-1', name: 'Ship it', description: '', scope: null, phases: [{ name: 'Plan', instructions: 'Plan it.', gate: 'none' as const, command: null }] };

  it('sends a job on the workflow that is picked, and says where the run got to', async () => {
    vi.mocked(api.getWorkflows).mockResolvedValue([ship]);
    vi.mocked(api.getChat).mockResolvedValue({
      text: 'Planned.', image: null, conversationId: 'c-1',
      workflow: { name: 'Ship it', phase: 1, phases: 3, finished: false, current: 'Build', names: ['Plan', 'Build', 'Report'] },
    });
    const user = userEvent.setup();
    renderHome();

    await user.selectOptions(await screen.findByLabelText('Workflow'), await screen.findByRole('option', { name: 'Ship it' }));
    await send(user, 'Luna', 'ship the feature');

    expect(api.getChat).toHaveBeenCalledWith('ship the feature', '1', null, [], 'w-1');
    expect(await screen.findByTestId('workflowState')).toHaveAccessibleName('Workflow Ship it: phase 2 of 3, Build');
    expect(within(screen.getByTestId('workflowState')).getAllByRole('listitem').map(item => item.textContent)).toEqual(['Phase 1: Plan', 'Phase 2: Build', 'Phase 3: Report']);
  });

  it('says when every phase is complete', async () => {
    vi.mocked(api.getChat).mockResolvedValue({
      text: 'Done.', image: null, conversationId: 'c-1',
      workflow: { name: 'Ship it', phase: 3, phases: 3, finished: true, current: null },
    });
    const user = userEvent.setup();
    renderHome();

    await send(user, 'Luna', 'go');

    expect(await screen.findByTestId('workflowState')).toHaveAccessibleName('Workflow Ship it: all 3 phases complete');
  });

  it('sends without a workflow when none is picked', async () => {
    vi.mocked(api.getWorkflows).mockResolvedValue([ship]);
    vi.mocked(api.getChat).mockResolvedValue({ text: 'hi', image: null, conversationId: 'c-1' });
    const user = userEvent.setup();
    renderHome();

    await send(user, 'Luna', 'hello');

    expect(api.getChat).toHaveBeenCalledWith('hello', '1', null, []);
    expect(screen.queryByTestId('workflowState')).not.toBeInTheDocument();
  });

  it('opens the workflow editor from the workflow menu, with no separate button', async () => {
    vi.mocked(api.getWorkflows).mockResolvedValue([ship]);
    const user = userEvent.setup();
    renderHome();

    await user.selectOptions(await screen.findByLabelText('Workflow'), await screen.findByRole('option', { name: 'Manage workflows…' }));

    expect(screen.getByRole('dialog', { name: 'Workflows' })).toBeInTheDocument();
    expect(screen.getByLabelText('Workflow')).toHaveValue('');
    expect(screen.queryByRole('button', { name: 'Workflows' })).not.toBeInTheDocument();
  });

  it('keeps the dials for the next job in the message box, not in the header', async () => {
    renderHome();

    const workflow = await screen.findByLabelText('Workflow');

    expect(workflow.closest('form')).toHaveClass('composer');
    expect(workflow.closest('.chatHeader')).toBeNull();
  });

  it('offers a change limit for one job only once a workflow is picked', async () => {
    vi.mocked(api.getWorkflows).mockResolvedValue([{ ...ship, max_changed_lines: 300 }]);
    vi.mocked(api.getChat).mockResolvedValue({ text: 'ok', image: null, conversationId: 'c-1' });
    const user = userEvent.setup();
    renderHome();
    await screen.findByLabelText('Workflow');

    expect(screen.queryByLabelText('Change limit')).not.toBeInTheDocument();

    await user.selectOptions(screen.getByLabelText('Workflow'), await screen.findByRole('option', { name: 'Ship it' }));

    expect(screen.getByRole('option', { name: 'Limit: 300 lines' })).toBeInTheDocument();

    await user.selectOptions(screen.getByLabelText('Change limit'), '50');
    await send(user, 'Luna', 'fix the typo');

    expect(api.getChat).toHaveBeenCalledWith('fix the typo', '1', null, [], 'w-1', 50);
  });

  it('opens the limits on helpers and teams from the workflow menu', async () => {
    const user = userEvent.setup();
    renderHome();

    await user.selectOptions(await screen.findByLabelText('Workflow'), await screen.findByRole('option', { name: 'Helpers and teams…' }));

    expect(screen.getByRole('dialog', { name: 'Helpers and teams' })).toBeInTheDocument();
  });

  it('shows the team board with the reply of a job a team worked on', async () => {
    vi.mocked(api.getChat).mockResolvedValue({
      text: 'Shipped.', image: null, conversationId: 'c-1',
      team: [{ name: 'cart-api', status: 'merged', files: ['app/cart/'], model: 'm', note: '3 files merged', dollars: 0.42 }],
    });
    const user = userEvent.setup();
    renderHome();

    await send(user, 'Luna', 'ship the cart');

    expect(await screen.findByTestId('teamBoard')).toHaveTextContent('Mergedcart-apiapp/cart/$0.42');
  });
});

describe('the panel beside the chat', () => {
  const plan = { id: 'd1', title: 'Launch list', kind: 'checklist' as const, content: '', items: [{ text: 'Write the pages', done: true }, { text: 'Check on a phone', done: false }], updated_at: '2026-12-14T22:00:00+00:00' };
  const look = { tool: 'use_app', path: '/login', text: 'The page is now http://127.0.0.1:5000/account. Title: Account.\nSteps:\n1. click Sign in: done', image: '/media/chat/a.png', at: 1797285600 };

  it('is closed until asked for, and opens from the button with what the agent wrote', async () => {
    const user = userEvent.setup();
    vi.mocked(api.getPanel).mockResolvedValue({ views: [], docs: [plan] });
    renderHome();

    const panel = await screen.findByTestId('side-panel');

    expect(panel).not.toHaveClass('open');
    expect(document.body).not.toHaveClass('panelOpen');

    await user.click(await screen.findByRole('button', { name: /Panel/ }));

    expect(panel).toHaveClass('open');
    expect(document.body).toHaveClass('panelOpen');  // the page makes room, so the chat moves over and is not covered
    expect(await screen.findByText('Nothing yet. When Luna opens a page in the browser, what it saw shows here.')).toBeInTheDocument();

    await user.click(screen.getByRole('tab', { name: /Docs \(1\)/ }));
    await user.click(screen.getByRole('button', { name: /Launch list/ }));

    expect(screen.getByLabelText('Write the pages')).toBeChecked();
    expect(screen.getByLabelText('Check on a phone')).not.toBeChecked();
  });

  it('saves a line the user ticks', async () => {
    const user = userEvent.setup();
    vi.mocked(api.getPanel).mockResolvedValue({ views: [], docs: [plan] });
    vi.mocked(api.tickPanelLine).mockResolvedValue({ ...plan, items: plan.items.map(item => ({ ...item, done: true })) });
    renderHome();

    await user.click(await screen.findByRole('button', { name: /Panel/ }));
    await user.click(screen.getByRole('tab', { name: /Docs/ }));
    await user.click(await screen.findByRole('button', { name: /Launch list/ }));
    await user.click(screen.getByLabelText('Check on a phone'));

    expect(api.tickPanelLine).toHaveBeenCalledWith('d1', 1, true);
    await vi.waitFor(() => expect(screen.getByLabelText('Check on a phone')).toBeChecked());
  });

  it('shows what the browser saw, with how the steps went', async () => {
    const user = userEvent.setup();
    vi.mocked(api.getPanel).mockResolvedValue({ views: [look], docs: [] });
    renderHome();

    await user.click(await screen.findByRole('button', { name: /Panel/ }));

    expect(await screen.findByAltText("What Luna's browser showed")).toHaveAttribute('src', expect.stringContaining('/media/chat/a.png'));
    expect(screen.getByText(/1\. click Sign in: done/)).toBeInTheDocument();
    expect(screen.getByText('/login')).toBeInTheDocument();
  });

  it('opens by itself when the browser shows something new while the agent works', async () => {
    vi.mocked(api.getPanel).mockResolvedValueOnce({ views: [], docs: [] }).mockResolvedValue({ views: [look], docs: [] });
    vi.mocked(api.getChat).mockReturnValue(new Promise(() => {}));
    const user = userEvent.setup();
    renderHome();

    const panel = await screen.findByTestId('side-panel');
    await send(user, 'Luna', 'try the login');

    await vi.waitFor(() => expect(panel).toHaveClass('open'), { timeout: 6000 });
    expect(screen.getByRole('tab', { name: /Browser/ })).toHaveAttribute('aria-selected', 'true');
  }, 10000);

  it('lets the user tell a working agent something without stopping it', async () => {
    vi.mocked(api.getChat).mockReturnValue(new Promise(() => {}));  // the agent is still working
    vi.mocked(api.tellAgent).mockResolvedValue(undefined);
    const user = userEvent.setup();
    renderHome();

    await user.type(await screen.findByPlaceholderText('Message Luna...'), 'Clean it all up{Enter}');
    const box = await screen.findByPlaceholderText('Tell Luna something mid-run...');
    await user.type(box, 'Stop at the next green and open the pull request{Enter}');

    expect(api.tellAgent).toHaveBeenCalledWith('1', 'Stop at the next green and open the pull request');
    expect(api.getChat).toHaveBeenCalledTimes(1);  // said to the run under way, not sent as a new message
    expect(box).toHaveValue('');
    expect(within(screen.getByRole('list', { name: 'Waiting to be read' })).getByText(/Stop at the next green/)).toBeInTheDocument();
  });
});

describe('secrets', () => {
  it('have their own button, which opens the window without going through the workflow menu', async () => {
    const user = userEvent.setup();
    renderHome();
    await screen.findByPlaceholderText('Message Luna...');

    await user.click(screen.getByRole('button', { name: 'Secrets and servers' }));

    expect(await screen.findByRole('dialog', { name: 'Secrets' })).toBeInTheDocument();
  });
});

// The same chat sits in the agents panel of a project in Code
describe('inside a project', () => {
  const lab = { projectId: 'p-1', projectName: 'lab', empty: <div>Nobody is in here</div> };
  const inLab = { id: 'f-2', path: 'C:\\Work\\lab', name: 'lab', missing: false, project_id: 'p-1' };

  function renderIn(agentIds: string[], onWorkHere = vi.fn().mockResolvedValue(undefined)) {
    render(<MemoryRouter initialEntries={['/code/p-1']}><Home place={{ ...lab, agentIds, onWorkHere }} /></MemoryRouter>);
    return onWorkHere;
  }

  it('offers only the agents that are let into the project', async () => {
    vi.mocked(api.getFolders).mockResolvedValue({ folders: [{ ...inLab, in_use: true }], max_folders: 1 });
    const user = userEvent.setup();
    renderIn(['2']);

    await screen.findByPlaceholderText('Message Miles...');
    await user.click(screen.getByRole('button', { name: /Miles/ }));

    expect(screen.queryByText('Luna')).not.toBeInTheDocument();
    expect(screen.queryByRole('status')).not.toBeInTheDocument();  // Miles is working in this project, so there is nothing to warn of
  });

  it('shows what it was given in place of the chat when no agent is in the project', async () => {
    renderIn([]);

    expect(await screen.findByText('Nobody is in here')).toBeInTheDocument();
    expect(screen.queryByTestId('chat')).not.toBeInTheDocument();
  });

  it('says when the agent is working somewhere else, and brings it here when asked', async () => {
    const shop = { id: 'f-1', path: '/home/joe/shop', name: 'shop', missing: false };
    vi.mocked(api.getFolders)
      .mockResolvedValueOnce({ folders: [{ ...shop, in_use: true }, { ...inLab, in_use: false }], max_folders: 1 })
      .mockResolvedValue({ folders: [{ ...shop, in_use: false }, { ...inLab, in_use: true }], max_folders: 1 });
    const user = userEvent.setup();
    const onWorkHere = renderIn(['1', '2']);

    const note = await screen.findByRole('status');

    expect(note).toHaveTextContent('Luna is working in shop right now, not in lab.');

    await user.click(within(note).getByRole('button', { name: 'Work here' }));

    expect(onWorkHere).toHaveBeenCalledWith('1');
    await vi.waitFor(() => expect(screen.queryByRole('status')).not.toBeInTheDocument());
  });
});

describe('inside a project, with a file open', () => {
  const lab = { projectId: 'p-1', projectName: 'lab', empty: null, agentIds: ['1'], onWorkHere: vi.fn() };

  beforeEach(() => {
    vi.mocked(api.getFolders).mockResolvedValue({ folders: [{ id: 'f-2', path: 'C:\\Work\\lab', name: 'lab', missing: false, project_id: 'p-1', in_use: true }], max_folders: 1 });
    vi.mocked(api.getChat).mockResolvedValue({ text: 'Line 10 sets the steps.', image: null, conversationId: 'c-1' });
  });

  it('says which file and line the agent is told about, and sends them with the message', async () => {
    const user = userEvent.setup();
    render(<MemoryRouter><Home place={{ ...lab, looking: { path: 'src/train.py', line: 10, selected: null, unsaved: true } }} /></MemoryRouter>);

    expect(await screen.findByText('src/train.py')).toBeInTheDocument();
    expect(screen.getByText('line 10')).toBeInTheDocument();

    await send(user, 'Luna', 'what do you think of line 10?');

    expect(vi.mocked(api.getChat).mock.calls[0][8]).toEqual({ path: 'src/train.py', line: 10, selected: null, unsaved: true });
  });

  it('says the lines that are selected, and nothing at all when no file is open', async () => {
    const shown = render(<MemoryRouter><Home place={{ ...lab, looking: { path: 'src/train.py', line: 9, selected: [4, 9], unsaved: false } }} /></MemoryRouter>);

    expect(await screen.findByText('lines 4 to 9')).toBeInTheDocument();

    shown.rerender(<MemoryRouter><Home place={{ ...lab, looking: null }} /></MemoryRouter>);

    expect(screen.queryByText('src/train.py')).not.toBeInTheDocument();
  });
});

describe('inside a project, pointing at things', () => {
  const lab = { projectId: 'p-1', projectName: 'lab', empty: null, agentIds: ['1'], onWorkHere: vi.fn() };
  const file = { kind: 'file' as const, label: 'src/train.py', path: 'src/train.py' };
  const changes = { kind: 'changes' as const, label: 'My changes' };

  function pointing(items: typeof file[] = []) {
    return { items, add: vi.fn(), remove: vi.fn(), clear: vi.fn(), find: vi.fn().mockResolvedValue([file, changes]) };
  }

  beforeEach(() => {
    vi.mocked(api.getFolders).mockResolvedValue({ folders: [{ id: 'f-2', path: 'C:\\Work\\lab', name: 'lab', missing: false, project_id: 'p-1', in_use: true }], max_folders: 1 });
    vi.mocked(api.getChat).mockResolvedValue({ text: 'It is needed.', image: null, conversationId: 'c-1' });
  });

  it('offers what matches an @ as it is typed, and points at the one picked', async () => {
    const user = userEvent.setup();
    const point = pointing();
    render(<MemoryRouter><Home place={{ ...lab, point }} /></MemoryRouter>);

    await user.type(await screen.findByPlaceholderText('Message Luna...'), 'is this needed @tra');

    expect(await screen.findByRole('option', { name: /src\/train\.py/ })).toBeInTheDocument();
    expect(point.find).toHaveBeenLastCalledWith('tra');

    await user.click(screen.getByRole('option', { name: /My changes/ }));

    expect(point.add).toHaveBeenCalledWith(changes);
    expect(screen.getByPlaceholderText('Message Luna...')).toHaveValue('is this needed ');  // the @ is taken out of the message
    expect(screen.queryByRole('listbox', { name: 'Point at' })).not.toBeInTheDocument();
  });

  it('takes the first one offered when Enter is pressed, and does not send the message', async () => {
    const user = userEvent.setup();
    const point = pointing();
    render(<MemoryRouter><Home place={{ ...lab, point }} /></MemoryRouter>);

    await user.type(await screen.findByPlaceholderText('Message Luna...'), '@tr');
    await screen.findByRole('option', { name: /src\/train\.py/ });
    await user.keyboard('{Enter}');

    expect(point.add).toHaveBeenCalledWith(file);
    expect(api.getChat).not.toHaveBeenCalled();
  });

  it('shows what is pointed at, sends it with the message and then lets it go', async () => {
    const user = userEvent.setup();
    const point = pointing([file]);
    render(<MemoryRouter><Home place={{ ...lab, point }} /></MemoryRouter>);

    expect(await screen.findByRole('listitem')).toHaveTextContent('src/train.py');

    await user.click(screen.getByRole('button', { name: 'Stop pointing at src/train.py' }));

    expect(point.remove).toHaveBeenCalledWith(0);

    await send(user, 'Luna', 'is this needed?');

    expect(vi.mocked(api.getChat).mock.calls[0][9]).toEqual([file]);
    expect(point.clear).toHaveBeenCalled();
  });

  it('sends a message the window asks for, once, with what it points at', async () => {
    const point = pointing();
    const ask = { id: 7, text: 'Review my changes.', context: [changes] };
    const shown = render(<MemoryRouter><Home place={{ ...lab, point, ask }} /></MemoryRouter>);

    await vi.waitFor(() => expect(api.getChat).toHaveBeenCalledTimes(1));
    expect(vi.mocked(api.getChat).mock.calls[0][0]).toBe('Review my changes.');
    expect(vi.mocked(api.getChat).mock.calls[0][9]).toEqual([changes]);
    expect(await screen.findByText('Review my changes.')).toBeInTheDocument();

    shown.rerender(<MemoryRouter><Home place={{ ...lab, point, ask }} /></MemoryRouter>);
    await screen.findByText('It is needed.');

    expect(api.getChat).toHaveBeenCalledTimes(1);  // the same request is not sent twice
  });

  it('asks for a plan first when that is ticked, and remembers the choice', async () => {
    const user = userEvent.setup();
    const shown = render(<MemoryRouter><Home place={{ ...lab }} /></MemoryRouter>);

    await user.click(await screen.findByRole('checkbox', { name: 'Plan first' }));
    await send(user, 'Luna', 'build the whole site');

    expect(vi.mocked(api.getChat).mock.calls[0][10]).toBe(true);

    shown.unmount();
    render(<MemoryRouter><Home place={{ ...lab }} /></MemoryRouter>);

    expect(await screen.findByRole('checkbox', { name: 'Plan first' })).toBeChecked();
    window.localStorage.removeItem('code-plan-first');
  });

  it('has no plan first outside a project', async () => {
    render(<MemoryRouter><Home /></MemoryRouter>);

    await screen.findByPlaceholderText('Message Luna...');

    expect(screen.queryByRole('checkbox', { name: 'Plan first' })).not.toBeInTheDocument();
  });
});
