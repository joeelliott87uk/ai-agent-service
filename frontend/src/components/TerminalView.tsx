import { useEffect, useRef, useState } from 'react';
import { sendToChat, terminalBlock } from '../sendToChat';
import ContextMenu from './ContextMenu';
import { FitAddon } from '@xterm/addon-fit';
import { Terminal, type ITheme } from '@xterm/xterm';
import '@xterm/xterm/css/xterm.css';
import { remember } from '../history';
import { joinTerminal, linksIn, replayGuard, type Joined } from '../terminal';

// What draws a terminal is xterm.js, the same as in VS Code. It is loaded from this app's own files, and only when a
// terminal is first shown.

// The sixteen colours programs print in, picked to be readable on the page's white. "White" text would vanish on it,
// so it is a grey
const LIGHT: ITheme = {
    background: '#ffffff', foreground: '#111111', cursor: '#111111', cursorAccent: '#ffffff', selectionBackground: '#cfdcec',
    black: '#111111', red: '#b42318', green: '#1a7f37', yellow: '#8a6100', blue: '#0b57d0', magenta: '#8250df', cyan: '#0f7b8a', white: '#6e6e6e',
    brightBlack: '#555555', brightRed: '#d1242f', brightGreen: '#1f883d', brightYellow: '#9a6700', brightBlue: '#0969da', brightMagenta: '#a475f9', brightCyan: '#1b9aaa', brightWhite: '#8c8c8c',
};
const DARK: ITheme = { background: '#1e1e1e', foreground: '#d4d4d4', cursor: '#d4d4d4', cursorAccent: '#1e1e1e', selectionBackground: '#264f78' };

// Keys the window keeps for itself while a terminal has the cursor: showing and hiding panels, finding a file, the
// list of commands and saving. They are not sent to the shell
const WINDOW_KEYS = new Set(['b', 'j', 'p', 's']);

type TerminalViewProps = {
    projectId: string;
    id: string;
    name?: string;  // what its tab says, to say where a block sent to the chat came from
    dark: boolean;
    fontSize: number;
    put?: { text: string } | null;  // a command to put at the prompt, such as one picked from the ones run before
    kept?: boolean;  // it ran one command and stays after it: what it printed can still be read, and it says how it ended
    onEnded: (gone: boolean) => void;  // its shell ended, or with gone true it was closed somewhere else and is no longer there
};

