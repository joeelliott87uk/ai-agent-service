import { Component, lazy, Suspense, useEffect, useRef, useState, type ReactNode } from 'react';
import { ChevronDown, ChevronRight, File, FilePlus, Folder, FolderOpen, Lock, RefreshCw, Save, X } from 'lucide-react';
import { FileChanged, getProjectFile, getProjectFiles, saveProjectFile, type Project, type ProjectFolder } from '../api';
import QuickOpen from './QuickOpen';

// The editor is heavy, so it is fetched when the first file is opened and not before
const CodeEditor = lazy(() => import('./CodeEditor'));

// If the editor itself cannot be fetched, the page says so in its place and everything else carries on working
class EditorGuard extends Component<{ children: ReactNode }, { failed: boolean }> {
    state = { failed: false };

    static getDerivedStateFromError() {
        return { failed: true };
    }

    render() {
        if (!this.state.failed) return this.props.children;

        return <div className="editEmpty" role="alert">The editor could not be loaded. Its package may not be installed yet: run start.bat restart, then open this page again.</div>;
    }
}

// A file that has a tab. saved is what is on disk as far as this page knows, and current is what is in the editor
type OpenFile = {
    path: string;
    name: string;
    saved: string;
    current: string;
    version: string;
    bom: boolean;
    locked_by: string | null;
    revision: number;  // goes up each time the file is read from disk again
    changed: boolean;  // it was changed on disk after it was opened, and a save was refused because of it
};

function reason(problem: unknown, fallback: string) {
    return problem instanceof Error ? problem.message : fallback;
}

function parentOf(path: string) {
    return path.includes('/') ? path.slice(0, path.lastIndexOf('/')) : '';
}

