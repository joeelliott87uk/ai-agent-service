import { useEffect, useState } from 'react';
import { Trash2 } from 'lucide-react';
import { checkToolServer, deleteToolServer, getToolServers, saveToolServer } from '../api';
import type { ToolServer } from '../api';

// Tool servers the user connects, such as their hosting company's. Each is a program started on this machine whose tools
// every agent is then offered. The keys it needs are named here and kept with the secrets above
export default function ToolServers() {
    const [servers, setServers] = useState<ToolServer[]>([]);
    const [name, setName] = useState('');
    const [command, setCommand] = useState('');
    const [needs, setNeeds] = useState('');
    const [error, setError] = useState('');
    const [found, setFound] = useState<Record<string, string>>({});
    const [busy, setBusy] = useState('');

    useEffect(() => {
        getToolServers().then(setServers).catch(() => undefined);
    }, []);

    async function check(which: string) {
        setBusy(which);
        setError('');

        try {
            const tools = await checkToolServer(which);
            const asked = tools.filter(tool => tool.kind !== 'read').length;
            setFound(was => ({ ...was, [which]: `Working: ${tools.length} tool${tools.length === 1 ? '' : 's'}, ${asked} of them ask${asked === 1 ? 's' : ''} you first` }));
        } catch (problem) {
            setFound(was => ({ ...was, [which]: '' }));
            setError(problem instanceof Error ? problem.message : 'The tool server is not working');
        } finally {
            setBusy('');
        }
    }

    async function handleSave(e: React.FormEvent) {
        e.preventDefault();
        setError('');
        const which = name.trim().toLowerCase();

        try {
            setServers(await saveToolServer(which, command.trim(), needs.split(/[\s,]+/).filter(Boolean).map(secret => secret.toUpperCase())));
            setName('');
            setCommand('');
            setNeeds('');
            await check(which);
        } catch (problem) {
            setError(problem instanceof Error ? problem.message : 'Could not save the tool server');
        }
    }

    async function handleDelete(which: string) {
        setError('');

        try {
            setServers(await deleteToolServer(which));
        } catch (problem) {
            setError(problem instanceof Error ? problem.message : 'Could not remove the tool server');
        }
    }

    return (
        <section aria-label="Tool servers">
            <h2>Tool servers</h2>
            <p className="headshotHint">
                Connect a tool server (MCP), such as your hosting company's, and every agent can use its tools. Give the command that starts it on this
                computer and the names of the secrets it needs. Tools that only look run freely, tools that change something ask you first, and tools
                that can destroy something ask every time.
            </p>
            {error && <div className="agentError" role="alert">{error}</div>}
            {servers.length > 0 && (
                <ul className="secretList" aria-label="Connected tool servers">
                    {servers.map(server => (
                        <li key={server.name}>
                            <code>{server.name}</code>
                            <span className="secretSet">{found[server.name] || server.command}</span>
                            <button type="button" className="secondaryButton" disabled={busy === server.name} onClick={() => check(server.name)}>
                                {busy === server.name ? 'Checking...' : 'Check'}
                            </button>
                            <button type="button" className="iconButton" aria-label={`Remove ${server.name}`} onClick={() => handleDelete(server.name)}>
                                <Trash2 size={14} />
                            </button>
                        </li>
                    ))}
                </ul>
            )}
            <form className="agentForm" onSubmit={handleSave}>
                <label>
                    Server name
                    <input value={name} onChange={e => setName(e.target.value)} placeholder="hostinger" autoComplete="off" spellCheck={false} required />
                </label>
                <label>
                    Command that starts it
                    <input value={command} onChange={e => setCommand(e.target.value)} placeholder="npx -y -p hostinger-api-mcp hostinger-vps-mcp" autoComplete="off" spellCheck={false} required />
                </label>
                <label>
                    Secrets it needs
                    <input value={needs} onChange={e => setNeeds(e.target.value)} placeholder="HOSTINGER_API_TOKEN" autoComplete="off" spellCheck={false} />
                </label>
                <div className="modalActions">
                    <button type="submit" className="primaryButton" disabled={busy !== ''}>Connect server</button>
                </div>
            </form>
        </section>
    );
}
