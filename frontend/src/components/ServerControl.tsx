import { Globe, Play, RotateCw, Square } from 'lucide-react';
import { serverLabel, serverState, type Servers } from '../servers';

type ServerControlProps = {
    run: Servers;
    onDetails: () => void;  // shows the servers one by one, with what each needs
    onLive: () => void;  // shows the running server in the window
};

// The servers of the project at a glance, in the bar across the top: a light for each, and one button that starts
// every one that is ready, or starts them again once they are running
export default function ServerControl({ run, onDetails, onLive }: ServerControlProps) {
    const { servers, going, startable, busy } = run;
    const many = servers.length !== 1;

    if (servers.length === 0) {
        return <button type="button" className="serverNone" title="Nothing in this project was recognised as a server. Add the command that starts yours" onClick={onDetails}>Add a server</button>;
    }

    return (
        <div className="serverControl" role="group" aria-label="Servers">
            <button type="button" className="serverLights" aria-label="Servers and what each needs" title="Show the servers and what each needs" onClick={onDetails}>
                {servers.map(server => <span key={server.key} className={`light ${server.light}`} role="img" aria-label={`${serverLabel(server)}: ${serverState(server)}`} title={`${serverLabel(server)}: ${serverState(server)}`} />)}
            </button>
            {going.length > 0 ? (
                <>
                    <button type="button" className="serverButton" disabled={busy} title="Stop and start again" onClick={run.startAll}><RotateCw size={13} />Restart</button>
                    <button type="button" className="ideButton" disabled={busy} aria-label={many ? 'Stop servers' : 'Stop server'} title={many ? 'Stop servers' : 'Stop server'} onClick={run.stopAll}><Square size={13} /></button>
                    <button type="button" className="ideButton" aria-label="Live view" title="Show it in the window" onClick={onLive}><Globe size={15} /></button>
                </>
            ) : (
                <button
                    type="button" className="serverButton" disabled={busy || startable.length === 0} onClick={run.startAll}
                    title={startable.length === 0 ? 'Nothing is ready to start yet. Press the lights to see what is needed' : `Starts ${startable.map(serverLabel).join(' and ')}`}
                >
                    <Play size={13} />{many ? 'Start servers' : 'Start server'}
                </button>
            )}
        </div>
    );
}
