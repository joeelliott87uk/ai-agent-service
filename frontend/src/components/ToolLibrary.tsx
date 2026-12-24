import { useEffect, useRef, useState } from 'react';
import { Trash2 } from 'lucide-react';
import {
    checkToolServer, connectToolServer, deleteToolServer, getToolCatalog, getToolServers, saveToolServer, switchToolServer,
    type CatalogEntry, type ServerTool, type ToolServer,
} from '../api';

const WAIT_MS = 2000;  // how often the list is read again while a sign-in is open in another window

function reason(problem: unknown, fallback: string) {
    return problem instanceof Error ? problem.message : fallback;
}

function offers(tools: ServerTool[]) {
    const asked = tools.filter(tool => tool.kind !== 'read').length;

    return `${tools.length} ${tools.length === 1 ? 'tool' : 'tools'}, ${asked} of them ${asked === 1 ? 'asks' : 'ask'} you first`;
}

// The one place for tool servers (MCP): what is connected, and everything that can be. A service is connected with one
// press: its own sign-in page opens, and when it closes the service is here with its tools. Any other server is added by
// its address the same way, or as a program on this computer. Every agent is offered the tools of each one that is on
export default function ToolLibrary({ onClose }: { onClose: () => void }) {
    const [servers, setServers] = useState<ToolServer[]>([]);
    const [catalog, setCatalog] = useState<CatalogEntry[]>([]);
    const [found, setFound] = useState<Record<string, string>>({});  // what each server was last found to offer
    const [error, setError] = useState('');
    const [busy, setBusy] = useState('');  // the name or address being worked on
    const [waiting, setWaiting] = useState<{ name: string; address: string } | null>(null);  // a sign-in that is open in another window
    const [wants, setWants] = useState<{ name: string; url: string; at: string | null; note?: string | null } | null>(null);  // a service that needs a key pasted
    const [pasted, setPasted] = useState('');
    const [address, setAddress] = useState('');
    const [keyName, setKeyName] = useState('');
    const [program, setProgram] = useState({ name: '', command: '', needs: '' });
    const signedIn = useRef<Record<string, boolean>>({});

    function look() {
        return Promise.all([getToolServers().then(setServers), getToolCatalog().then(setCatalog)]).catch(() => {});
    }

    useEffect(() => { look(); }, []);

    async function check(name: string) {
        setBusy(name);
        setError('');

        try {
            const tools = await checkToolServer(name);

            setFound(was => ({ ...was, [name]: `Working: ${offers(tools)}` }));
        } catch (problem) {
            setFound(was => ({ ...was, [name]: '' }));
            setError(reason(problem, 'The tool server is not working'));
        } finally {
            setBusy('');
        }
    }

    // A sign-in ends in the window it opened in. That window says so when it can, and the list is read again meanwhile
    // in case it cannot, so the service shows as connected either way
    useEffect(() => {
        if (!waiting) return;

        const done = () => {
            setWaiting(null);
            look().then(() => check(waiting.name));
        };
        const told = (event: MessageEvent) => {
            if (event.origin === window.location.origin && event.data?.mcp === waiting.name && event.data?.connected) done();
        };
        const timer = setInterval(() => getToolServers().then(now => {
            setServers(now);
            if (now.some(server => server.name === waiting.name && server.signed_in)) done();
        }).catch(() => {}), WAIT_MS);

        window.addEventListener('message', told);

        return () => {
            window.removeEventListener('message', told);
            clearInterval(timer);
        };
    }, [waiting?.name]);

    signedIn.current = Object.fromEntries(servers.map(server => [server.name, Boolean(server.signed_in) || server.secrets.length > 0 || !server.url]));

    // Connects a server at an address. When the service wants the owner signed in, its own page is opened for that
    async function connect(url: string, name: string | null = null, secret: string | null = null, key: string | null = null) {
        setBusy(url);
        setError('');

        try {
            const made = await connectToolServer(url, name, secret, key);

            await look();

            if (made.connected) {
                setFound(was => ({ ...was, [made.name]: `Working: ${offers(made.tools ?? [])}` }));
                setAddress('');
                setKeyName('');
                setWants(null);
                setPasted('');
            } else if (made.needs_key) {
                setWants({ name: made.name, url, at: made.key_at ?? null, note: made.key_note });  // no sign-in to open: the key is asked for here
            } else if (made.sign_in) {
                setWaiting({ name: made.name, address: made.sign_in });
                window.open(made.sign_in, 'tool-server-sign-in', 'width=560,height=760');
            }
        } catch (problem) {
            setError(reason(problem, 'Could not connect that server'));
        } finally {
            setBusy('');
        }
    }

    async function act(work: () => Promise<ToolServer[]>, fallback: string) {
        setError('');

        try {
            setServers(await work());
            getToolCatalog().then(setCatalog).catch(() => {});
        } catch (problem) {
            setError(reason(problem, fallback));
        }
    }

    async function addProgram(e: React.FormEvent) {
        e.preventDefault();

        const name = program.name.trim().toLowerCase();

        await act(() => saveToolServer(name, program.command.trim(), program.needs.split(/[\s,]+/).filter(Boolean).map(secret => secret.toUpperCase())), 'Could not save the tool server');
        setProgram({ name: '', command: '', needs: '' });
        check(name);
    }

    function state(server: ToolServer) {
        if (waiting?.name === server.name) return 'Waiting for you to sign in';
        if (found[server.name]) return found[server.name];
        if (server.url && server.signed_in === false && server.secrets.length === 0) return 'Not signed in yet';

        return server.url ?? server.command;
    }

    return (
        <div className="modalOverlay" onMouseDown={e => e.target === e.currentTarget && onClose()}>
            <div className="modal toolLibrary" role="dialog" aria-modal="true" aria-label="MCP library">
                <h2>MCP library</h2>
                <p className="headshotHint">
                    Tool servers your agents can use. Connect a service with one press: its own sign-in page opens, and no key is typed or shown here.
                    Tools that only look run freely, tools that change something ask you first, and tools that can destroy something ask every time.
                </p>
                {error && <div className="agentError" role="alert">{error}</div>}
                {waiting && (
                    <div className="toolWaiting" role="status">
                        Sign in to {waiting.name} in the window that opened. If none did, <a href={waiting.address} target="_blank" rel="noreferrer">open its sign-in page</a>.
                        <button type="button" className="linkButton" onClick={() => setWaiting(null)}>Stop waiting</button>
                    </div>
                )}

                {wants && (
                    <form className="toolKey" aria-label={`Key for ${wants.name}`} onSubmit={e => { e.preventDefault(); connect(wants.url, wants.name, null, pasted.trim()); }}>
                        <div className="toolKeyText">
                            <strong>{wants.name} is connected with a key.</strong> It has no sign-in page an app can open.{' '}
                            {wants.at ? <>Make a key at <a href={wants.at} target="_blank" rel="noreferrer">{wants.at.replace('https://', '')}</a>, </> : 'Make a key in your account there, '}
                            and paste it here. It is kept with your secrets and never shown again. {wants.note ?? 'Give it what your agents should be able to do, and no more.'}
                        </div>
                        <input type="password" value={pasted} aria-label={`Key from ${wants.name}`} placeholder="Paste the key" autoComplete="off" spellCheck={false} onChange={e => setPasted(e.target.value)} />
                        <button type="submit" className="secondaryButton" disabled={busy !== '' || pasted.trim().length < 8}>{busy === wants.url ? 'Connecting…' : 'Connect'}</button>
                        <button type="button" className="linkButton" onClick={() => { setWants(null); setPasted(''); }}>Cancel</button>
                    </form>
                )}

                <h3>Connected</h3>
                {servers.length === 0 && <div className="codeNone">Nothing is connected yet.</div>}
                <ul className="toolList" aria-label="Connected tool servers">
                    {servers.map(server => (
                        <li key={server.name} className="toolRow">
                            <span className={`light ${server.url && server.signed_in === false && server.secrets.length === 0 ? 'amber' : server.enabled === false ? 'none' : 'green'}`} />
                            <div className="accessText">
                                <div className="accessName">{server.name}</div>
                                <div className="accessNote" title={server.url ?? server.command}>{state(server)}</div>
                            </div>
                            <label className="toolSwitch" title="Off keeps it connected and offers none of its tools to agents">
                                <input type="checkbox" checked={server.enabled !== false} aria-label={`Offer ${server.name} to agents`} onChange={e => act(() => switchToolServer(server.name, e.target.checked), 'Could not change that server')} />
                                On
                            </label>
                            {server.url && server.signed_in === false && server.secrets.length === 0 ? (
                                <button type="button" className="secondaryButton" disabled={busy !== ''} onClick={() => connect(server.url!, server.name)}>Sign in</button>
                            ) : (
                                <button type="button" className="secondaryButton" disabled={busy !== ''} onClick={() => check(server.name)}>{busy === server.name ? 'Checking…' : 'Check'}</button>
                            )}
                            {server.url && server.secrets.length > 0 && <button type="button" className="linkButton toolChange" title="Paste a different key, for example one that allows more" onClick={() => setWants({ name: server.name, url: server.url!, at: server.key_at ?? null, note: server.key_note })}>Change key</button>}
                            <button type="button" className="treeButton" aria-label={`Remove ${server.name}`} title="Remove" onClick={() => act(() => deleteToolServer(server.name), 'Could not remove the tool server')}><Trash2 size={14} /></button>
                        </li>
                    ))}
                </ul>

                <h3>Connect a service</h3>
                <ul className="toolCatalog" aria-label="Services">
                    {catalog.map(entry => (
                        <li key={entry.name} className="toolCard">
                            <div className="accessText">
                                <div className="accessName">{entry.title}</div>
                                <div className="accessNote">{entry.about}</div>
                            </div>
                            <button type="button" className="secondaryButton" disabled={busy !== '' || Boolean(entry.connected_as)} aria-label={entry.connected_as ? `${entry.title} is ${signedIn.current[entry.connected_as] ? 'connected' : 'added'}` : `Connect ${entry.title}`} onClick={() => connect(entry.url, entry.name)}>
                                {entry.connected_as ? (signedIn.current[entry.connected_as] ? 'Connected' : 'Added') : busy === entry.url ? 'Connecting…' : 'Connect'}
                            </button>
                        </li>
                    ))}
                </ul>

                <h3>Any other server</h3>
                <form className="toolAdd" onSubmit={e => { e.preventDefault(); connect(address.trim(), null, keyName.trim().toUpperCase() || null); }}>
                    <label>Its address<input value={address} placeholder="https://mcp.example.com" spellCheck={false} autoComplete="off" required onChange={e => setAddress(e.target.value)} /></label>
                    <label title="Only for a service that gives you a key to paste and has no sign-in page. Save the key under Secrets first, and name that secret here">Its key, if it has no sign-in<input value={keyName} placeholder="Name of a secret, such as EXAMPLE_KEY" spellCheck={false} autoComplete="off" onChange={e => setKeyName(e.target.value)} /></label>
                    <button type="submit" className="secondaryButton" disabled={busy !== '' || !address.trim()}>{busy === address.trim() && busy ? 'Connecting…' : 'Connect'}</button>
                </form>

                <details className="toolProgram">
                    <summary>A program on this computer</summary>
                    <form className="toolAdd" onSubmit={addProgram}>
                        <label>Name<input value={program.name} placeholder="hostinger" spellCheck={false} autoComplete="off" required onChange={e => setProgram({ ...program, name: e.target.value })} /></label>
                        <label>Command that starts it<input value={program.command} placeholder="npx -y some-mcp-server" spellCheck={false} autoComplete="off" required onChange={e => setProgram({ ...program, command: e.target.value })} /></label>
                        <label>Secrets it needs<input value={program.needs} placeholder="Names of secrets, such as EXAMPLE_KEY" spellCheck={false} autoComplete="off" onChange={e => setProgram({ ...program, needs: e.target.value })} /></label>
                        <button type="submit" className="secondaryButton" disabled={busy !== ''}>Connect</button>
                    </form>
                </details>

                <div className="modalActions">
                    <button type="button" className="primaryButton" onClick={onClose}>Done</button>
                </div>
            </div>
        </div>
    );
}
