import type { Model } from '../api';

const NAMES: Record<string, string> = { low: 'Low', medium: 'Medium', high: 'High', xhigh: 'Extra high', max: 'Max' };

type ReasoningPickerProps = {
    model: Model | undefined;
    value: string | null | undefined;
    disabled: boolean;
    onChange: (level: string) => void;
};

export default function ReasoningPicker({ model, value, disabled, onChange }: ReasoningPickerProps) {
    const levels = model?.reasoning ?? [];

    if (levels.length === 0) return null;

    return (
        <select
            className="modelPicker"
            aria-label="Reasoning"
            title="How hard the model thinks before it answers. Applies from the next message."
            value={value && levels.includes(value) ? value : ''}
            disabled={disabled}
            onChange={e => onChange(e.target.value)}
        >
            <option value="">Reasoning: Auto</option>
            {levels.map(level => (
                <option key={level} value={level}>Reasoning: {NAMES[level] ?? level}</option>
            ))}
        </select>
    );
}