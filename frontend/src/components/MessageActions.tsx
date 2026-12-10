import { useEffect, useState } from 'react';
import { Check, Copy, RotateCcw, ThumbsDown, ThumbsUp } from 'lucide-react';

const UNITS: [Intl.RelativeTimeFormatUnit, number][] = [
    ['day', 86_400],
    ['hour', 3_600],
    ['minute', 60],
];

export function ago(iso: string, now: number): string {
    const seconds = Math.round((new Date(iso).getTime() - now) / 1000);

    if (Number.isNaN(seconds)) return '';
    if (Math.abs(seconds) < 45) return 'just now';

    const format = new Intl.RelativeTimeFormat('en', { numeric: 'always' });

    for (const [unit, size] of UNITS) {
        if (Math.abs(seconds) >= size) return format.format(Math.round(seconds / size), unit);
    }

    return format.format(Math.round(seconds / 60), 'minute');
}

type MessageActionsProps = {
    text: string;
    createdAt?: string | null;
    feedback?: 'up' | 'down' | null;
    canRate: boolean;
    canRetry: boolean;
    onRate: (value: 'up' | 'down') => void;
    onRetry: () => void;
};

export default function MessageActions({ text, createdAt, feedback, canRate, canRetry, onRate, onRetry }: MessageActionsProps) {
    const [copied, setCopied] = useState(false);
    const [now, setNow] = useState(() => Date.now());

    useEffect(() => {
        const timer = setInterval(() => setNow(Date.now()), 30_000);

        return () => clearInterval(timer);
    }, []);

    async function copy() {
        try {
            await navigator.clipboard.writeText(text);
            setCopied(true);
            setTimeout(() => setCopied(false), 1500);
        } catch {
            // The browser refused clipboard access
        }
    }

    return (
        <div className="messageActions">
            <button type="button" aria-label="Copy" title={copied ? 'Copied' : 'Copy'} onClick={copy}>
                {copied ? <Check size={15} /> : <Copy size={15} />}
            </button>
            <button
                type="button"
                aria-label="Good response"
                title="Good response"
                aria-pressed={feedback === 'up'}
                className={feedback === 'up' ? 'active' : ''}
                disabled={!canRate}
                onClick={() => onRate('up')}
            >
                <ThumbsUp size={15} />
            </button>
            <button
                type="button"
                aria-label="Bad response"
                title="Bad response"
                aria-pressed={feedback === 'down'}
                className={feedback === 'down' ? 'active' : ''}
                disabled={!canRate}
                onClick={() => onRate('down')}
            >
                <ThumbsDown size={15} />
            </button>
            {canRetry && (
                <button type="button" aria-label="Ask again" title="Ask again" onClick={onRetry}>
                    <RotateCcw size={15} />
                </button>
            )}
            {createdAt && (
                <span className="messageTime" title={new Date(createdAt).toLocaleString()}>{ago(createdAt, now)}</span>
            )}
        </div>
    );
}