// The working part of a project: its files down the left, and the ones that are open in tabs on the right
export default function ProjectFiles({ project }: { project: Project }) {
    const [folders, setFolders] = useState<Record<string, ProjectFolder>>({});
    const [expanded, setExpanded] = useState<string[]>([]);
    const [files, setFiles] = useState<OpenFile[]>([]);
    const [active, setActive] = useState<string | null>(null);
    const [finding, setFinding] = useState(false);
    const [naming, setNaming] = useState<string | null>(null);  // the path being typed for a new file, while one is
    const [error, setError] = useState('');
    const [saving, setSaving] = useState(false);
    const state = useRef({ files, active });
    const typed = useRef<Record<string, string>>({});  // what is in the editor for each file, the instant it is typed. A save straight after a keystroke must not miss it
    const busy = useRef(false);  // a save is on its way, so a second press of Ctrl+S does not send the same file twice

    state.current = { files, active };

    const shown = files.find(file => file.path === active) ?? null;
    const unsaved = files.some(file => file.current !== file.saved);

    function load(path: string) {
        return getProjectFiles(project.id, path)
            .then(found => setFolders(prev => ({ ...prev, [path]: found })))
            .catch(problem => setError(reason(problem, 'Could not open that folder')));
    }

    useEffect(() => { load(''); }, [project.id]);

    // What is locked shows in the tree, so the tree is read again when the locks change
    useEffect(() => {
        Object.keys(folders).forEach(load);
    }, [project.locked.map(item => item.path).join('\n')]);

    // Leaving with unsaved work asks first
    useEffect(() => {
        if (!unsaved) return;

        const ask = (e: BeforeUnloadEvent) => { e.preventDefault(); };
        window.addEventListener('beforeunload', ask);
        return () => window.removeEventListener('beforeunload', ask);
    }, [unsaved]);

    // Ctrl+S saves and Ctrl+P finds a file wherever the cursor is, not only inside the editor
    useEffect(() => {
        function handleKey(e: KeyboardEvent) {
            if (e.defaultPrevented || !(e.ctrlKey || e.metaKey) || e.altKey || e.shiftKey) return;  // the editor has its own, and has dealt with it

            if (e.key.toLowerCase() === 's') {
                e.preventDefault();
                save();
            } else if (e.key.toLowerCase() === 'p') {
                e.preventDefault();
                setFinding(true);
            }
        }

        window.addEventListener('keydown', handleKey);
        return () => window.removeEventListener('keydown', handleKey);
    }, [project.id]);

    function toggle(path: string) {
        if (expanded.includes(path)) {
            setExpanded(prev => prev.filter(other => other !== path));
            return;
        }

        setExpanded(prev => [...prev, path]);
        load(path);
    }

    function refresh() {
        setError('');
        ['', ...expanded].forEach(load);
    }

    async function open(path: string) {
        setError('');
        setFinding(false);

        if (state.current.files.some(file => file.path === path)) {
            setActive(path);
            return;
        }

        try {
            const found = await getProjectFile(project.id, path);

            setFiles(prev => (prev.some(file => file.path === found.path) ? prev : [...prev, { ...found, saved: found.content, current: found.content, revision: 0, changed: false }]));
            setActive(found.path);
        } catch (problem) {
            setError(reason(problem, 'Could not open that file'));
        }
    }

    function update(path: string, change: Partial<OpenFile>) {
        setFiles(prev => prev.map(file => (file.path === path ? { ...file, ...change } : file)));
    }

    // Saves the file being shown. over true saves it over whatever is on disk, after the person has said so
    async function save(over = false) {
        const file = state.current.files.find(found => found.path === state.current.active);

        const content = file ? typed.current[file.path] ?? file.current : '';

        if (!file || busy.current || (content === file.saved && !over)) return;

        busy.current = true;
        setSaving(true);
        setError('');

        try {
            const done = await saveProjectFile(project.id, { path: file.path, content, version: over ? null : file.version, bom: file.bom });

            update(file.path, { saved: content, version: done.version, locked_by: done.locked_by, changed: false });
        } catch (problem) {
            if (problem instanceof FileChanged) update(file.path, { changed: true });
            else setError(reason(problem, 'Could not save the file'));
        } finally {
            busy.current = false;
            setSaving(false);
        }
    }

    // Reads the file from disk again and drops what was typed, after the person has said so
    async function reload(path: string) {
        setError('');

        try {
            const found = await getProjectFile(project.id, path);
            const before = state.current.files.find(file => file.path === path);

            delete typed.current[path];
            update(path, { ...found, saved: found.content, current: found.content, revision: (before?.revision ?? 0) + 1, changed: false });
        } catch (problem) {
            setError(reason(problem, 'Could not read the file again'));
        }
    }

    function close(path: string) {
        const file = files.find(found => found.path === path);

        if (file && file.current !== file.saved && !window.confirm(`Close ${file.name} without saving? What you changed in it will be lost.`)) return;

        delete typed.current[path];

        const left = files.filter(found => found.path !== path);
        const at = files.findIndex(found => found.path === path);

        setFiles(left);
        if (active === path) setActive(left[Math.min(at, left.length - 1)]?.path ?? null);
    }

    async function create(path: string) {
        const wanted = path.trim().replace(/\\/g, '/').replace(/^\/+/, '');

        if (!wanted) return;

        setError('');

        try {
            const made = await saveProjectFile(project.id, { path: wanted, content: '', version: null, create: true });
            const above: string[] = [];

            for (let folder = parentOf(made.path); folder; folder = parentOf(folder)) above.push(folder);

            setNaming(null);
            setExpanded(prev => [...new Set([...prev, ...above])]);
            await Promise.all(['', ...above].map(load));
            await open(made.path);
        } catch (problem) {
            setError(reason(problem, 'Could not make that file'));
        }
    }

    function rows(path: string, depth: number): React.ReactNode {
        const folder = folders[path];

        if (!folder) return null;

        return (
            <>
                {folder.entries.map(entry => {
                    const isOpen = entry.kind === 'folder' && expanded.includes(entry.path);
                    const note = entry.locked_by ? `Locked for agents${entry.locked_by === entry.path ? '' : ` with ${entry.locked_by}`}` : undefined;

                    return (
                        <div key={entry.path} role="none">
                            <button
                                type="button" role="treeitem" aria-expanded={entry.kind === 'folder' ? isOpen : undefined} aria-selected={entry.path === active}
                                className={`treeRow ${entry.path === active ? 'active' : ''}`} style={{ paddingLeft: `${0.5 + depth * 0.875}rem` }} title={entry.path}
                                onClick={() => (entry.kind === 'folder' ? toggle(entry.path) : open(entry.path))}
                            >
                                <span className="treeTwist">{entry.kind === 'folder' && (isOpen ? <ChevronDown size={14} /> : <ChevronRight size={14} />)}</span>
                                {entry.kind === 'folder' ? (isOpen ? <FolderOpen size={15} /> : <Folder size={15} />) : <File size={15} />}
                                <span className="treeName">{entry.name}</span>
                                {entry.locked_by && <span className="treeLock" title={note} aria-label={note}><Lock size={12} /></span>}
                            </button>
                            {isOpen && <div role="group">{rows(entry.path, depth + 1)}</div>}
                        </div>
                    );
                })}
                {folder.entries.length === 0 && depth > 0 && <div className="treeEmpty" style={{ paddingLeft: `${1.875 + depth * 0.875}rem` }}>Empty</div>}
                {folder.more && <div className="treeEmpty" style={{ paddingLeft: `${1.875 + depth * 0.875}rem` }}>More files than can be shown here</div>}
            </>
        );
    }

    return (
        <div className="codeWork">
            <aside className="codeTree" aria-label="Files">
                <div className="treeHead">
                    <span>Files</span>
                    <button type="button" className="treeButton" aria-label="New file" title="New file" onClick={() => setNaming(active ? `${parentOf(active)}${parentOf(active) ? '/' : ''}` : '')}><FilePlus size={15} /></button>
                    <button type="button" className="treeButton" aria-label="Read the files again" title="Read the files again" onClick={refresh}><RefreshCw size={14} /></button>
                </div>
                {naming !== null && (
                    <form className="treeNew" onSubmit={e => { e.preventDefault(); create(naming); }}>
                        <input
                            autoFocus aria-label="Path of the new file" value={naming} placeholder="folder/name.ext" spellCheck={false}
                            onChange={e => setNaming(e.target.value)} onKeyDown={e => e.key === 'Escape' && setNaming(null)}
                        />
                    </form>
                )}
                <div className="treeList" role="tree" aria-label={`Files in ${project.name}`}>
                    {rows('', 0)}
                    {folders['']?.entries.length === 0 && <div className="treeEmpty">This folder is empty.</div>}
                </div>
            </aside>

            <section className="codeEdit" aria-label="Editor">
                {files.length > 0 && (
                    <div className="editTabs" role="tablist" aria-label="Open files">
                        {files.map(file => (
                            <div key={file.path} className={`editTab ${file.path === active ? 'active' : ''}`}>
                                <button type="button" role="tab" aria-selected={file.path === active} className="editTabName" title={file.path} onClick={() => setActive(file.path)}>
                                    {file.name}{file.current !== file.saved && <span className="editDot" aria-label="Not saved" title="Not saved" />}
                                </button>
                                <button type="button" className="editTabClose" aria-label={`Close ${file.name}`} onClick={() => close(file.path)}><X size={13} /></button>
                            </div>
                        ))}
                    </div>
                )}

                {error && <div className="agentError editNote" role="alert">{error}</div>}

                {shown?.changed && (
                    <div className="editChanged" role="alert">
                        <span>{shown.name} was changed on disk after you opened it, so it was not saved.</span>
                        <button type="button" className="secondaryButton" onClick={() => reload(shown.path)}>Load the one on disk</button>
                        <button type="button" className="secondaryButton" onClick={() => save(true)}>Save mine over it</button>
                    </div>
                )}

                {shown ? (
                    <EditorGuard>
                    <Suspense fallback={<div className="editEmpty">Loading the editor…</div>}>
                        <CodeEditor
                            projectId={project.id} file={{ path: shown.path, content: shown.current, revision: shown.revision }} open={files.map(file => file.path)}
                            onChange={(path, content) => { typed.current[path] = content; update(path, { current: content }); }} onSave={() => save()} onQuickOpen={() => setFinding(true)}
                        />
                    </Suspense>
                    </EditorGuard>
                ) : (
                    <div className="editEmpty">Open a file from the left, or press Ctrl+P to find one by name.</div>
                )}

                {shown && (
                    <div className="editStatus">
                        <span className="editPath" title={shown.path}>{shown.path}</span>
                        {shown.locked_by && <span className="folderTag">Locked for agents</span>}
                        <span className="editState">{shown.current === shown.saved ? 'Saved' : 'Not saved'}</span>
                        <button type="button" className="secondaryButton" disabled={saving || shown.current === shown.saved} onClick={() => save()}>
                            <Save size={14} />
                            Save
                        </button>
                    </div>
                )}
            </section>

            {finding && <QuickOpen projectId={project.id} onOpen={open} onClose={() => setFinding(false)} />}
        </div>
    );
}
