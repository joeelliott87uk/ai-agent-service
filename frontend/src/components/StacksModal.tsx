import { useEffect, useState } from 'react';
import { getStacks, setStackPackages, sharePackages, type Stacks } from '../api';

function reason(problem: unknown, fallback: string) {
    return problem instanceof Error ? problem.message : fallback;
}

const asList = (text: string) => text.split(/[\s,]+/).filter(Boolean);

// Every stack a new project can start from, in one place: what each comes with, the packages of your own that go into
// every new project of it, and whether each kind of package is kept once for the whole computer
export default function StacksModal({ onClose }: { onClose: () => void }) {
    const [found, setFound] = useState<Stacks | null>(null);
    const [typed, setTyped] = useState<Record<string, string>>({});  // what is typed for a stack and not saved yet
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState('');
    const [said, setSaid] = useState('');

    useEffect(() => { getStacks().then(setFound).catch(problem => setError(reason(problem, 'Could not load the stacks'))); }, []);

    async function act(work: () => Promise<Stacks>, fallback: string, done: string) {
        setBusy(true);
        setError('');
        setSaid('');

        try {
            setFound(await work());
            setSaid(done);
        } catch (problem) {
            setError(reason(problem, fallback));
        } finally {
            setBusy(false);
        }
    }

    const taking = (found?.stacks ?? []).filter(stack => stack.packages);

    return (
        <div className="modalOverlay" onMouseDown={e => e.target === e.currentTarget && onClose()}>
            <div className="modal newProject stacksModal" role="dialog" aria-modal="true" aria-label="Stacks">
                <h2>Stacks</h2>
                <p className="headshotHint">Set a stack up once here and every new project of it starts with the same packages.</p>

                <div className="newField" role="group" aria-label="Kept once on this computer">
                    Kept once on this computer
                    {found?.store.map(kind => (
                        <div key={kind.kind} className="stackStore">
                            {kind.shared ? <span>{kind.title} packages: yes ({kind.installer}). A new project links them in and downloads nothing it has had before.</span> : (
                                <>
                                    <span>{kind.title} packages: no. They are downloaded again for every project ({kind.plain}).</span>
                                    <button type="button" className="linkButton" disabled={busy} onClick={() => act(() => sharePackages(kind.kind), 'Could not set that up', `${kind.title} packages are now kept once.`)}>Keep them once instead</button>
                                </>
                            )}
                        </div>
                    ))}
                </div>

                {taking.map(stack => {
                    const text = typed[stack.name] ?? stack.extra.join(' ');

                    return (
                        <div key={stack.name} className="newField" role="group" aria-label={stack.name}>
                            {stack.name}
                            <div className="stackPackages">
                                <label htmlFor={`stack-${stack.name}`}>{stack.listed.length ? `Comes with ${stack.listed.join(', ')}. ` : ''}Add to every new {stack.name} project:</label>
                                <div className="stackPackagesRow">
                                    <input id={`stack-${stack.name}`} value={text} placeholder={stack.packages === 'python' ? 'sqlalchemy pydantic-settings' : 'zustand @tanstack/react-query'} spellCheck={false} onChange={e => setTyped({ ...typed, [stack.name]: e.target.value })} />
                                    <button type="button" className="secondaryButton" disabled={busy || asList(text).join(' ') === stack.extra.join(' ')} onClick={() => act(() => setStackPackages(stack.name, asList(text)), 'Could not save those packages', `Saved for ${stack.name}.`).then(() => setTyped(({ [stack.name]: _saved, ...rest }) => rest))}>Save</button>
                                </div>
                            </div>
                        </div>
                    );
                })}

                <p className="headshotHint">For a project that already exists, open it and use Packages in the list beside its Run button.</p>
                {error && <div className="agentError" role="alert">{error}</div>}
                {said && <div className="gitSaid" role="status">{said}</div>}
                <div className="modalActions">
                    <button type="button" className="secondaryButton" onClick={onClose}>Close</button>
                </div>
            </div>
        </div>
    );
}
