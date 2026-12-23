import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import * as api from './api';
import type { Activity, Approval } from './api';
import { watchAgent, type Live } from './live';

vi.mock('./api', async importOriginal => ({
  ...(await importOriginal<typeof import('./api')>()),
  getApprovals: vi.fn(),
  getActivity: vi.fn(),
}));

// What the browser gives the page to listen with, as far as the page uses it
class FakeSource {
  static made: FakeSource[] = [];
  onmessage: ((event: { data: string }) => void) | null = null;
  onerror: (() => void) | null = null;
  closed = false;

  constructor(public url: string) {
    FakeSource.made.push(this);
  }

  close() {
    this.closed = true;
  }

  send(live: unknown) {
    this.onmessage?.({ data: typeof live === 'string' ? live : JSON.stringify(live) });
  }
}

const working: Activity = { running: true, steps: 1, tool: 'read_file', detail: 'notes.md', seconds: 3, events: [] };
const question: Approval = { id: 'a-1', tool: 'run_command', arguments: { command: 'npm test' } };

async function settle() {
  await vi.advanceTimersByTimeAsync(0);
}

beforeEach(() => {
  vi.useFakeTimers();
  FakeSource.made = [];
  vi.mocked(api.getApprovals).mockResolvedValue([question]);
  vi.mocked(api.getActivity).mockResolvedValue(working);
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe('watchAgent', () => {
  it('listens to the server and does not ask while it is being told', async () => {
    vi.stubGlobal('EventSource', FakeSource);
    const seen: Live[] = [];
    const stop = watchAgent('7', live => seen.push(live), 800);

    expect(FakeSource.made.map(source => source.url)).toEqual(['/api/agents/7/stream']);

    FakeSource.made[0].send({ activity: working, approvals: [question], job: { status: 'running' } });
    await vi.advanceTimersByTimeAsync(5000);

    expect(seen).toEqual([{ activity: working, approvals: [question] }]);
    expect(api.getApprovals).not.toHaveBeenCalled();
    expect(api.getActivity).not.toHaveBeenCalled();

    stop();

    expect(FakeSource.made[0].closed).toBe(true);
  });

  it('asks the old way while the connection is down and stops asking once it is back', async () => {
    vi.stubGlobal('EventSource', FakeSource);
    const seen: Live[] = [];
    const stop = watchAgent('7', live => seen.push(live), 800);

    FakeSource.made[0].onerror?.();
    await settle();

    expect(seen).toEqual([{ approvals: [question] }, { activity: working }]);

    FakeSource.made[0].onerror?.();  // a second error while already asking starts nothing new
    await vi.advanceTimersByTimeAsync(800);

    expect(api.getApprovals).toHaveBeenCalledTimes(2);

    FakeSource.made[0].send({ activity: { ...working, steps: 2 }, approvals: [] });
    await vi.advanceTimersByTimeAsync(5000);

    expect(api.getApprovals).toHaveBeenCalledTimes(2);
    expect(seen[seen.length - 1]).toEqual({ activity: { ...working, steps: 2 }, approvals: [] });

    stop();
  });

  it('asks every so often in a browser that cannot listen', async () => {
    vi.stubGlobal('EventSource', undefined);
    const seen: Live[] = [];
    const stop = watchAgent('7', live => seen.push(live), 800);

    await settle();
    await vi.advanceTimersByTimeAsync(1600);

    expect(api.getApprovals).toHaveBeenCalledTimes(3);
    expect(api.getActivity).toHaveBeenCalledTimes(3);

    stop();
    await vi.advanceTimersByTimeAsync(5000);

    expect(api.getApprovals).toHaveBeenCalledTimes(3);
  });

  it('carries on when one check fails or a message arrives broken', async () => {
    vi.stubGlobal('EventSource', FakeSource);
    vi.mocked(api.getApprovals).mockRejectedValue(new Error('offline'));
    const seen: Live[] = [];
    const stop = watchAgent('7', live => seen.push(live), 800);

    FakeSource.made[0].send('{"activity": ');
    FakeSource.made[0].onerror?.();
    await settle();

    expect(seen).toEqual([{ activity: working }]);

    stop();
  });

  it('says nothing more once it has been stopped', async () => {
    vi.stubGlobal('EventSource', FakeSource);
    const seen: Live[] = [];
    const stop = watchAgent('7', live => seen.push(live), 800);

    stop();
    FakeSource.made[0].send({ activity: working, approvals: [] });
    FakeSource.made[0].onerror?.();
    await vi.advanceTimersByTimeAsync(5000);

    expect(seen).toEqual([]);
    expect(api.getApprovals).not.toHaveBeenCalled();
  });
});
