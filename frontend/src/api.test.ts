import { afterEach, describe, expect, it, vi } from 'vitest';
import { createAgent, getChat, getConversation, mediaUrl } from './api';

function respond(status: number, body: unknown) {
  const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify(body), { status }));
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('mediaUrl', () => {
  it('routes uploaded media through the API proxy and leaves other urls alone', () => {
    expect(mediaUrl('/media/headshots/a.png')).toBe('/api/media/headshots/a.png');
    expect(mediaUrl('https://example.com/a.png')).toBe('https://example.com/a.png');
  });
});

describe('getChat', () => {
  it('sends the agent and conversation with the message, and no history', async () => {
    const fetchMock = respond(200, { response: 'hello', image: null, conversation_id: 'c-1' });

    const reply = await getChat('hi', 'agent-1', 'c-1');

    expect(reply).toEqual({ text: 'hello', image: null, conversationId: 'c-1' });
    const body = JSON.parse(fetchMock.mock.calls[0][1].body);
    expect(body).toEqual({ message: 'hi', agent_id: 'agent-1', conversation_id: 'c-1' });
  });

  it('starts a new conversation when none is given', async () => {
    const fetchMock = respond(200, { response: 'hello', image: null, conversation_id: 'c-2' });

    await getChat('hi', 'agent-1', null);

    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toEqual({ message: 'hi', agent_id: 'agent-1' });
  });

  it('sends pictures along with the message', async () => {
    const fetchMock = respond(200, { response: 'a cat', image: null, conversation_id: 'c-1' });

    await getChat('what is this?', 'agent-1', null, ['AAAA']);

    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toEqual({
      message: 'what is this?', agent_id: 'agent-1', images: ['AAAA'],
    });
  });

  it('explains when a message is too long', async () => {
    respond(422, { detail: [{ type: 'string_too_long' }] });

    await expect(getChat('x', 'agent-1', null)).rejects.toThrow('That message is too long to send.');
  });

  it('passes on the reason the backend gives', async () => {
    respond(422, { detail: 'gone-model is not available' });

    await expect(getChat('x', 'agent-1', null)).rejects.toThrow('gone-model is not available');
  });
});

describe('getConversation', () => {
  it('fails clearly when the chat cannot be opened', async () => {
    respond(404, { detail: 'Conversation not found' });

    await expect(getConversation('missing')).rejects.toThrow('Could not open that chat');
  });
});

describe('createAgent', () => {
  it('surfaces the backend error message', async () => {
    respond(422, { detail: 'nope is not a chat model' });

    await expect(createAgent({
      name: 'A', description: '', gender: 'female', model_id: 'nope',
      voice_id: null, headshot: '', system_prompt: 'x',
    })).rejects.toThrow('nope is not a chat model');
  });
});