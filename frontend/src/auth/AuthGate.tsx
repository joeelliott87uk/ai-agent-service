import { createContext, useCallback, useContext, useEffect, useMemo, useState, type FormEvent, type ReactNode } from 'react';

type Status = { required: boolean; user: string | null; setup_needed: boolean; setup_allowed: boolean };

type AuthValue = { user: string | null; signOut: () => Promise<void> };

const AuthContext = createContext<AuthValue>({ user: null, signOut: async () => {} });

export function useAuth() {
    return useContext(AuthContext);
}

async function readProblem(response: Response, fallback: string) {
    const data = await response.json().catch(() => null);

    return typeof data?.detail === 'string' ? data.detail : fallback;
}

function Card({ title, children }: { title: string; children: ReactNode }) {
    return (
        <div className="authPage">
            <div className="authCard">
                <h1>{title}</h1>
                {children}
            </div>
        </div>
    );
}

function SignInForm({ onDone }: { onDone: () => void }) {
    const [username, setUsername] = useState('');
    const [password, setPassword] = useState('');
    const [error, setError] = useState('');
    const [busy, setBusy] = useState(false);

    async function submit(e: FormEvent) {
        e.preventDefault();
        setBusy(true);
        setError('');

        try {
            const response = await fetch('/api/auth/login', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ username, password }),
            });

            if (!response.ok) {
                setError(await readProblem(response, 'Could not sign in.'));
                return;
            }

            onDone();
        } catch {
            setError('Could not reach the server.');
        } finally {
            setBusy(false);
        }
    }

    return (
        <Card title="Sign in">
            <form className="agentForm" onSubmit={submit}>
                <label>
                    Username
                    <input value={username} onChange={e => setUsername(e.target.value)} autoComplete="username" autoFocus required />
                </label>
                <label>
                    Password
                    <input type="password" value={password} onChange={e => setPassword(e.target.value)} autoComplete="current-password" required />
                </label>
                {error && <p className="authError" role="alert">{error}</p>}
                <button type="submit" className="primaryButton" disabled={busy}>{busy ? 'Signing in…' : 'Sign in'}</button>
            </form>
        </Card>
    );
}

function SetupForm({ onDone }: { onDone: () => void }) {
    const [username, setUsername] = useState('');
    const [password, setPassword] = useState('');
    const [again, setAgain] = useState('');
    const [error, setError] = useState('');
    const [busy, setBusy] = useState(false);

    async function submit(e: FormEvent) {
        e.preventDefault();

        if (password !== again) {
            setError('The two passwords are different.');
            return;
        }

        setBusy(true);
        setError('');

        try {
            const response = await fetch('/api/auth/setup', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ username, password }),
            });

            if (!response.ok) {
                setError(await readProblem(response, 'Could not create the account.'));
                return;
            }

            onDone();
        } catch {
            setError('Could not reach the server.');
        } finally {
            setBusy(false);
        }
    }

    return (
        <Card title="Create your account">
            <p className="authHint">There is no account yet. This one is the owner. Use at least 10 characters for the password.</p>
            <form className="agentForm" onSubmit={submit}>
                <label>
                    Username
                    <input value={username} onChange={e => setUsername(e.target.value)} autoComplete="username" autoFocus required />
                </label>
                <label>
                    Password
                    <input type="password" value={password} onChange={e => setPassword(e.target.value)} autoComplete="new-password" required />
                </label>
                <label>
                    Password again
                    <input type="password" value={again} onChange={e => setAgain(e.target.value)} autoComplete="new-password" required />
                </label>
                {error && <p className="authError" role="alert">{error}</p>}
                <button type="submit" className="primaryButton" disabled={busy}>{busy ? 'Creating…' : 'Create account'}</button>
            </form>
        </Card>
    );
}

export default function AuthGate({ children }: { children: ReactNode }) {
    const [status, setStatus] = useState<Status | null>(null);
    const [unreachable, setUnreachable] = useState(false);

    const load = useCallback(async () => {
        try {
            const response = await fetch('/api/auth/status');
            if (!response.ok) throw new Error('status');
            setStatus(await response.json());
            setUnreachable(false);
        } catch {
            setUnreachable(true);
        }
    }, []);

    useEffect(() => {
        load();
    }, [load]);

    // A sign-in can end while the page is open, such as when it expires. Any call that comes back refused sends the person to the sign-in page
    useEffect(() => {
        const original = window.fetch;

        window.fetch = async (...args: Parameters<typeof fetch>) => {
            const response = await original(...args);
            const url = typeof args[0] === 'string' ? args[0] : args[0] instanceof URL ? args[0].pathname : args[0].url;

            if (response.status === 401 && url.startsWith('/api/') && !url.startsWith('/api/auth/')) {
                setStatus(current => (current ? { ...current, user: null } : current));
            }

            return response;
        };

        return () => {
            window.fetch = original;
        };
    }, []);

    const signOut = useCallback(async () => {
        await fetch('/api/auth/logout', { method: 'POST' }).catch(() => {});
        await load();
    }, [load]);

    const value = useMemo(() => ({ user: status?.user ?? null, signOut }), [status?.user, signOut]);

    if (unreachable) {
        return (
            <Card title="Cannot reach the server">
                <p className="authHint">Check that the backend is running, then try again.</p>
                <button type="button" className="primaryButton" onClick={load}>Try again</button>
            </Card>
        );
    }

    if (!status) return null;

    if (status.required && !status.user) {
        if (status.setup_needed && status.setup_allowed) return <SetupForm onDone={load} />;

        if (status.setup_needed) {
            return (
                <Card title="No account yet">
                    <p className="authHint">
                        The first account has to be made on the server. Set ADMIN_USERNAME and ADMIN_PASSWORD in the backend .env and restart,
                        or run <code>python -m app.auth.cli your-name</code> in the backend folder.
                    </p>
                    <button type="button" className="primaryButton" onClick={load}>Check again</button>
                </Card>
            );
        }

        return <SignInForm onDone={load} />;
    }

    return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}