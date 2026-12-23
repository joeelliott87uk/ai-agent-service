import { useEffect, useState } from 'react';
import { Trash2 } from 'lucide-react';
import { deleteSecret, getSecrets, saveSecret } from '../api';
import ToolServers from './ToolServers';
import type { SecretName } from '../api';

type Props = { onClose: () => void };

// Keys for the apps agents build, entered once. A value is typed here and never shown again, to the user or to a model
export default function SecretsModal({ onClose }: Props) {
    const [secrets, setSecrets] = useState<SecretName[] | null>(null);
    const [name, setName] = useState('');
    const [value, setValue] = useState('');
    const [error, setError] = useState('');
    const [saving, setSaving] = useState(false);

    useEffect(() => {
        getSecrets().then(setSecrets).catch(problem => setError(problem instanceof Error ? problem.message : 'Could not load the secrets'));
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
        setSaving(true);
        setError('');

        try {
            setSecrets(await saveSecret(name.trim().toUpperCase(), value));
            setName('');
            setValue('');
        } catch (problem) {
            setError(problem instanceof Error ? problem.message : 'Could not save the secret');
        } finally {
            setSaving(false);
        }
    }

    async function handleDelete(which: string) {
        setError('');

        try {
            setSecrets(await deleteSecret(which));
        } catch (problem) {
            setError(problem instanceof Error ? problem.message : 'Could not delete the secret');
        }
    }

    return (
        <div className="modalOverlay" onMouseDown={e => { if (e.target === e.currentTarget) onClose(); }}>
            <div className="modal" role="dialog" aria-modal="true" aria-label="Secrets">
                <h2>Secrets</h2>
                <p className="headshotHint">
                    Keys for the apps your agents build, such as a payment provider's test key. Each reaches the agent's commands and servers as an
                    environment variable with the name you give it. An agent is told the names and never a value, and a value cannot be read back here.
                </p>
                <p className="headshotHint">
                    To let agents work on your own server, save <code>SERVER_HOST</code> and <code>SERVER_SSH_KEY</code> (the private key, pasted whole), and{' '}
                    <code>SERVER_USER</code> or <code>SERVER_PORT</code> if they are not root and 22. Every command on the server asks you first.
                </p>
                {error && <div className="agentError" role="alert">{error}</div>}
                {secrets && secrets.length === 0 && <p className="headshotHint">No secrets yet.</p>}
                {secrets && secrets.length > 0 && (
                    <ul className="secretList" aria-label="Saved secrets">
                        {secrets.map(secret => (
                            <li key={secret.name}>
                                <code>{secret.name}</code>
                                <span className="secretSet">set {new Date(secret.updated_at).toLocaleDateString()}</span>
                                <button type="button" className="iconButton" aria-label={`Delete ${secret.name}`} onClick={() => handleDelete(secret.name)}>
                                    <Trash2 size={14} />
                                </button>
                            </li>
                        ))}
                    </ul>
                )}
                <form className="agentForm" onSubmit={handleSave}>
                    <label>
                        Name
                        <input value={name} onChange={e => setName(e.target.value)} placeholder="STRIPE_SECRET_KEY" autoComplete="off" spellCheck={false} required />
                    </label>
                    <label>
                        Value
                        <input type="password" value={value} onChange={e => setValue(e.target.value)} autoComplete="new-password" required />
                    </label>
                    <div className="modalActions">
                        <button type="button" className="secondaryButton" onClick={onClose}>Close</button>
                        <button type="submit" className="primaryButton" disabled={saving}>Save secret</button>
                    </div>
                </form>
                <ToolServers />
            </div>
        </div>
    );
}
