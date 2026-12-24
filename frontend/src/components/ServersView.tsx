import { useState } from 'react';
import { Check, Play, RotateCw, Square, Trash2, X } from 'lucide-react';
import { serverState, type Servers } from '../servers';
import type { OwnServer } from '../api';

type ServersViewProps = {
    run: Servers;
    onTerminal: (id: string) => void;  // shows the terminal a server is running in
};

const EMPTY: OwnServer = { name: '', folder: '', command: '' };

// Every server of the project, one by one: its light, what it needs and whether each need is met, and its own start
// and stop. What is not found by its files is added here as a command
export default function ServersView({ run, onTerminal }: ServersViewProps) {
    const [adding, setAdding] = useState<OwnServer | null>(null);
    const { servers, busy } = run;
    const own = servers.filter(server => server.own).map(({ name, folder, command }) => ({ name, folder, command }));

    function add(e: React.FormEvent) {
        e.preventDefault();
        if (!adding) return;

        run.setOwn([...own, adding]).then(() => setAdding(null));
    }

    return (
        <section className="accessView" aria-label="Servers">
            <p className="codeHint">Found by the files in this project and the folders under it. Green is ready or answering, amber needs one thing put right, red cannot start.</p>
            {run.error && <div className="agentError" role="alert">{run.error}</div>}

            <div className="accessList">
                {servers.map(server => (
                    <div key={server.key} className="serverCard" role="group" aria-label={server.name}>
                        <div className="accessRow">
                            <span className={`light ${server.light}`} />
                            <div className="accessText">
                                <div className="accessName">{server.name}</div>
                                <div className="accessNote" title={server.folder || 'The project folder'}>{server.folder || 'The project folder'}</div>
                            </div>
                            {server.state === 'running' || server.state === 'setting up' ? (
                                <>
                                    {server.state === 'running' && <button type="button" className="treeButton" disabled={busy} aria-label={`Restart ${server.name}`} title="Stop and start again" onClick={() => run.start(server.key)}><RotateCw size={14} /></button>}
                                    <button type="button" className="treeButton" disabled={busy} aria-label={`Stop ${server.name}`} title="Stop" onClick={() => run.stop(server.key)}><Square size={13} /></button>
                                </>
                            ) : (
                                <button type="button" className="treeButton" disabled={busy || !server.ready} aria-label={`Start ${server.name}`} title={server.ready ? 'Start' : 'Not ready to start yet'} onClick={() => run.start(server.key)}><Play size={14} /></button>
                            )}
                            {server.own && <button type="button" className="treeButton" disabled={busy} aria-label={`Remove ${server.name}`} title="Remove. Nothing on disk is touched" onClick={() => run.setOwn(own.filter((_, at) => `own:${at}` !== server.key))}><Trash2 size={13} /></button>}
                        </div>
                        <div className="serverState">
                            {server.terminal ? <button type="button" className="linkButton" title="Show what it printed" onClick={() => onTerminal(server.terminal!)}>{serverState(server)}</button> : serverState(server)}
                        </div>
                        <code className="serverCommand" title={server.command}>{server.command.replace(' --port {port}', '').replace('{port}', 'a free port')}</code>
                        <ul className="serverNeeds">
                            {server.needs.map(need => (
                                <li key={need.name} className={need.met ? 'met' : ''}>
                                    {need.met ? <Check size={13} /> : <X size={13} />}
                                    <span>{need.name}</span>
                                    {need.fix && <button type="button" className="secondaryButton" disabled={busy || server.state === 'setting up'} title={`Runs: ${need.fix}`} onClick={() => run.fix(server.key, need.name)}>Fix</button>}
                                </li>
                            ))}
                        </ul>
                        {server.proof && (
                            <div className={`serverProof ${server.proof.answered ? 'met' : ''}`} role="note" aria-label={`Last check of ${server.name}`}>
                                <div className="serverProofLine">{server.proof.answered ? <Check size={13} /> : <X size={13} />}<span>{server.proof.answered ? 'Started and answered when checked' : 'Did not start when checked'}</span></div>
                                {server.proof.why && <pre>{server.proof.why}</pre>}
                            </div>
                        )}
                    </div>
                ))}
                {servers.length === 0 && <div className="codeNone">Nothing here was recognised as a server. Add the command that starts yours.</div>}
            </div>

            {adding ? (
                <form className="serverAdd" onSubmit={add}>
                    <label>Name<input autoFocus value={adding.name} maxLength={60} placeholder="What to call it" onChange={e => setAdding({ ...adding, name: e.target.value })} /></label>
                    <label>Folder<input value={adding.folder} placeholder="Empty for the project folder" spellCheck={false} onChange={e => setAdding({ ...adding, folder: e.target.value })} /></label>
                    <label>Command<input value={adding.command} placeholder="The command that starts it" spellCheck={false} onChange={e => setAdding({ ...adding, command: e.target.value })} /></label>
                    <div className="serverAddActions">
                        <button type="button" className="secondaryButton" onClick={() => setAdding(null)}>Cancel</button>
                        <button type="submit" className="primaryButton" disabled={busy || !adding.name.trim() || !adding.command.trim()}>Add</button>
                    </div>
                </form>
            ) : (
                <div className="serverActions">
                    <button type="button" className="secondaryButton" disabled={busy || servers.length === 0} title="Starts each one, waits for it to answer and stops it again" onClick={run.prove}>{busy ? 'Working…' : 'Check that they start'}</button>
                    <button type="button" className="secondaryButton" onClick={() => setAdding(EMPTY)}>Add a server of your own</button>
                </div>
            )}
        </section>
    );
}
