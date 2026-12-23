import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { joinTerminal } from './terminal';
import * as api from './api';

vi.mock('./api', async importOriginal => ({ ...(await importOriginal<typeof import('./api')>()), getTerminals: vi.fn() }));

// Stands in for the browser's EventSource: the test says what arrives on it and when it drops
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

  say(message: object) {
    this.onmessage?.({ data: JSON.stringify(message) });
  }
}

const text = (bytes: Uint8Array) => new TextDecoder().decode(bytes);
const sent = () => vi.mocked(fetch).mock.calls.map(([url, init]) => [url, JSON.parse((init as RequestInit).body as string)]);

beforeEach(() => {
  FakeSource.made = [];
  vi.stubGlobal('EventSource', FakeSource);
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true }));
  vi.mocked(api.getTerminals).mockReset();
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe('joinTerminal', () => {
  it('hands on what the terminal prints, byte for byte', () => {
    const printed: string[] = [];
    joinTerminal('p-1', 't-1', bytes => printed.push(text(bytes)), () => {});

    expect(FakeSource.made[0].url).toBe('/api/projects/p-1/terminals/t-1/stream?after=0');

    FakeSource.made[0].say({ at: 5, data: btoa('PS> ') });
    FakeSource.made[0].say({ at: 9, data: btoa(String.fromCharCode(0xc3, 0xa9)) });  // é, as the two bytes it is sent as

    expect(printed).toEqual(['PS> ', 'é']);
  });

  it('listens again from where it got to when the connection drops, so nothing is shown twice or missed', async () => {
    vi.useFakeTimers();
    vi.mocked(api.getTerminals).mockResolvedValue({ terminals: [{ id: 't-1', name: 'sh', number: 1, kept: false, ended: false }], shells: [] });
    joinTerminal('p-1', 't-1', () => {}, () => {});

    FakeSource.made[0].say({ at: 120, data: btoa('x') });
    FakeSource.made[0].onerror?.();
    await vi.advanceTimersByTimeAsync(1000);

    expect(FakeSource.made[0].closed).toBe(true);
    expect(FakeSource.made[1].url).toBe('/api/projects/p-1/terminals/t-1/stream?after=120');
  });

  it('says the terminal ended when its shell ends, once, and stops listening', () => {
    const ended = vi.fn();
    joinTerminal('p-1', 't-1', () => {}, ended);

    FakeSource.made[0].say({ ended: true, code: 0 });
    FakeSource.made[0].say({ ended: true, code: 0 });

    expect(ended).toHaveBeenCalledTimes(1);
    expect(ended).toHaveBeenCalledWith(0, false);
    expect(FakeSource.made[0].closed).toBe(true);
  });

  it('says the terminal ended when the connection drops and the terminal is no longer there', async () => {
    vi.mocked(api.getTerminals).mockResolvedValue({ terminals: [], shells: [] });
    const ended = vi.fn();
    joinTerminal('p-1', 't-1', () => {}, ended);

    FakeSource.made[0].onerror?.();
    await vi.waitFor(() => expect(ended).toHaveBeenCalledWith(null, true));

    expect(FakeSource.made).toHaveLength(1);
  });

  it('sends what is typed one request at a time, so it arrives in the order it was typed', async () => {
    let arrive: (value: { ok: boolean }) => void = () => {};
    vi.mocked(fetch).mockImplementationOnce(() => new Promise(resolve => { arrive = resolve as typeof arrive; }));
    const joined = joinTerminal('p-1', 't-1', () => {}, () => {});

    joined.send('l');
    joined.send('s');
    joined.send('\r');

    expect(sent()).toEqual([['/api/projects/p-1/terminals/t-1/input', { data: 'l' }]]);  // the rest waits for the first to arrive

    arrive({ ok: true });
    await vi.waitFor(() => expect(fetch).toHaveBeenCalledTimes(2));

    expect(sent()[1]).toEqual(['/api/projects/p-1/terminals/t-1/input', { data: 's\r' }]);
  });

  it('tells the shell its new size, and nothing more once it has left', () => {
    const joined = joinTerminal('p-1', 't-1', () => {}, () => {});

    joined.resize(120, 30);
    joined.leave();
    joined.resize(80, 24);
    joined.send('x');

    expect(sent()).toEqual([['/api/projects/p-1/terminals/t-1/size', { cols: 120, rows: 30 }]]);
    expect(FakeSource.made[0].closed).toBe(true);
  });
});
