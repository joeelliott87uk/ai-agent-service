// Keep in step with MAX_HISTORY_MESSAGES in backend/app/api/chat.py
export const MAX_HISTORY_MESSAGES = 100;

export function trimHistory<T extends { role: string }>(history: T[]): T[] {
    const recent = history.slice(-MAX_HISTORY_MESSAGES);
    const firstUser = recent.findIndex(m => m.role === 'user');

    return firstUser === -1 ? [] : recent.slice(firstUser);
}
