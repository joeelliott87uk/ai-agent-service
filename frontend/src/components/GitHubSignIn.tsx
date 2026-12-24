import { useEffect, useState } from 'react';
import { getGitHub, signInGitHub, signOutGitHub, type GitHubStatus } from '../api';

const LOOK_MS = 2000;  // how often the sign-in is looked at while a code is waiting to be approved

function reason(problem: unknown, fallback: string) {
    return problem instanceof Error ? problem.message : fallback;
}

// Signing in to GitHub once, for the whole app. It is GitHub's own sign-in: a short code is shown here and approved on
// GitHub in the browser, so nothing is pasted or kept by this app. onChange is told whenever who is signed in changes
export default function GitHubSignIn({ onChange }: { onChange?: (status: GitHubStatus) => void }) {
    const [status, setStatus] = useState<GitHubStatus | null>(null);
    const [waiting, setWaiting] = useState<{ code: string; address: string } | null>(null);
    const [copied, setCopied] = useState(false);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState('');

    const take = (found: GitHubStatus) => { setStatus(found); onChange?.(found); return found; };

    useEffect(() => { getGitHub().then(take).catch(() => {}); }, []);

    // While a code waits to be approved, the sign-in is looked at until it has gone through
    useEffect(() => {
        if (!waiting) return;

        const timer = window.setInterval(() => getGitHub(true).then(found => { if (take(found).signed_in) setWaiting(null); }).catch(() => {}), LOOK_MS);

        return () => window.clearInterval(timer);
    }, [waiting]);

    async function connect() {
        setBusy(true);
        setError('');

        try {
            setWaiting(await signInGitHub());
        } catch (problem) {
            setError(reason(problem, 'Could not start the sign-in'));
        } finally {
            setBusy(false);
        }
    }

    if (!status) return <div className="codeNone">Checking the GitHub sign-in…</div>;

    return (
        <div className="gitHub" role="group" aria-label="GitHub sign-in">
            {error && <div className="agentError" role="alert">{error}</div>}
            {!status.installed && (
                <p className="headshotHint">
                    Signing in uses GitHub's own program, which is not on this computer. {status.install ? <>Install it by running <code>{status.install}</code> in a terminal, then come back here.</> : 'Install the GitHub CLI, then come back here.'}
                </p>
            )}
            {status.installed && status.signed_in && (
                <div className="gitHubRow">
                    <span className="light green" />
                    <span className="gitHubWho">Signed in to GitHub as <strong>{status.login}</strong></span>
                    <button type="button" className="linkButton" onClick={() => signOutGitHub().then(take).catch(problem => setError(reason(problem, 'Could not sign out')))}>Sign out</button>
                </div>
            )}
            {status.installed && !status.signed_in && !waiting && (
                <>
                    <p className="headshotHint">Sign in once and the whole app works as you on GitHub: this panel, your terminals and your agents.</p>
                    <button type="button" className="primaryButton gitHubWide" disabled={busy} onClick={connect}>{busy ? 'Starting…' : 'Connect GitHub'}</button>
                </>
            )}
            {waiting && !status.signed_in && (
                <div className="gitHubCode" role="status">
                    <span>Enter this code on GitHub:</span>
                    <strong aria-label="Code to enter on GitHub">{waiting.code}</strong>
                    <button type="button" className="secondaryButton gitHubWide" onClick={() => { navigator.clipboard?.writeText(waiting.code).then(() => setCopied(true)).catch(() => {}); window.open(waiting.address, '_blank', 'noopener'); }}>{copied ? 'Copied. Open GitHub again' : 'Copy the code and open GitHub'}</button>
                    <span className="accessNote">Waiting for you to approve it there. This fills in by itself.</span>
                    <button type="button" className="linkButton" onClick={() => setWaiting(null)}>Cancel</button>
                </div>
            )}
        </div>
    );
}
