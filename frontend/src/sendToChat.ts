import type { Pointed } from './api';

// Sending a block of something to the chat: lines selected in the editor, or text selected in a terminal. Whatever
// shows the block says so with this, and the Code window puts it with the next message to the agent
export const SEND_TO_CHAT = 'code:send-to-chat';
export const MOST_SENT = 8000;  // more than this is cut, the end kept: in a terminal the end is where the error is

export function sendToChat(item: Pointed) {
    window.dispatchEvent(new CustomEvent<Pointed>(SEND_TO_CHAT, { detail: item }));
}

// What was selected in a terminal, as something to point an agent at
export function terminalBlock(id: string, name: string, selected: string): Pointed | null {
    const text = selected.replace(/\r/g, '').replace(/[ \t]+$/gm, '').trim();

    if (!text) return null;

    const lines = text.split('\n');
    const start = lines[0].length > 28 ? `${lines[0].slice(0, 28)}…` : lines[0];

    return { kind: 'terminal', label: `${name}: ${start}${lines.length > 1 ? ` (+${lines.length - 1} lines)` : ''}`, terminal: id, text: text.slice(-MOST_SENT) };
}
