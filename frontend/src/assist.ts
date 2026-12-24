// A model's help inside the editor. Asking costs money each time, so a suggestion is asked for only once typing has
// paused, never twice for the same place, and a question that is no longer wanted is dropped before it is sent.

export const PAUSE_MS = 600;  // how long typing must stop before a suggestion is asked for
const LEAST_BEFORE = 3;  // with less than this before the cursor there is nothing to go on

export type Ask = (before: string, after: string, signal: AbortSignal) => Promise<string>;
export type Gone = { isCancellationRequested: boolean; onCancellationRequested?: (heard: () => void) => unknown };

// Returns the function the editor calls each time it wants a suggestion. It answers with the model's words, or with
// nothing when the editor has moved on, when there is too little to go on, or when the model could not be asked
export function suggester(ask: Ask, pause = PAUSE_MS) {
    let last: { before: string; after: string; text: string } | null = null;
    let failedAt = 0;

    return async function suggest(before: string, after: string, gone: Gone): Promise<string> {
        if (before.trim().length < LEAST_BEFORE) return '';
        if (last && last.before === before && last.after === after) return last.text;
        if (Date.now() - failedAt < 30_000) return '';  // the model could not be asked a moment ago: typing on does not keep trying

        await new Promise(done => setTimeout(done, pause));

        if (gone.isCancellationRequested) return '';

        const stop = new AbortController();

        gone.onCancellationRequested?.(() => stop.abort());

        try {
            const text = await ask(before, after, stop.signal);

            if (gone.isCancellationRequested) return '';

            last = { before, after, text };

            return text;
        } catch {
            if (!stop.signal.aborted) failedAt = Date.now();

            return '';
        }
    };
}