export default function TerminalView({ projectId, id, name = 'Terminal', dark, fontSize, put, kept, onEnded }: TerminalViewProps) {
    const [menu, setMenu] = useState<{ x: number; y: number; selected: string } | null>(null);  // the menu on a right click, and what was selected then
    const named = useRef(name);

    named.current = name;
    const host = useRef<HTMLDivElement>(null);
    const shown = useRef<{ terminal: Terminal; joined: Joined; fit: () => void } | null>(null);
    const ended = useRef(onEnded);

    ended.current = onEnded;

    useEffect(() => {
        const terminal = new Terminal({
            fontFamily: 'ui-monospace, SFMono-Regular, Menlo, Consolas, monospace', fontSize, theme: dark ? DARK : LIGHT, cursorBlink: true, scrollback: 10000,
            allowProposedApi: true,  // for the lines drawn between one command and the next
        });
        const fitter = new FitAddon();
        const joined = joinTerminal(projectId, id, (bytes, old) => guard.print(terminal, bytes, old), (code, gone) => {
            if (kept && !gone) terminal.write(`\r\n\x1b[2m[ended${code ? ` with code ${code}` : ''}]\x1b[0m\r\n`);

            ended.current(gone);
        }, ran => remember(projectId, ran));
        const guard = replayGuard(text => joined.send(text));  // so answers to old output are not typed into the shell
        let ended_with: number | null = null;  // how the command before this prompt ended, once one has

        // A shell that marks its prompts gets a line drawn above each one, so every command and what it printed stand
        // apart as a block. The line is red when the command before it failed
        terminal.parser.registerOscHandler(133, said => {
            if (said.startsWith('D')) {
                ended_with = Number(said.split(';')[1]) || 0;
            } else if (said === 'A' && ended_with !== null) {
                const failed = ended_with !== 0;
                const line = terminal.registerDecoration({ marker: terminal.registerMarker(0), width: terminal.cols, layer: 'bottom' });

                line?.onRender(drawn => drawn.classList.add('terminalBlock', ...(failed ? ['failed'] : [])));
            }

            return true;
        });
        terminal.parser.registerOscHandler(633, () => true);  // the command itself, which is read where it arrives and draws nothing
        let told = '';

        // Makes the terminal as many columns and rows as fit in its panel, and tells the shell when that changes
        function fit() {
            if (!host.current || host.current.clientWidth === 0 || host.current.clientHeight === 0) return;

            fitter.fit();

            if (`${terminal.cols}x${terminal.rows}` !== told) {
                told = `${terminal.cols}x${terminal.rows}`;
                joined.resize(terminal.cols, terminal.rows);
            }
        }

        terminal.loadAddon(fitter);
        terminal.open(host.current!);
        terminal.onData(guard.typed);
        // A web address a program prints, such as the one a server says it is running at, opens on a click
        terminal.registerLinkProvider({
            provideLinks(row, done) {
                const text = terminal.buffer.active.getLine(row - 1)?.translateToString(true) ?? '';

                done(linksIn(text).map(link => ({
                    text: link.url,
                    range: { start: { x: link.start + 1, y: row }, end: { x: link.end, y: row } },
                    activate: () => { window.open(link.url, '_blank', 'noopener'); },
                })));
            },
        });
        terminal.attachCustomKeyEventHandler(e => {
            if (e.type !== 'keydown' || !(e.ctrlKey || e.metaKey)) return true;

            const key = e.key.toLowerCase();

            if (key === 'l' && e.shiftKey) {  // Ctrl+Shift+L sends what is selected to the chat, the same as in the editor
                const block = terminalBlock(id, named.current, terminal.getSelection());

                if (block) sendToChat(block);
                e.preventDefault();
                return false;
            }

            if (key === 'c' && terminal.hasSelection()) {  // with something selected Ctrl+C copies it. With nothing selected it stops what is running
                navigator.clipboard?.writeText(terminal.getSelection()).catch(() => {});
                terminal.clearSelection();
                e.preventDefault();
                return false;
            }

            return !(key === 'v' || WINDOW_KEYS.has(key));  // Ctrl+V is left to the browser, which pastes
        });

        const watch = new ResizeObserver(fit);

        watch.observe(host.current!);
        fit();
        terminal.focus();
        shown.current = { terminal, joined, fit };

        return () => {
            shown.current = null;
            watch.disconnect();
            joined.leave();
            terminal.dispose();
        };
    }, [projectId, id]);

    // The owner's settings, as soon as they change
    useEffect(() => {
        if (!shown.current) return;

        shown.current.terminal.options.theme = dark ? DARK : LIGHT;
        shown.current.terminal.options.fontSize = fontSize;
        shown.current.fit();
    }, [dark, fontSize]);

    useEffect(() => {
        if (!put || !shown.current) return;

        shown.current.joined.send(put.text);
        shown.current.terminal.focus();
    }, [put]);

    const block = menu ? terminalBlock(id, name, menu.selected) : null;

    return (
        <>
            <div ref={host} className="terminalHost" data-testid="terminal" onContextMenu={e => { e.preventDefault(); setMenu({ x: e.clientX, y: e.clientY, selected: shown.current?.terminal.getSelection() ?? '' }); }} />
            {menu && (
                <ContextMenu at={menu} onClose={() => setMenu(null)} items={[
                    { name: 'Send to chat', keys: 'Ctrl+Shift+L', disabled: !block, run: () => block && sendToChat(block) },
                    { name: 'Copy', keys: 'Ctrl+C', disabled: !menu.selected, run: () => { navigator.clipboard?.writeText(menu.selected).catch(() => {}); } },
                    { name: 'Paste', keys: 'Ctrl+V', run: () => { navigator.clipboard?.readText().then(text => shown.current?.terminal.paste(text)).catch(() => {}); shown.current?.terminal.focus(); } },
                    { name: 'Select all', run: () => shown.current?.terminal.selectAll() },
                ]} />
            )}
        </>
    );
}
