import { useEffect, useState } from 'react';
import { getToolChoices, saveToolChoices, type OutsideTool, type ToolChoices } from '../api';

type ToolSetupProps = {
    onInstall: (tool: string) => void;  // runs a tool's install command in a terminal
    onSignIn: (tool: string) => void;  // runs a tool's own sign-in in a terminal
    onRun: (tool: string) => void;
    onClose: () => void;
};

function reason(problem: unknown) {
    return problem instanceof Error ? problem.message : 'Could not save that';
}

// Getting a coding tool ready to run here: whether each was found, a button that installs one, a box to say where one
// is when it was not found, and a place to add a tool of your own
export default function ToolSetup({ onInstall, onSignIn, onRun, onClose }: ToolSetupProps) {
    const [choices, setChoices] = useState<ToolChoices | null>(null);
    const [typed, setTyped] = useState<Record<string, string>>({});  // where each tool is, as it is being typed
    const [own, setOwn] = useState({ title: '', line: '' });
    const [listed, setListed] = useState<Record<string, string>>({});  // the models of each tool, as they are being typed
    const [error, setError] = useState('');

    const look = () => getToolChoices().then(setChoices).catch(problem => setError(reason(problem)));

    useEffect(() => { look(); }, []);

    async function save(paths: Record<string, string>, added: ToolChoices['added'], models?: Record<string, string[]>) {
        setError('');

        try {
            setChoices(await saveToolChoices(paths, added, models));
        } catch (problem) {
            setError(reason(problem));
        }
    }

    function state(tool: OutsideTool) {
        if (tool.installed) return `Found at ${tool.where}`;
        if (tool.said) return `Nothing was found at ${tool.said}`;

        return 'Not found on this computer';
    }

    return (
        <div className="modalOverlay" onMouseDown={e => e.target === e.currentTarget && onClose()}>
            <div className="modal toolLibrary" role="dialog" aria-modal="true" aria-label="Set up coding tools">
                <h2>Set up coding tools</h2>
                <p className="headshotHint">
                    These run on your own plan with each. Press Sign in once for each, and it remembers after that. A tool that is signed in can also be
                    the model behind an agent: choose it, named your-plan, as the agent's model, and chat with that agent as usual. List the models you
                    want to pick between under a tool, and each becomes its own choice, so one agent can run on one and another on another.
                </p>
                {error && <div className="agentError" role="alert">{error}</div>}

                {choices?.tools.map(tool => (
                    <div key={tool.id} className="toolSetupRow" role="group" aria-label={tool.title}>
                        <div className="accessText">
                            <div className="accessName">{tool.title}</div>
                            <div className="accessNote" title={tool.where || tool.said}>{state(tool)}</div>
                        </div>
                        {tool.installed
                            ? (
                                <div className="toolSetupButtons">
                                    {tool.can_sign_in && <button type="button" className="secondaryButton" title="Opens its own sign-in in a terminal here. Sign in with the plan you pay for" onClick={() => { onSignIn(tool.id); onClose(); }}>Sign in</button>}
                                    <button type="button" className="secondaryButton" title="Runs it in a terminal here" onClick={() => { onRun(tool.id); onClose(); }}>Run</button>
                                </div>
                            )
                            : tool.install
                                ? <button type="button" className="secondaryButton" title={`Runs ${tool.install} in a terminal here`} onClick={() => { onInstall(tool.id); onClose(); }}>Install</button>
                                : <span />}
                        {tool.own && <button type="button" className="linkButton" onClick={() => save(choices.paths, choices.added.filter(item => item.title !== tool.title))}>Remove</button>}
                        {!tool.installed && tool.install && <div className="toolSetupNote">Install runs <code>{tool.install}</code> in a terminal here.</div>}
                        {tool.installed && tool.takes_models && (
                            <form className="toolSetupWhere" onSubmit={e => { e.preventDefault(); save(choices.paths, choices.added, { ...(choices.models ?? {}), [tool.id]: (listed[tool.id] ?? '').split(',').map(name => name.trim()).filter(Boolean) }); }}>
                                <input value={listed[tool.id] ?? (tool.models ?? []).join(', ')} aria-label={`Models to choose between for ${tool.title}`} title="Each one you list becomes a model you can give an agent, named your-plan with the tool and the model. Use the names the tool itself takes for its models" placeholder="Models to choose between, by the names it takes, with commas between" spellCheck={false} autoComplete="off" onChange={e => setListed({ ...listed, [tool.id]: e.target.value })} />
                                <button type="submit" className="secondaryButton">Save</button>
                            </form>
                        )}
                        {!tool.installed && !tool.own && (
                            <form className="toolSetupWhere" onSubmit={e => { e.preventDefault(); save({ ...choices.paths, [tool.id]: typed[tool.id] ?? '' }, choices.added); }}>
                                <input value={typed[tool.id] ?? tool.said ?? ''} aria-label={`Where ${tool.title} is`} placeholder="Already installed? Paste the full path to its program" spellCheck={false} autoComplete="off" onChange={e => setTyped({ ...typed, [tool.id]: e.target.value })} />
                                <button type="submit" className="secondaryButton">Save</button>
                            </form>
                        )}
                    </div>
                ))}

                <h3>Add a tool of your own</h3>
                <form className="toolAdd" onSubmit={e => { e.preventDefault(); if (choices) save(choices.paths, [...choices.added, { title: own.title.trim(), line: own.line.trim() }]).then(() => setOwn({ title: '', line: '' })); }}>
                    <label>Name<input value={own.title} placeholder="My tool" autoComplete="off" required onChange={e => setOwn({ ...own, title: e.target.value })} /></label>
                    <label title="{mcp_url} in the command is replaced with this app's tool server, for a tool that can use one">Command that starts it<input value={own.line} placeholder="mytool --mcp {mcp_url}" spellCheck={false} autoComplete="off" required onChange={e => setOwn({ ...own, line: e.target.value })} /></label>
                    <button type="submit" className="secondaryButton" disabled={!choices}>Add</button>
                </form>

                <div className="modalActions">
                    <button type="button" className="secondaryButton" onClick={look}>Look again</button>
                    <button type="button" className="primaryButton" onClick={onClose}>Done</button>
                </div>
            </div>
        </div>
    );
}
