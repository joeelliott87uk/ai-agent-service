import { useCallback, useEffect, useImperativeHandle, useRef, useState, forwardRef } from 'react';
import { ChevronDown, Play, Trash2 } from 'lucide-react';
import { changePackages, getPackagePlaces, getRuns, runFile, setOwnRuns, startRun, type PackagePlace, type Runs } from '../api';

type RunControlProps = {
    projectId: string;
    file: string | null;  // the file that is open, as a path in the project
    onTerminal: (id: string) => void;  // show the terminal something runs in
    onError: (message: string) => void;
};

export type RunHandle = { runFile: () => void };

function reason(problem: unknown, fallback: string) {
    return problem instanceof Error ? problem.message : fallback;
}

// Running things, in the bar across the top: one button for the file that is open, and a list of the project's
// commands, found by its files or kept by the owner. Each runs in a terminal of its own
const RunControl = forwardRef<RunHandle, RunControlProps>(function RunControl({ projectId, file, onTerminal, onError }, handle) {
    const [runs, setRuns] = useState<Runs | null>(null);
    const [open, setOpen] = useState(false);
    const [adding, setAdding] = useState<{ name: string; folder: string; command: string } | null>(null);
    const [places, setPlaces] = useState<PackagePlace[] | null>(null);  // where packages go, once Packages is opened
    const [packages, setPackages] = useState<{ place: number; names: string } | null>(null);
    const [busy, setBusy] = useState(false);
    const box = useRef<HTMLDivElement>(null);

    const load = useCallback(() => getRuns(projectId).then(setRuns).catch(() => {}), [projectId]);

    useEffect(() => { load(); }, [load]);

    useEffect(() => {
        if (!open) return;

        const away = (e: MouseEvent) => { if (!box.current?.contains(e.target as Node)) { setOpen(false); setAdding(null); setPackages(null); } };
        const key = (e: KeyboardEvent) => { if (e.key === 'Escape') { setOpen(false); setAdding(null); setPackages(null); } };

        window.addEventListener('mousedown', away);
        window.addEventListener('keydown', key);
        return () => { window.removeEventListener('mousedown', away); window.removeEventListener('keydown', key); };
    }, [open]);

    const runnable = file !== null && (runs?.files ?? []).some(end => file.toLowerCase().endsWith(end));
    const name = file?.split('/').pop() ?? '';

    async function act(work: () => Promise<{ id: string }>, fallback: string) {
        setBusy(true);

        try {
            onTerminal((await work()).id);
            setOpen(false);
        } catch (problem) {
            onError(reason(problem, fallback));
        } finally {
            setBusy(false);
        }
    }

    const thisFile = () => { if (runnable && file) act(() => runFile(projectId, file), 'Could not run that file'); };

    useImperativeHandle(handle, () => ({ runFile: thisFile }));

    async function saveOwn(next: { name: string; folder: string; command: string }[]) {
        setBusy(true);

        try {
            setRuns(await setOwnRuns(projectId, next));
            setAdding(null);
        } catch (problem) {
            onError(reason(problem, 'Could not save your commands'));
        } finally {
            setBusy(false);
        }
    }

    const own = (runs?.commands ?? []).filter(command => command.own).map(({ name, folder, command }) => ({ name, folder, command }));

    return (
        <div className="runControl" ref={box}>
            <button type="button" className="serverButton" disabled={busy || !runnable} title={runnable ? `Run ${name} (Ctrl+F5)` : file ? 'There is no way set up to run this kind of file' : 'Open a file to run it'} onClick={thisFile}>
                <Play size={13} />Run{runnable ? ` ${name}` : ''}
            </button>
            <button type="button" className="ideButton" aria-label="Commands to run" aria-haspopup="menu" aria-expanded={open} title="This project's commands" onClick={() => { setOpen(!open); if (!open) load(); }}><ChevronDown size={14} /></button>
            {open && (
                <div className="menuPopup runMenu" role="menu" aria-label="Commands to run">
                    {(runs?.commands ?? []).map(command => (
                        <div key={command.key} className="runRow">
                            <button type="button" role="menuitem" disabled={busy} title={command.command} onClick={() => act(() => startRun(projectId, command.key), 'Could not run that')}>
                                <span>{command.name}</span><span className="runWhere">{command.folder || command.command}</span>
                            </button>
                            {command.own && <button type="button" className="treeButton" aria-label={`Remove ${command.name}`} title="Remove this command of yours" disabled={busy} onClick={() => saveOwn(own.filter((_, index) => `own:${index}` !== command.key))}><Trash2 size={12} /></button>}
                        </div>
                    ))}
                    {runs && runs.commands.length === 0 && !adding && <p className="headshotHint runNone">Nothing to run was found in this project's files.</p>}
                    {adding ? (
                        <form className="runAdd" aria-label="A command of your own" onSubmit={e => { e.preventDefault(); saveOwn([...own, adding]); }}>
                            <input autoFocus aria-label="Name" placeholder="What to call it" value={adding.name} maxLength={80} onChange={e => setAdding({ ...adding, name: e.target.value })} />
                            <input aria-label="Command" placeholder="The command, such as python train.py --epochs 3" value={adding.command} spellCheck={false} onChange={e => setAdding({ ...adding, command: e.target.value })} />
                            <input aria-label="Folder" placeholder="Folder in the project. Empty is the top" value={adding.folder} spellCheck={false} onChange={e => setAdding({ ...adding, folder: e.target.value })} />
                            <button type="submit" className="primaryButton" disabled={busy || !adding.name.trim() || !adding.command.trim()}>Save</button>
                        </form>
                    ) : (
                        <button type="button" role="menuitem" onClick={() => { setAdding({ name: '', folder: '', command: '' }); setPackages(null); }}>Add a command of your own…</button>
                    )}
                    {packages && places ? (
                        <form className="runAdd" aria-label="Packages" onSubmit={e => { e.preventDefault(); const place = places[packages.place]; if (place) act(() => changePackages(projectId, place, packages.names.split(/[\s,]+/).filter(Boolean)), 'Could not add those').then(() => setPackages(null)); }}>
                            {places.length === 0 && <p className="headshotHint runNone">No folder of this project takes packages yet: it has no requirements.txt and no package.json.</p>}
                            {places.length > 0 && (
                                <>
                                    <select aria-label="Where" value={packages.place} onChange={e => setPackages({ ...packages, place: Number(e.target.value) })}>
                                        {places.map((place, index) => <option key={`${place.kind} ${place.folder}`} value={index}>{place.title} in {place.folder || 'the top folder'} ({place.listed.length} listed)</option>)}
                                    </select>
                                    <input autoFocus aria-label="Packages to add" placeholder="Packages to add, such as sqlalchemy httpx" value={packages.names} spellCheck={false} onChange={e => setPackages({ ...packages, names: e.target.value })} />
                                    <div className="runAddWays">
                                        <button type="submit" className="primaryButton" disabled={busy || !packages.names.trim()}>Add</button>
                                        <button type="button" className="secondaryButton" disabled={busy} title="Brings every package this folder lists up to date" onClick={() => { const place = places[packages.place]; if (place) act(() => changePackages(projectId, place, [], true), 'Could not update them').then(() => setPackages(null)); }}>Update all</button>
                                    </div>
                                </>
                            )}
                        </form>
                    ) : (
                        <button type="button" role="menuitem" onClick={() => { setAdding(null); setPackages({ place: 0, names: '' }); getPackagePlaces(projectId).then(setPlaces).catch(problem => onError(reason(problem, 'Could not load the packages'))); }}>Packages…</button>
                    )}
                </div>
            )}
        </div>
    );
});

export default RunControl;
