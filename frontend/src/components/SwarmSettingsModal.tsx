import { useEffect, useState } from 'react';
import { getSwarmSettings, saveSwarmSettings } from '../api';
import type { SwarmSettings } from '../api';

type NumberKey = 'max_helpers' | 'max_depth' | 'helper_budget_dollars' | 'helper_steps' | 'max_parts' | 'check_rounds';

const NUMBERS: { key: NumberKey; label: string; min: number; max: number; step: number }[] = [
    { key: 'max_helpers', label: 'Helpers one job may use', min: 0, max: 20, step: 1 },
    { key: 'max_depth', label: 'How deep helpers may delegate in turn', min: 1, max: 3, step: 1 },
    { key: 'helper_budget_dollars', label: 'Most one helper or builder may spend (US dollars)', min: 0.01, max: 1000, step: 0.01 },
    { key: 'helper_steps', label: 'Most steps one helper or builder may take', min: 1, max: 500, step: 1 },
    { key: 'max_parts', label: 'Parts one job may hand to builders', min: 1, max: 30, step: 1 },
    { key: 'check_rounds', label: 'Tries a builder gets to pass the checker', min: 1, max: 5, step: 1 },
];

export default function SwarmSettingsModal({ onClose }: { onClose: () => void }) {
    const [settings, setSettings] = useState<SwarmSettings | null>(null);
    const [error, setError] = useState('');
    const [saving, setSaving] = useState(false);

    useEffect(() => {
        getSwarmSettings().then(setSettings).catch(() => setError('Could not load the settings'));
    }, []);

    useEffect(() => {
        function handleKey(e: KeyboardEvent) {
            if (e.key === 'Escape') onClose();
        }
        window.addEventListener('keydown', handleKey);
        return () => window.removeEventListener('keydown', handleKey);
    }, [onClose]);

    async function handleSave(e: React.FormEvent) {
        e.preventDefault();
        if (!settings) return;

        setSaving(true);
        setError('');

        try {
            await saveSwarmSettings(settings);
            onClose();
        } catch (problem) {
            setError(problem instanceof Error ? problem.message : 'Could not save the settings');
        } finally {
            setSaving(false);
        }
    }

    return (
        <div className="modalOverlay" onMouseDown={e => { if (e.target === e.currentTarget) onClose(); }}>
            <div className="modal" role="dialog" aria-modal="true" aria-label="Helpers and teams">
                <h2>Helpers and teams</h2>
                <p className="headshotHint">
                    The limits on your agents delegating tasks to helper agents and leading teams of builders. They apply to every job from the next one.
                </p>

                {error && <div className="agentError">{error}</div>}

                {settings && (
                    <form className="agentForm" onSubmit={handleSave}>
                        <label className="checkRow">
                            <input type="checkbox" checked={settings.enabled} onChange={e => setSettings({ ...settings, enabled: e.target.checked })} />
                            Agents may delegate tasks to helper agents
                        </label>
                        <label className="checkRow">
                            <input type="checkbox" checked={settings.team_enabled} onChange={e => setSettings({ ...settings, team_enabled: e.target.checked })} />
                            Autonomous agents may lead a team of builders
                        </label>
                        <label className="checkRow">
                            <input type="checkbox" checked={settings.confirm} onChange={e => setSettings({ ...settings, confirm: e.target.checked })} />
                            Ask me before each helper or builder starts
                        </label>
                        {NUMBERS.map(({ key, label, min, max, step }) => (
                            <label key={key}>
                                {label}
                                <input
                                    type="number"
                                    min={min}
                                    max={max}
                                    step={step}
                                    value={settings[key]}
                                    onChange={e => setSettings({ ...settings, [key]: Number(e.target.value) })}
                                    required
                                />
                            </label>
                        ))}
                        <div className="modalActions">
                            <button type="button" className="secondaryButton" onClick={onClose}>Close</button>
                            <button type="submit" className="primaryButton" disabled={saving}>Save</button>
                        </div>
                    </form>
                )}
            </div>
        </div>
    );
}
