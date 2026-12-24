import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { joinTerminal, readRan, replayGuard } from './terminal';
import { recall, remember } from './history';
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
  window.sessionStorage.clear();
  window.localStorage.clear();
  FakeSource.made = [];
  vi.stubGlobal('EventSource', FakeSource);
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true }));
  vi.mocked(api.getTerminals).mockReset();
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe('answers a terminal gives to what the shell asks', () => {
  // A drawn terminal, as far as this goes: it answers "what are you?" by typing, and says when it has drawn a piece
  function drawn(typed: (text: string) => void) {
    const waiting: (() => void)[] = [];

    return {
      write(bytes: Uint8Array, done?: () => void) {
        if (text(bytes).includes('\x1b[c')) typed('\x1b[?1;2c');
        if (done) waiting.push(done);
      },
      finish: () => waiting.splice(0).forEach(done => done()),
    };
  }

  it('are passed on for new output, and held back while old output is drawn again', () => {
    const sent: string[] = [];
    const guard = replayGuard(said => sent.push(said));
    const terminal = drawn(guard.typed);
    const asks = new TextEncoder().encode('\x1b[cPS> ');

    guard.print(terminal, asks, false);  // the shell has just started

    expect(sent).toEqual(['\x1b[?1;2c']);

    guard.print(terminal, asks, true);  // the page was reloaded, and the same output is drawn again
    guard.typed('x');  // nothing typed lands in the shell until the old part is drawn

    expect(sent).toEqual(['\x1b[?1;2c']);

    terminal.finish();
    guard.typed('ls');

    expect(sent).toEqual(['\x1b[?1;2c', 'ls']);
  });
});

describe('joinTerminal', () => {
  it('says which output is old, as the server marks it', () => {
    const printed: [string, boolean][] = [];
    joinTerminal('p-1', 't-1', (bytes, old) => printed.push([text(bytes), old]), () => {});

    FakeSource.made[0].say({ at: 4, data: btoa('PS> '), old: true });
    FakeSource.made[0].say({ at: 6, data: btoa('ls') });

    expect(printed).toEqual([['PS> ', true], ['ls', false]]);
  });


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

const said = (command: string, code: number) => `\x1b]633;E;${command}\x07\x1b]133;D;${code}\x07\x1b]133;A\x07`;

describe('the commands a shell says it ran', () => {
  it('are found in what it printed, with how each ended', () => {
    const found = readRan('', `hi\r\n${said('echo hi', 0)}PS> ls nope\r\n${said('ls nope', 2)}PS> `);

    expect(found).toEqual({ ran: [{ command: 'echo hi', code: 0 }, { command: 'ls nope', code: 2 }], carry: '' });
  });

  it('are read back as they were typed: more than one line, and backslashes', () => {
    expect(readRan('', said('cd C:\\\\Work\\necho done', 0)).ran).toEqual([{ command: 'cd C:\\Work\necho done', code: 0 }]);
  });

  it('are still found when one arrives in two pieces', () => {
    const whole = said('npm run dev', 1);
    const first = readRan('', `out\r\n${whole.slice(0, 14)}`);

    expect(first.ran).toEqual([]);
    expect(readRan(first.carry, whole.slice(14)).ran).toEqual([{ command: 'npm run dev', code: 1 }]);
  });

  it('are told once each, and not again when the page comes back and is shown the same text', () => {
    const ran = vi.fn();
    joinTerminal('p-1', 't-1', () => {}, () => {}, ran).leave;

    FakeSource.made[0].say({ at: 40, data: btoa(said('echo hi', 0)) });
    expect(ran).toHaveBeenCalledTimes(1);

    joinTerminal('p-1', 't-1', () => {}, () => {}, ran);  // the page was reloaded: the same terminal, shown from the start again
    FakeSource.made[1].say({ at: 40, data: btoa(said('echo hi', 0)) });
    FakeSource.made[1].say({ at: 80, data: btoa(said('git status', 0)) });

    expect(ran.mock.calls.map(([one]) => one.command)).toEqual(['echo hi', 'git status']);
  });

  it('are kept for the project, newest last, the same one twice in a row only once', () => {
    remember('p-1', { command: 'npm install', code: 0 }, 1);
    remember('p-1', { command: 'npm run dev', code: 1 }, 2);
    remember('p-1', { command: 'npm run dev', code: 0 }, 3);
    remember('p-1', { command: '   ', code: 0 }, 4);
    remember('p-2', { command: 'ls', code: 0 }, 5);

    expect(recall('p-1')).toEqual([{ command: 'npm install', code: 0, when: 1 }, { command: 'npm run dev', code: 0, when: 3 }]);
  });
});

describe('web addresses in what a terminal printed', () => {
  it('finds each one and where it is, without what follows it in a sentence', async () => {
    const { linksIn } = await import('./terminal');

    expect(linksIn('  ➜  Local:   http://localhost:5175/')).toEqual([{ start: 14, end: 36, url: 'http://localhost:5175/' }]);
    expect(linksIn('Uvicorn running on http://127.0.0.1:53411 (Press CTRL+C to quit)').map(link => link.url)).toEqual(['http://127.0.0.1:53411']);
    expect(linksIn('See https://example.com/docs). And "https://a.dev/x?y=1", ok').map(link => link.url)).toEqual(['https://example.com/docs', 'https://a.dev/x?y=1']);
    expect(linksIn('nothing here, not even http:// alone')).toEqual([]);
  });
});
