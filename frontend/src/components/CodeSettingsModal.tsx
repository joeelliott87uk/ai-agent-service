import { useEffect, useState } from 'react';
import { getModels, type CodeSettings } from '../api';

// The themes the editor comes with, by the names people know them by. A theme this list does not name still shows, under its own id
export const THEME_NAMES: Record<string, string> = { vs: 'Light', 'vs-dark': 'Dark', 'hc-light': 'High contrast light', 'hc-black': 'High contrast dark' };

type CodeSettingsModalProps = {
    settings: CodeSettings;
    onChange: (settings: CodeSettings) => void;  // each change takes effect, and is kept, at once
    onClose: () => void;
};

function within(value: string, least: number, most: number, otherwise: number) {
    const number = Math.round(Number(value));

    return Number.isFinite(number) ? Math.min(Math.max(number, least), most) : otherwise;
}

export default function CodeSettingsModal({ settings, onChange, onClose }: CodeSettingsModalProps) {
    useEffect(() => {
        function handleKey(e: KeyboardEvent) {
            if (e.key === 'Escape') onClose();
        }
        window.addEventListener('keydown', handleKey);
        return () => window.removeEventListener('keydown', handleKey);
    }, [onClose]);

    const [found, setFound] = useState<string[]>([]);  // every chat model this app can reach, from any provider

    useEffect(() => {
        getModels('chat').then(all => setFound(all.map(model => model.id))).catch(() => {});
    }, []);

    const themes = [...new Set([...Object.keys(THEME_NAMES), settings.theme])];
    const models = [...new Set([...found, ...(settings.assist_model ? [settings.assist_model] : [])])];  // the one chosen still shows when it cannot be reached now

    return (
        <div className="modalOverlay" onMouseDown={e => e.target === e.currentTarget && onClose()}>
            <div className="modal codeSettings" role="dialog" aria-modal="true" aria-label="Editor settings">
                <h2>Editor settings</h2>
                <p className="headshotHint">Each change takes effect at once and is kept for every window.</p>

                <label className="settingRow">
                    <span>Theme</span>
                    <select value={settings.theme} onChange={e => onChange({ ...settings, theme: e.target.value })}>
                        {themes.map(theme => <option key={theme} value={theme}>{THEME_NAMES[theme] ?? theme}</option>)}
                    </select>
                </label>
                <label className="settingRow">
                    <span>Text size</span>
                    <input type="number" min={8} max={40} value={settings.font_size} onChange={e => onChange({ ...settings, font_size: within(e.target.value, 8, 40, settings.font_size) })} />
                </label>
                <label className="settingRow">
                    <span>Tab size</span>
                    <input type="number" min={1} max={8} value={settings.tab_size} onChange={e => onChange({ ...settings, tab_size: within(e.target.value, 1, 8, settings.tab_size) })} />
                </label>
                <label className="settingRow">
                    <span>Wrap long lines</span>
                    <input type="checkbox" checked={settings.word_wrap} onChange={e => onChange({ ...settings, word_wrap: e.target.checked })} />
                </label>
                <label className="settingRow">
                    <span>Show the overview down the side</span>
                    <input type="checkbox" checked={settings.minimap} onChange={e => onChange({ ...settings, minimap: e.target.checked })} />
                </label>
                <label className="settingRow">
                    <span>Save a file a moment after typing stops</span>
                    <input type="checkbox" checked={settings.autosave} onChange={e => onChange({ ...settings, autosave: e.target.checked })} />
                </label>

                <label className="settingRow">
                    <span>Format a file when I save it with Ctrl+S</span>
                    <input type="checkbox" checked={settings.format_on_save} onChange={e => onChange({ ...settings, format_on_save: e.target.checked })} />
                </label>

                <label className="settingRow" title="Off marks only what is certainly wrong: a name that does not exist, a line that cannot be read. The others also mark what the checker guesses about types without running the code, which is wrong for libraries that build their parts as they go, such as PyTorch.">
                    <span>Type checking (Python)</span>
                    <select value={settings.type_checking} aria-label="Type checking" onChange={e => onChange({ ...settings, type_checking: e.target.value })}>
                        <option value="off">Off: only certain mistakes</option>
                        <option value="basic">Basic</option>
                        <option value="standard">Standard</option>
                        <option value="strict">Strict</option>
                    </select>
                </label>

                <h3 className="settingHead">A model's help in the editor</h3>
                <label className="settingRow">
                    <span>Model</span>
                    <select value={settings.assist_model} aria-label="Model that helps in the editor" onChange={e => onChange({ ...settings, assist_model: e.target.value, suggest: e.target.value ? settings.suggest : false })}>
                        <option value="">None</option>
                        {models.map(id => <option key={id} value={id}>{id}</option>)}
                    </select>
                </label>
                <label className="settingRow">
                    <span>Suggest as I type</span>
                    <input type="checkbox" checked={settings.suggest} disabled={!settings.assist_model} onChange={e => onChange({ ...settings, suggest: e.target.checked })} />
                </label>
                <p className="headshotHint">
                    With a model chosen, select some code and press Ctrl+K to have it rewritten where it stands. Suggest as I type shows what the
                    model would write next, greyed out: Tab takes it. Each suggestion is a paid question to that model, asked when you stop typing for a moment, so it is off until you turn it on.
                </p>

                <div className="modalActions">
                    <button type="button" className="primaryButton" onClick={onClose}>Done</button>
                </div>
            </div>
        </div>
    );
}
