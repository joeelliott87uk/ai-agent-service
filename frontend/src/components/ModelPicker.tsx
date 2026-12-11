import type { Model } from '../api';

const DATED = /-\d{4}-\d{2}-\d{2}$/;

type ModelPickerProps = {
    models: Model[];
    value: string;
    disabled: boolean;
    suggested?: string | null;
    onChange: (modelId: string) => void;
};

export default function ModelPicker({ models, value, disabled, suggested, onChange }: ModelPickerProps) {
    const shown = models.filter(m => !DATED.test(m.id) || m.id === value);
    const providers = [...new Set(shown.map(m => m.provider))];
    const listed = models.some(m => m.id === value);

    return (
        <select
            className="modelPicker"
            aria-label="Model"
            value={value}
            disabled={disabled}
            onChange={e => onChange(e.target.value)}
        >
            {!listed && <option value={value}>{value} (unavailable)</option>}
            {providers.map(provider => (
                <optgroup key={provider} label={provider}>
                    {shown.filter(m => m.provider === provider).map(m => (
                        <option key={m.id} value={m.id}>{m.id}{m.id === suggested ? ' (suggested)' : ''}</option>
                    ))}
                </optgroup>
            ))}
        </select>
    );
}