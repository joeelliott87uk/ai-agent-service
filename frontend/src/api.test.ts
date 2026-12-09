import { afterEach, describe, expect, it, vi } from 'vitest';
import { createAgent, getChat, mediaUrl } from './api';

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
  it('sends the agent id and history with the message', async () => {
    const fetchMock = respond(200, { response: 'hello', image: null });

    const reply = await getChat('hi', [{ role: 'user', content: 'earlier' }], 'agent-1');

    expect(reply).toEqual({ text: 'hello', image: null });
    const body = JSON.parse(fetchMock.mock.calls[0][1].body);
    expect(body).toEqual({ message: 'hi', history: [{ role: 'user', content: 'earlier' }], agent_id: 'agent-1' });
  });

  it('explains when a message is too long', async () => {
    respond(422, { detail: [{ type: 'string_too_long' }] });

    await expect(getChat('x', [])).rejects.toThrow('That message is too long to send.');
  });

  it('passes on the reason the backend gives', async () => {
    respond(422, { detail: 'gone-model is not available' });

    await expect(getChat('x', [], 'agent-1')).rejects.toThrow('gone-model is not available');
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