import { useEffect, useState } from 'react';
import { generateHeadshot, getSuggestion, getTools, mediaUrl } from '../api';
import type { Agent, Gender, HeadshotRequest, Model, NewAgent, Suggestion, ToolInfo } from '../api';

const DATED = /-\d{4}-\d{2}-\d{2}$/;
const MAX_PROMPT_TRIES = 3;

type Props = {
    agent: Agent | null;
    models: Model[];
    onSave: (data: NewAgent) => Promise<void>;
    onClose: () => void;
};

export default function AgentModal({ agent, models, onSave, onClose }: Props) {
    const [name, setName] = useState(agent?.name ?? '');
    const [description, setDescription] = useState(agent?.description ?? '');
    const [gender, setGender] = useState<Gender | ''>(agent?.gender ?? '');
    const [modelId, setModelId] = useState(agent?.model_id ?? '');
    const [suggestion, setSuggestion] = useState<Suggestion | null>(null);
    const [headshot, setHeadshot] = useState(agent?.headshot ?? '');
    const [systemPrompt, setSystemPrompt] = useState(agent?.system_prompt ?? '');
    const [showAll, setShowAll] = useState(false);
    const [mode, setMode] = useState<'random' | 'prompt'>('random');
    const [randomUsed, setRandomUsed] = useState(false);
    const [headshotPrompt, setHeadshotPrompt] = useState('');
    const [promptTries, setPromptTries] = useState(0);
    const [generating, setGenerating] = useState(false);
    const [headshotError, setHeadshotError] = useState('');
    const [error, setError] = useState('');
    const [saving, setSaving] = useState(false);
    const [toolList, setToolList] = useState<ToolInfo[]>([]);
    const [chosenTools, setChosenTools] = useState<string[] | null>(agent?.tools ?? null);
    const [autonomous, setAutonomous] = useState(agent?.autonomous ?? false);

    useEffect(() => {
        function handleKey(e: KeyboardEvent) {
            if (e.key === 'Escape') onClose();
        }
        window.addEventListener('keydown', handleKey);
        return () => window.removeEventListener('keydown', handleKey);
    }, [onClose]);

    useEffect(() => {
        getTools().then(setToolList).catch(() => setToolList([]));
    }, []);

    // An autonomous agent takes on bigger jobs, so it is advised on those
    useEffect(() => {
        let current = true;

        getSuggestion(autonomous ? 'medium' : 'small')
            .then(found => { if (current) setSuggestion(found); })
            .catch(() => { if (current) setSuggestion(null); });

        return () => { current = false; };
    }, [autonomous]);

    const enabledTools = chosenTools ?? toolList.map(t => t.name);
    const modelCapabilities = models.find(m => m.id === modelId)?.capabilities ?? null;

    function toolSupported(tool: ToolInfo) {
        return !modelCapabilities || modelCapabilities.includes(tool.requires);
    }

    function toggleTool(name: string) {
        setChosenTools(enabledTools.includes(name) ? enabledTools.filter(n => n !== name) : [...enabledTools, name]);
    }

    const visibleModels = models.filter(m => showAll || !DATED.test(m.id) || m.id === modelId);
    const providers = [...new Set(visibleModels.map(m => m.provider))];
    const modelIsListed = models.some(m => m.id === modelId);
    const suggested = suggestion?.pick && models.some(m => m.id === suggestion.pick?.model) ? suggestion.pick.model : null;
    const promptTriesLeft = MAX_PROMPT_TRIES - promptTries;

    async function generate(request: HeadshotRequest) {
        setGenerating(true);
        setHeadshotError('');

        try {
            const result = await generateHeadshot(request);
            setHeadshot(result.url);
            return true;
        } catch (err) {
            setHeadshotError(err instanceof Error ? err.message : 'Could not generate headshot.');
            return false;
        } finally {
            setGenerating(false);
        }
    }

    async function handleRandom() {
        if (!gender) return;
        const ok = await generate({ mode: 'random', name: name.trim(), description: description.trim(), gender });
        if (ok) setRandomUsed(true);
    }

    async function handlePrompt() {
        const ok = await generate({ mode: 'prompt', prompt: headshotPrompt.trim(), gender: gender || undefined });
        if (ok) setPromptTries(prev => prev + 1);
    }

    async function handleSubmit(e: React.FormEvent) {
        e.preventDefault();
        if (saving || generating) return;

        setSaving(true);
        setError('');

        try {
            await onSave({
                name: name.trim(),
                description: description.trim(),
                gender: gender as Gender,
                model_id: modelId,
                voice_id: agent?.voice_id ?? null,
                headshot: headshot,
                system_prompt: systemPrompt.trim(),
                tools: chosenTools ?? undefined,
                autonomous,
            });
        } catch (err) {
            setError(err instanceof Error ? err.message : 'Could not save agent.');
            setSaving(false);
        }
    }

    return (
        <div className="modalOverlay" onMouseDown={e => { if (e.target === e.currentTarget) onClose(); }}>
            <div className="modal" role="dialog" aria-modal="true">
                <h2>{agent ? 'Edit agent' : 'Create agent'}</h2>
                <form className="agentForm" onSubmit={handleSubmit}>
                    <label>
                        Name
                        <input value={name} onChange={e => setName(e.target.value)} required />
                    </label>
                    <label>
                        Description
                        <input value={description} onChange={e => setDescription(e.target.value)} />
                    </label>
                    <label>
                        Gender
                        <select
                            value={gender}
                            onChange={e => setGender(e.target.value as Gender | '')}
                            disabled={randomUsed}
                            required
                        >
                            <option value="">Choose...</option>
                            <option value="female">Female</option>
                            <option value="male">Male</option>
                            <option value="non-binary">Non-binary</option>
                        </select>
                    </label>
                    <label>
                        Model
                        <select value={modelId} onChange={e => setModelId(e.target.value)} required>
                            <option value="">Choose a model</option>
                            {modelId && !modelIsListed && (
                                <option value={modelId}>{modelId} (unavailable)</option>
                            )}
                            {providers.map(provider => (
                                <optgroup key={provider} label={provider}>
                                    {visibleModels.filter(m => m.provider === provider).map(m => (
                                        <option key={m.id} value={m.id}>{m.id}{m.id === suggested ? ' (suggested)' : ''}</option>
                                    ))}
                                </optgroup>
                            ))}
                        </select>
                    </label>
                    {suggested && suggestion && (
                        <div className="headshotHint" data-testid="modelSuggestion">
                            Suggested: {suggested}{suggestion.confident ? '' : ' (early results)'}. {suggestion.basis}
                            {suggested !== modelId && (
                                <> <button type="button" className="linkButton" onClick={() => setModelId(suggested)}>Use it</button></>
                            )}
                        </div>
                    )}
                    <label className="checkRow">
                        <input type="checkbox" checked={showAll} onChange={e => setShowAll(e.target.checked)} />
                        Show dated versions
                    </label>

                    {toolList.length > 0 && (
                        <div>
                            <div className="headshotHint">Tools this agent may use</div>
                            {toolList.map(tool => (
                                <label key={tool.name} className="checkRow">
                                    <input
                                        type="checkbox"
                                        checked={enabledTools.includes(tool.name)}
                                        disabled={!toolSupported(tool)}
                                        onChange={() => toggleTool(tool.name)}
                                    />
                                    {tool.name}: {tool.description}
                                    {!toolSupported(tool) && ' (not supported by this model)'}
                                </label>
                            ))}
                        </div>
                    )}

                    <label className="checkRow">
                        <input type="checkbox" checked={autonomous} onChange={e => setAutonomous(e.target.checked)} />
                        Autonomous mode: works through a goal on its own, up to 100 steps or 15 minutes. Writes, commands and pull requests still ask you first.
                    </label>

                    <div className="headshotSection">
                        <div className="headshotPreview">
                            {headshot
                                ? <img src={mediaUrl(headshot)} alt="Headshot preview" />
                                : <span>{name.trim().charAt(0) || '?'}</span>}
                        </div>
                        <div className="headshotControls">
                            <div className="segmented">
                                <button type="button" className={mode === 'random' ? 'active' : ''} onClick={() => setMode('random')}>
                                    Random
                                </button>
                                <button type="button" className={mode === 'prompt' ? 'active' : ''} onClick={() => setMode('prompt')}>
                                    Prompt
                                </button>
                            </div>

                            {mode === 'random' && !randomUsed && (
                                <>
                                    <div className="headshotHint">
                                        {agent
                                            ? 'Generate a new random headshot. You can do this once.'
                                            : 'A random headshot is generated when you create the agent. You can preview one first, once.'}
                                    </div>
                                    <button
                                        type="button"
                                        className="secondaryButton"
                                        onClick={handleRandom}
                                        disabled={generating || !name.trim() || !gender}
                                    >
                                        {generating ? 'Generating...' : 'Preview random headshot'}
                                    </button>
                                </>
                            )}

                            {mode === 'random' && randomUsed && (
                                <>
                                    <div className="headshotHint">Happy with it? Just save the agent. Want something specific?</div>
                                    <button type="button" className="linkButton" onClick={() => setMode('prompt')}>
                                        Describe the look instead
                                    </button>
                                </>
                            )}

                            {mode === 'prompt' && (
                                <>
                                    <textarea
                                        className="headshotPrompt"
                                        value={headshotPrompt}
                                        onChange={e => setHeadshotPrompt(e.target.value)}
                                        maxLength={500}
                                        placeholder="e.g. Friendly woman with red curly hair, round glasses and a teal cardigan"
                                    />
                                    <div className="headshotRow">
                                        <button
                                            type="button"
                                            className="secondaryButton"
                                            onClick={handlePrompt}
                                            disabled={generating || !headshotPrompt.trim() || promptTriesLeft <= 0}
                                        >
                                            {generating ? 'Generating...' : 'Generate'}
                                        </button>
                                        <span className="headshotHint">{promptTriesLeft} of {MAX_PROMPT_TRIES} left</span>
                                    </div>
                                </>
                            )}

                            {headshotError && <div className="agentError">{headshotError}</div>}
                        </div>
                    </div>

                    <label>
                        System prompt
                        <textarea value={systemPrompt} onChange={e => setSystemPrompt(e.target.value)} required />
                    </label>
                    {error && <div className="agentError">{error}</div>}
                    {saving && !headshot && !agent && (
                        <div className="headshotHint">Creating your agent and generating a headshot. This can take a minute...</div>
                    )}
                    <div className="modalActions">
                        <button type="button" className="secondaryButton" onClick={onClose}>Cancel</button>
                        <button type="submit" className="primaryButton" disabled={saving || generating}>
                            {agent ? 'Save changes' : 'Create agent'}
                        </button>
                    </div>
                </form>
            </div>
        </div>
    );
}