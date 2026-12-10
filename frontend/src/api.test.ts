import { afterEach, describe, expect, it, vi } from 'vitest';
import { createAgent, getChat, getConversation, mediaUrl, resumeChat } from './api';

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

function sequence(...responses: Array<[number, unknown]>) {
  const fetchMock = vi.fn();
  for (const [status, body] of responses) {
    fetchMock.mockResolvedValueOnce(new Response(JSON.stringify(body), { status }));
  }
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function finished(result: object): [number, unknown] {
  return [200, { status: 'done', message: 'x', conversation_id: null, result }];
}

const started: [number, unknown] = [202, { job_id: 'j-1' }];

describe('getChat', () => {
  it('starts the run on the server, then follows it to the reply', async () => {
    const fetchMock = sequence(started, finished({ response: 'hello', image: null, conversation_id: 'c-1' }));

    const reply = await getChat('hi', 'agent-1', 'c-1');

    expect(reply).toEqual({ text: 'hello', image: null, conversationId: 'c-1' });
    expect(fetchMock.mock.calls[0][0]).toBe('/api/chat/start');
    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toEqual({ message: 'hi', agent_id: 'agent-1', conversation_id: 'c-1' });
    expect(fetchMock.mock.calls[1][0]).toBe('/api/agents/agent-1/job');
  });

  it('starts a new conversation when none is given', async () => {
    const fetchMock = sequence(started, finished({ response: 'hello', image: null, conversation_id: 'c-2' }));

    await getChat('hi', 'agent-1', null);

    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toEqual({ message: 'hi', agent_id: 'agent-1' });
  });

  it('sends pictures along with the message', async () => {
    const fetchMock = sequence(started, finished({ response: 'a cat', image: null, conversation_id: 'c-1' }));

    await getChat('what is this?', 'agent-1', null, ['AAAA']);

    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toEqual({
      message: 'what is this?', agent_id: 'agent-1', images: ['AAAA'],
    });
  });

  it('keeps the work log that came with the reply', async () => {
    const log = { seconds: 3, steps: 1, events: [] };
    sequence(started, finished({ response: 'ok', image: null, conversation_id: 'c-1', log }));

    expect((await getChat('hi', 'agent-1', null)).log).toEqual(log);
  });

  it('explains when a message is too long', async () => {
    sequence([422, { detail: [{ type: 'string_too_long' }] }]);

    await expect(getChat('x', 'agent-1', null)).rejects.toThrow('That message is too long to send.');
  });

  it('passes on the reason the backend gives when it will not start', async () => {
    sequence([409, { detail: 'This agent is already working on something.' }]);

    await expect(getChat('x', 'agent-1', null)).rejects.toThrow('This agent is already working on something.');
  });

  it('passes on the reason a run failed', async () => {
    sequence(started, [200, { status: 'failed', message: 'x', conversation_id: null, error: 'gone-model is not available' }]);

    await expect(getChat('x', 'agent-1', null)).rejects.toThrow('gone-model is not available');
  });
});

describe('resumeChat', () => {
  const running: [number, unknown] = [200, { status: 'running', message: 'x', conversation_id: null }];

  it('keeps following a run until it finishes', async () => {
    const fetchMock = sequence(running, running, finished({ response: 'done', image: null, conversation_id: 'c-1' }));

    const reply = await resumeChat('agent-1', 0);

    expect(reply.text).toBe('done');
    expect(fetchMock).toHaveBeenCalledTimes(3);
  });

  it('carries on through a dropped connection instead of losing the reply', async () => {
    const fetchMock = vi.fn()
      .mockRejectedValueOnce(new TypeError('network down'))
      .mockResolvedValueOnce(new Response(JSON.stringify(finished({ response: 'back', image: null, conversation_id: 'c-1' })[1])));
    vi.stubGlobal('fetch', fetchMock);

    expect((await resumeChat('agent-1', 0)).text).toBe('back');
  });

  it('says so when the server has no record of the run, as after a restart', async () => {
    sequence([200, { status: 'none' }]);

    await expect(resumeChat('agent-1', 0)).rejects.toThrow('The server restarted');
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