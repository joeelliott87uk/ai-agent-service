import { afterEach, describe, expect, it, vi } from 'vitest';
import { createAgent, deleteWorkflow, getChat, getWorkflows, saveWorkflow, getConversation, getCurrency, getEstimate, getSuggestion, mediaUrl, money, resumeChat, roundMoney, setCurrency } from './api';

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

describe('money', () => {
  afterEach(() => setCurrency({ code: 'USD', rate: 1 }));

  it('shows every cost to the penny, in dollars by default', () => {
    expect(money(0)).toBe('$0.00');
    expect(money(0.004)).toBe('<$0.01');
    expect(money(0.0412)).toBe('$0.04');
    expect(money(0.14)).toBe('$0.14');
    expect(money(1)).toBe('$1.00');
    expect(money(1234.5)).toBe('$1,234.50');
  });

  it('converts to the currency the service is set to', () => {
    setCurrency({ code: 'GBP', rate: 0.75 });

    expect(money(0.14)).toBe('£0.11');
    expect(money(0.004)).toBe('<£0.01');
    expect(roundMoney(20)).toBe('£15');
  });

  it('shows a round figure without pennies and any other with them', () => {
    expect(roundMoney(20)).toBe('$20');
    expect(roundMoney(2.5)).toBe('$2.50');

    setCurrency({ code: 'GBP', rate: 0.76848 });

    expect(roundMoney(20)).toBe('£15.37');
  });

  it('falls back to dollars for a currency code the browser does not know', () => {
    setCurrency({ code: 'not-a-code', rate: 2 });

    expect(money(0.14)).toBe('$0.14');
  });

  it('loads the currency from the server', async () => {
    const fetchMock = respond(200, { code: 'GBP', rate: 0.75 });

    expect(await getCurrency()).toEqual({ code: 'GBP', rate: 0.75 });
    expect(fetchMock).toHaveBeenCalledWith('/api/currency');

    respond(500, {});
    await expect(getCurrency()).rejects.toThrow('Could not load the currency');
  });
});

describe('getEstimate and getSuggestion', () => {
  const estimate = { dollars: 0.2, high: 0.3, basis: '3 earlier jobs', runs: 3, cap: 20, price_is_a_guess: false };

  it('asks for the estimate of one agent', async () => {
    const fetchMock = respond(200, estimate);

    expect(await getEstimate('agent-1')).toEqual(estimate);
    expect(fetchMock).toHaveBeenCalledWith('/api/agents/agent-1/estimate');
  });

  it('asks for a suggestion for a size of job', async () => {
    const fetchMock = respond(200, { pick: null, confident: false, basis: 'No benchmark runs yet.' });

    expect((await getSuggestion('medium')).pick).toBeNull();
    expect(fetchMock).toHaveBeenCalledWith('/api/bench/suggest?size=medium');
  });

  it('fails clearly when the server says no', async () => {
    respond(404, { detail: 'Agent not found' });
    await expect(getEstimate('nope')).rejects.toThrow('Could not estimate the cost');

    respond(500, {});
    await expect(getSuggestion('small')).rejects.toThrow('Could not get a suggestion');
  });
});

describe('workflows', () => {
  const workflow = { name: 'Ship it', description: '', scope: null, phases: [{ name: 'Plan', instructions: 'Plan it.', gate: 'none' as const, command: null }] };

  it('lists, creates, changes and deletes them', async () => {
    let fetchMock = respond(200, [{ ...workflow, id: 'w-1' }]);
    expect((await getWorkflows())[0].id).toBe('w-1');
    expect(fetchMock).toHaveBeenCalledWith('/api/workflows');

    fetchMock = respond(201, { ...workflow, id: 'w-2' });
    expect((await saveWorkflow(workflow)).id).toBe('w-2');
    expect(fetchMock.mock.calls[0][0]).toBe('/api/workflows');
    expect(fetchMock.mock.calls[0][1].method).toBe('POST');
    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toEqual(workflow);

    fetchMock = respond(200, { ...workflow, id: 'w-2' });
    await saveWorkflow(workflow, 'w-2');
    expect(fetchMock.mock.calls[0][0]).toBe('/api/workflows/w-2');
    expect(fetchMock.mock.calls[0][1].method).toBe('PUT');

    fetchMock = respond(200, null);
    await deleteWorkflow('w-2');
    expect(fetchMock).toHaveBeenCalledWith('/api/workflows/w-2', { method: 'DELETE' });
  });

  it('says why a workflow could not be saved', async () => {
    respond(422, { detail: 'every phase needs its own name' });

    await expect(saveWorkflow(workflow)).rejects.toThrow('every phase needs its own name');
  });

  it('starts a chat on a workflow and brings back where the run got to', async () => {
    const state = { name: 'Ship it', phase: 1, phases: 2, finished: false, current: 'Build' };
    const fetchMock = sequence(started, finished({ response: 'ok', image: null, conversation_id: 'c-1', workflow: state }));

    const reply = await getChat('go', 'agent-1', null, [], 'w-1', 50);

    expect(JSON.parse(fetchMock.mock.calls[0][1].body).workflow_id).toBe('w-1');
    expect(JSON.parse(fetchMock.mock.calls[0][1].body).max_changed_lines).toBe(50);
    expect(reply.workflow).toEqual(state);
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
