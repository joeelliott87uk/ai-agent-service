import { lazy, Suspense, useEffect, useRef, useState, type ReactNode } from 'react';
import { ChevronDown, ChevronRight, Ellipsis, File, FilePlus, Folder, FolderOpen, FolderPlus, Lock, RefreshCw, X } from 'lucide-react';
import {
    CODE_DEFAULTS, FileChanged, deleteFromProject, getCodeSettings, getFileMarks, getProjectFile, getProjectFiles, makeProjectFolder, moveInProject, restoreToProject,
    saveCodeSettings, saveProjectFile, type CodeSettings, type CodeNote, type FileMarks, type Project, type ProjectEntry, type ProjectFolder,
} from '../api';
import type { Problem } from '../api';
import { askEditor } from './editorActions';
import CodeSettingsModal, { THEME_NAMES } from './CodeSettingsModal';
import CommandPalette, { type Command } from './CommandPalette';
import LoadGuard from './LoadGuard';
import QuickOpen from './QuickOpen';

// The editor is heavy, so it is fetched when the first file is opened and not before
const CodeEditor = lazy(() => import('./CodeEditor'));

const LOOK_MS = 3000;  // how often the tree is read again, so files made by a command or an agent show up without being asked for
const AUTOSAVE_MS = 1000;  // how long typing must pause before a file is saved by itself, when the owner has asked for that
const DARK = new Set(['vs-dark', 'hc-black']);  // the editor's themes that are dark, so the frame around it goes dark with them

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

// What is being typed into the box above the tree: the path of something new, or the new path of something that is there
type Naming = { what: 'file' | 'folder' | 'move'; value: string; source?: string };

function reason(problem: unknown, fallback: string) {
    return problem instanceof Error ? problem.message : fallback;
}

function parentOf(path: string) {
    return path.includes('/') ? path.slice(0, path.lastIndexOf('/')) : '';
}

function nameOf(path: string) {
    return path.slice(path.lastIndexOf('/') + 1);
}

function under(path: string, other: string) {
    return path === other || path.startsWith(`${other}/`);
}

// A path after something above it, or it, was moved from one place to another
function moved(path: string, from: string, to: string) {
    return under(path, from) ? `${to}${path.slice(from.length)}` : path;
}

// Something other than a file that has a tab beside the files, such as the page a server is showing
export type View = { id: string; name: string; body: ReactNode; close: () => void };

// Where the cursor is in the file being shown, and what kind of file the editor takes it for
type Place = { line: number; column: number; language: string; selected: [number, number] | null };

// What agents have changed that the owner has not settled: each file by its path and how it stands, and a few characters that
// differ whenever any of that moves, so what is drawn from it is read again
export type AgentsWork = {
    touched: Record<string, string>;
    tick: string;
    notes?: CodeNote[];  // comments agents left on the project's code
    onResolveNote?: (id: string) => void;
    onSelection?: (chosen: { path: string; first: number; last: number; text: string }) => void;  // lines the owner wants an agent pointed at
    problems?: Problem[];  // what the language servers say is wrong in the project
    onText?: (path: string, text: string) => void;  // told what a file holds each time it is shown or changed
    onUses?: (places: { path: string; line: number; column: number }[]) => void;  // shown every use of a name
    // The debugger's marks: breakpoints by file, where it is stopped, and what a click beside a line's number does
    breaks?: { points: Record<string, { line: number }[]>; stopped: { path: string; line: number } | null; onToggle: (path: string, line: number) => void };
};

const NO_WORK: AgentsWork = { touched: {}, tick: '' };
const TOUCH: Record<string, string> = { added: 'A', changed: 'M', deleted: 'D' };

// The working parts of a project, for the window to lay out: the files, the open ones in their tabs, and one line that
// says how the file being shown stands. onProject is told when something done here changed the project itself, such as
// a lock moving with a renamed folder. more is what else the window can do, offered in the same list of commands, and
// views are what else has a tab
export function useProjectFiles(project: Project, onProject?: (project: Project) => void, more: Command[] = [], views: View[] = [], agents: AgentsWork = NO_WORK) {
    const [folders, setFolders] = useState<Record<string, ProjectFolder>>({});
    const [expanded, setExpanded] = useState<string[]>([]);
    const [files, setFiles] = useState<OpenFile[]>([]);
    const [active, setActive] = useState<string | null>(null);
    const [finding, setFinding] = useState(false);
    const [commanding, setCommanding] = useState(false);
    const [setting, setSetting] = useState(false);
    const [settings, setSettings] = useState<CodeSettings>(CODE_DEFAULTS);
    const [naming, setNaming] = useState<Naming | null>(null);
    const [menu, setMenu] = useState<{ entry: ProjectEntry; x: number; y: number } | null>(null);
    const [savedTimes, setSavedTimes] = useState(0);  // goes up each time a file is saved, for what runs again on save
    const [renaming, setRenaming] = useState<{ path: string; value: string } | null>(null);  // the row whose name is being typed over, in place
    const [dropOn, setDropOn] = useState<string | null>(null);  // the folder a dragged row would land in: '' is the top of the project
    const dragged = useRef<string | null>(null);
    const [deleted, setDeleted] = useState<{ id: string; path: string } | null>(null);  // the last thing deleted, while it can still be put back from here
    const [error, setError] = useState('');
    const [saving, setSaving] = useState(false);
    const [place, setPlace] = useState<Place | null>(null);
    const [marks, setMarks] = useState<FileMarks | null>(null);  // the lines of the file being shown that an agent changed
    const [go, setGo] = useState<{ path: string; line: number; turn: number } | null>(null);  // a line to go to once its file is shown
    const [viewing, setViewing] = useState<string | null>(null);  // the view on top of the files, when one is
    const state = useRef({ files, active, expanded });
    const typed = useRef<Record<string, string>>({});  // what is in the editor for each file, the instant it is typed. A save straight after a keystroke must not miss it
    const busy = useRef(false);  // a save is on its way, so a second press of Ctrl+S does not send the same file twice

    state.current = { files, active, expanded };

    const shown = files.find(file => file.path === active) ?? null;
    const view = views.find(found => found.id === viewing) ?? null;
    const unsaved = files.some(file => file.current !== file.saved);

    // Reads one folder of the tree. One that has gone is dropped from the tree
    function load(path: string) {
        return getProjectFiles(project.id, path)
            .then(found => setFolders(prev => ({ ...prev, [path]: found })))
            .catch(() => setFolders(prev => Object.fromEntries(Object.entries(prev).filter(([other]) => other !== path || path === ''))));
    }

    useEffect(() => {
        getProjectFiles(project.id, '')
            .then(found => setFolders({ '': found }))
            .catch(problem => setError(reason(problem, 'Could not open the project')));
    }, [project.id]);

    // The folders that are showing are read again every few seconds, while the window is being looked at
    useEffect(() => {
        const timer = setInterval(() => { if (!document.hidden) ['', ...state.current.expanded].forEach(load); }, LOOK_MS);

        return () => clearInterval(timer);
    }, [project.id]);

    useEffect(() => {
        getCodeSettings().then(setSettings).catch(() => {});  // the defaults do until they can be read
    }, []);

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

    // Ctrl+S saves, Ctrl+P finds a file and Ctrl+Shift+P lists everything that can be done, wherever the cursor is
    useEffect(() => {
        function handleKey(e: KeyboardEvent) {
            if (e.defaultPrevented || !(e.ctrlKey || e.metaKey) || e.altKey) return;  // the editor has its own, and has dealt with it

            const key = e.key.toLowerCase();

            if (key === 's' && !e.shiftKey) {
                e.preventDefault();
                save();
            } else if (key === 'p') {
                e.preventDefault();
                if (e.shiftKey) setCommanding(true);
                else setFinding(true);
            }
        }

        window.addEventListener('keydown', handleKey);
        return () => window.removeEventListener('keydown', handleKey);
    }, [project.id]);

    // A menu opened on a row closes at the next click anywhere, or at Escape
    useEffect(() => {
        if (!menu) return;

        const close = () => setMenu(null);
        const key = (e: KeyboardEvent) => { if (e.key === 'Escape') setMenu(null); };

        window.addEventListener('click', close);
        window.addEventListener('keydown', key);
        return () => {
            window.removeEventListener('click', close);
            window.removeEventListener('keydown', key);
        };
    }, [menu]);

    // With autosave on, a file is saved a moment after typing in it stops. Never one a save was just refused for
    useEffect(() => {
        if (!settings.autosave || !shown || shown.changed || shown.current === shown.saved) return;

        const timer = setTimeout(() => save(), AUTOSAVE_MS);
        return () => clearTimeout(timer);
    }, [settings.autosave, shown?.path, shown?.current, shown?.saved, shown?.changed]);

    function change(next: CodeSettings) {
        setSettings(next);
        saveCodeSettings(next).catch(problem => setError(reason(problem, 'Could not save the editor settings')));
    }

    // A file being shown that has nothing typed into it follows the disk: when an agent or a command changes it, the new
    // text shows by itself. One with something typed is left alone, and says so when it is saved
    useEffect(() => {
        const timer = setInterval(() => {
            const file = state.current.files.find(found => found.path === state.current.active);

            if (document.hidden || !file || file.current !== file.saved || busy.current) return;

            getProjectFile(project.id, file.path)
                .then(found => {
                    const still = state.current.files.find(other => other.path === found.path);

                    if (still && still.current === still.saved && found.version !== still.version) {
                        delete typed.current[found.path];
                        update(found.path, { ...found, saved: found.content, current: found.content, revision: still.revision + 1, changed: false });
                    }
                })
                .catch(() => {});  // gone or unreadable for a moment: the next look tries again
        }, LOOK_MS);

        return () => clearInterval(timer);
    }, [project.id]);

    // The lines an agent changed in the file being shown, read again whenever the file or the agents' work moves
    useEffect(() => {
        let wanted = true;

        if (!shown || !(shown.path in agents.touched)) {
            setMarks(null);
            return;
        }

        getFileMarks(project.id, shown.path).then(found => { if (wanted) setMarks(found); }).catch(() => { if (wanted) setMarks(null); });

        return () => { wanted = false; };
    }, [project.id, shown?.path, shown?.version, agents.tick]);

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
        return Promise.all(['', ...state.current.expanded].map(load));
    }

    async function open(path: string) {
        setError('');
        setFinding(false);

        setViewing(null);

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
            setSavedTimes(times => times + 1);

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

        drop([path]);
    }

    function closeAll() {
        const lost = files.filter(file => file.current !== file.saved);

        if (lost.length > 0 && !window.confirm(`Close every file without saving? What you changed in ${lost.map(file => file.name).join(', ')} will be lost.`)) return;

        drop(files.map(file => file.path));
    }

    // Takes tabs away, and shows the one that was beside the one being shown if that went too
    function drop(paths: string[]) {
        const left = files.filter(found => !paths.includes(found.path));
        const at = files.findIndex(found => found.path === active);

        paths.forEach(path => { delete typed.current[path]; });
        setFiles(left);
        if (active !== null && paths.includes(active)) setActive(left[Math.min(at, left.length - 1)]?.path ?? null);
    }

    // The folder something new goes in by default: the one that was clicked on, or the one the open file is in
    function beside(entry?: ProjectEntry) {
        const folder = entry ? (entry.kind === 'folder' ? entry.path : parentOf(entry.path)) : active ? parentOf(active) : '';

        return folder ? `${folder}/` : '';
    }

    function showFoldersAbove(path: string) {
        const above: string[] = [];

        for (let folder = parentOf(path); folder; folder = parentOf(folder)) above.push(folder);

        setExpanded(prev => [...new Set([...prev, ...above])]);

        return Promise.all(['', ...above].map(load));
    }

    // Renames or moves a file or folder. Everything that was known by the old path is then known by the new one: tabs, what
    // was typed and not saved, and which folders are open
    async function moveTo(source: string, target: string) {
        const done = await moveInProject(project.id, source, target);
        const after = (path: string) => moved(path, done.from, done.to);

        typed.current = Object.fromEntries(Object.entries(typed.current).map(([path, text]) => [after(path), text]));
        state.current.expanded = state.current.expanded.map(after);
        setFiles(prev => prev.map(file => (under(file.path, done.from) ? { ...file, path: after(file.path), name: nameOf(after(file.path)) } : file)));
        setActive(prev => (prev === null ? null : after(prev)));
        setExpanded(prev => prev.map(after));
        setFolders(prev => Object.fromEntries(Object.entries(prev).filter(([path]) => !under(path, done.from))));
        onProject?.(done.project);
        await showFoldersAbove(done.to);
        await refresh();

        return done;
    }

    // The name typed over a row. A name with a slash in it is refused here: moving is done by dragging or with Move to
    async function finishRenaming() {
        if (!renaming) return;

        const name = renaming.value.trim();
        const folder = parentOf(renaming.path);

        setRenaming(null);

        if (!name || name === nameOf(renaming.path)) return;

        setError('');

        if (/[\\/]/.test(name)) {
            setError('A name cannot have a slash in it. To move it, drag it or use Move to.');
            return;
        }

        try {
            await moveTo(renaming.path, folder ? `${folder}/${name}` : name);
        } catch (problem) {
            setError(reason(problem, 'Could not rename that'));
        }
    }

    // Whether what is being dragged may land in this folder: not where it already is, and not a folder inside itself
    function lands(folder: string) {
        const source = dragged.current;

        return source !== null && parentOf(source) !== folder && !under(folder, source);
    }

    function dragOver(e: React.DragEvent, folder: string) {
        if (!lands(folder)) return;

        e.preventDefault();
        e.stopPropagation();
        e.dataTransfer.dropEffect = 'move';
        if (dropOn !== folder) setDropOn(folder);
    }

    async function dropInto(e: React.DragEvent, folder: string) {
        const source = dragged.current;

        e.preventDefault();
        e.stopPropagation();
        dragged.current = null;
        setDropOn(null);

        if (source === null || parentOf(source) === folder || under(folder, source)) return;

        setError('');

        try {
            await moveTo(source, folder ? `${folder}/${nameOf(source)}` : nameOf(source));
            if (folder) setExpanded(prev => [...new Set([...prev, folder])]);
        } catch (problem) {
            setError(reason(problem, 'Could not move that'));
        }
    }

    async function copyPath(path: string, whole: boolean) {
        const separator = project.path.includes('\\') ? '\\' : '/';
        const text = whole ? `${project.path.replace(/[\\/]+$/, '')}${separator}${path.split('/').join(separator)}` : path;

        try {
            await navigator.clipboard.writeText(text);
        } catch {
            setError('The path could not be copied: the browser did not allow it.');
        }
    }

    async function finishNaming(asked: Naming) {
        const wanted = asked.value.trim().replace(/\\/g, '/').replace(/^\/+|\/+$/g, '');

        if (!wanted) return;

        setError('');

        try {
            if (asked.what === 'file') {
                const made = await saveProjectFile(project.id, { path: wanted, content: '', version: null, create: true });

                setNaming(null);
                await showFoldersAbove(made.path);
                await open(made.path);
            } else if (asked.what === 'folder') {
                const made = await makeProjectFolder(project.id, wanted);

                setNaming(null);
                setExpanded(prev => [...new Set([...prev, made.path])]);
                await showFoldersAbove(made.path);
                await load(made.path);
            } else if (asked.source && wanted !== asked.source) {
                await moveTo(asked.source, wanted);
                setNaming(null);
            } else {
                setNaming(null);
            }
        } catch (problem) {
            setError(reason(problem, 'That did not work'));
        }
    }

    async function remove(entry: { path: string; name: string }) {
        const lost = files.filter(file => under(file.path, entry.path) && file.current !== file.saved);

        if (lost.length > 0 && !window.confirm(`Delete ${entry.name}? What you changed in ${lost.map(file => file.name).join(', ')} and have not saved will be lost.`)) return;

        setError('');

        try {
            const gone = await deleteFromProject(project.id, entry.path);

            drop(files.filter(file => under(file.path, entry.path)).map(file => file.path));
            setExpanded(prev => prev.filter(path => !under(path, entry.path)));
            state.current.expanded = state.current.expanded.filter(path => !under(path, entry.path));
            setDeleted(gone);
            await refresh();
        } catch (problem) {
            setError(reason(problem, 'Could not delete that'));
        }
    }

    async function putBack() {
        if (!deleted) return;

        setError('');

        try {
            const back = await restoreToProject(project.id, deleted.id);

            setDeleted(null);
            await showFoldersAbove(back.path);
        } catch (problem) {
            setError(reason(problem, 'Could not put that back'));
        }
    }

    function rename(entry: { path: string }) {
        setRenaming({ path: entry.path, value: nameOf(entry.path) });
    }

    function moveElsewhere(entry: { path: string }) {
        setNaming({ what: 'move', value: entry.path, source: entry.path });
    }

    function rowKey(e: React.KeyboardEvent, entry: ProjectEntry) {
        if (e.key === 'F2') {
            e.preventDefault();
            rename(entry);
        } else if (e.key === 'Delete') {
            e.preventDefault();
            remove(entry);
        }
    }

    // Everything that can be done here, by name. Built from what is on the page now, so nothing in it is ever stale
    function commands(): Command[] {
        const file = shown;
        const list: Command[] = [
            { name: 'Open a file by name', keys: 'Ctrl+P', run: () => setFinding(true) },
            { name: 'New file', run: () => setNaming({ what: 'file', value: beside() }) },
            { name: 'New folder', run: () => setNaming({ what: 'folder', value: beside() }) },
            { name: 'Read the files again', run: () => { refresh(); } },
            { name: 'Editor settings', run: () => setSetting(true) },
            ...Object.keys(THEME_NAMES).filter(theme => theme !== settings.theme).map(theme => ({ name: `Theme: ${THEME_NAMES[theme]}`, run: () => change({ ...settings, theme }) })),
            { name: 'Bigger text', run: () => change({ ...settings, font_size: Math.min(settings.font_size + 1, 40) }) },
            { name: 'Smaller text', run: () => change({ ...settings, font_size: Math.max(settings.font_size - 1, 8) }) },
            { name: settings.word_wrap ? 'Stop wrapping long lines' : 'Wrap long lines', run: () => change({ ...settings, word_wrap: !settings.word_wrap }) },
            { name: settings.minimap ? 'Hide the overview down the side' : 'Show the overview down the side', run: () => change({ ...settings, minimap: !settings.minimap }) },
            { name: settings.autosave ? 'Stop saving by itself' : 'Save a moment after typing stops', run: () => change({ ...settings, autosave: !settings.autosave }) },
        ];

        if (file) {
            list.unshift(
                { name: `Save ${file.name}`, keys: 'Ctrl+S', run: () => { save(); } },
                { name: `Close ${file.name}`, run: () => close(file.path) },
                { name: 'Close every file', run: closeAll },
                { name: `Rename ${file.name}`, keys: 'F2', run: () => rename(file) },
                { name: `Move ${file.name} to another folder`, run: () => moveElsewhere(file) },
                { name: `Delete ${file.name}`, run: () => { remove(file); } },
                { name: 'Find in this file', keys: 'Ctrl+F', run: () => askEditor('actions.find') },
                { name: 'Find and replace in this file', keys: 'Ctrl+H', run: () => askEditor('editor.action.startFindReplaceAction') },
                { name: 'Go to a line', keys: 'Ctrl+G', run: () => askEditor('editor.action.gotoLine') },
                { name: 'Tidy the layout of this file', run: () => askEditor('editor.action.formatDocument') },
                { name: 'Every editor command', keys: 'F1', run: () => askEditor('editor.action.quickCommand') },
            );
        }

        if (deleted) list.unshift({ name: `Put back ${deleted.path}`, run: () => { putBack(); } });

        return [...list, ...more];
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
                            <div
                                className={`treeRow ${entry.path === active ? 'active' : ''} ${entry.kind === 'folder' && dropOn === entry.path ? 'dropInto' : ''}`}
                                draggable={renaming?.path !== entry.path}
                                onDragStart={e => { dragged.current = entry.path; e.dataTransfer.effectAllowed = 'move'; e.dataTransfer.setData('text/plain', entry.path); }}
                                onDragEnd={() => { dragged.current = null; setDropOn(null); }}
                                onDragOver={e => dragOver(e, entry.kind === 'folder' ? entry.path : parentOf(entry.path))}
                                onDrop={e => dropInto(e, entry.kind === 'folder' ? entry.path : parentOf(entry.path))}
                                onContextMenu={e => { e.preventDefault(); e.stopPropagation(); setMenu({ entry, x: e.clientX, y: e.clientY }); }}
                            >
                                {renaming?.path === entry.path ? (
                                    <form className="treeOpen treeRename" style={{ paddingLeft: `${0.5 + depth * 0.875}rem` }} onSubmit={e => { e.preventDefault(); finishRenaming(); }}>
                                        <span className="treeTwist" />
                                        {entry.kind === 'folder' ? <Folder size={15} /> : <File size={15} />}
                                        <input
                                            autoFocus aria-label={`New name for ${entry.name}`} value={renaming.value} spellCheck={false}
                                            onFocus={e => { const dot = entry.kind === 'file' ? e.target.value.lastIndexOf('.') : -1; e.target.setSelectionRange(0, dot > 0 ? dot : e.target.value.length); }}
                                            onChange={e => setRenaming({ path: entry.path, value: e.target.value })} onBlur={() => setRenaming(null)}
                                            onKeyDown={e => { if (e.key === 'Escape') { e.preventDefault(); setRenaming(null); } }}
                                        />
                                    </form>
                                ) : (
                                <button
                                    type="button" role="treeitem" aria-expanded={entry.kind === 'folder' ? isOpen : undefined} aria-selected={entry.path === active}
                                    className="treeOpen" style={{ paddingLeft: `${0.5 + depth * 0.875}rem` }} title={entry.path}
                                    onClick={() => (entry.kind === 'folder' ? toggle(entry.path) : open(entry.path))} onKeyDown={e => rowKey(e, entry)}
                                >
                                    <span className="treeTwist">{entry.kind === 'folder' && (isOpen ? <ChevronDown size={14} /> : <ChevronRight size={14} />)}</span>
                                    {entry.kind === 'folder' ? (isOpen ? <FolderOpen size={15} /> : <Folder size={15} />) : <File size={15} />}
                                    <span className="treeName">{entry.name}</span>
                                    {entry.locked_by && <span className="treeLock" title={note} aria-label={note}><Lock size={12} /></span>}
                                    {entry.kind === 'file' && TOUCH[agents.touched[entry.path]] && <span className={`treeTouch ${agents.touched[entry.path]}`} title="Changed by an agent, waiting for your review" aria-label="Changed by an agent">{TOUCH[agents.touched[entry.path]]}</span>}
                                    {entry.kind === 'folder' && Object.keys(agents.touched).some(path => path.startsWith(`${entry.path}/`)) && <span className="treeTouch inside" title="An agent changed something in here" aria-label="An agent changed something in here">•</span>}
                                </button>
                                )}
                                <button
                                    type="button" className="treeMore" aria-label={`More for ${entry.name}`} title="Rename, delete and more"
                                    onClick={e => { e.stopPropagation(); const at = e.currentTarget.getBoundingClientRect(); setMenu({ entry, x: at.left, y: at.bottom }); }}
                                >
                                    <Ellipsis size={14} />
                                </button>
                            </div>
                            {isOpen && <div role="group">{rows(entry.path, depth + 1)}</div>}
                        </div>
                    );
                })}
                {folder.entries.length === 0 && depth > 0 && <div className="treeEmpty" style={{ paddingLeft: `${1.875 + depth * 0.875}rem` }}>Empty</div>}
                {folder.more && <div className="treeEmpty" style={{ paddingLeft: `${1.875 + depth * 0.875}rem` }}>More files than can be shown here</div>}
            </>
        );
    }

    const asking = naming && { file: 'Path of the new file', folder: 'Path of the new folder', move: `New path for ${naming.source}` }[naming.what];

    const tree = (
        <aside className="codeTree" aria-label="Files">
            <div className="treeHead">
                <h1 title={project.path}>{project.name}</h1>
                <button type="button" className="treeButton" aria-label="New file" title="New file" onClick={() => setNaming({ what: 'file', value: beside() })}><FilePlus size={15} /></button>
                <button type="button" className="treeButton" aria-label="New folder" title="New folder" onClick={() => setNaming({ what: 'folder', value: beside() })}><FolderPlus size={15} /></button>
                <button type="button" className="treeButton" aria-label="Read the files again" title="Read the files again" onClick={refresh}><RefreshCw size={14} /></button>
            </div>
            {naming && (
                <form className="treeNew" onSubmit={e => { e.preventDefault(); finishNaming(naming); }}>
                    <label htmlFor="treeNaming">{asking}</label>
                    <input
                        id="treeNaming" autoFocus value={naming.value} placeholder="folder/name" spellCheck={false}
                        onChange={e => setNaming({ ...naming, value: e.target.value })} onKeyDown={e => e.key === 'Escape' && setNaming(null)}
                    />
                </form>
            )}
            <div
                className={`treeList ${dropOn === '' ? 'dropInto' : ''}`} role="tree" aria-label={`Files in ${project.name}`}
                onDragOver={e => dragOver(e, '')} onDrop={e => dropInto(e, '')} onDragLeave={e => { if (e.currentTarget === e.target) setDropOn(null); }}
            >
                {rows('', 0)}
                {folders['']?.entries.length === 0 && <div className="treeEmpty">This folder is empty.</div>}
            </div>
        </aside>
    );

    const editor = (
        <section className="codeEdit" aria-label="Editor">
            {files.length + views.length > 0 && (
                <div className="editTabs" role="tablist" aria-label="Open files">
                    {files.map(file => (
                        <div key={file.path} className={`editTab ${file.path === active && !view ? 'active' : ''}`}>
                            <button type="button" role="tab" aria-selected={file.path === active && !view} className="editTabName" title={file.path} onClick={() => { setViewing(null); setActive(file.path); }}>
                                {file.name}{file.current !== file.saved && <span className="editDot" aria-label="Not saved" title="Not saved" />}
                            </button>
                            <button type="button" className="editTabClose" aria-label={`Close ${file.name}`} onClick={() => close(file.path)}><X size={13} /></button>
                        </div>
                    ))}
                    {views.map(found => (
                        <div key={found.id} className={`editTab ${found === view ? 'active' : ''}`}>
                            <button type="button" role="tab" aria-selected={found === view} className="editTabName" onClick={() => setViewing(found.id)}>{found.name}</button>
                            <button type="button" className="editTabClose" aria-label={`Close ${found.name}`} onClick={found.close}><X size={13} /></button>
                        </div>
                    ))}
                </div>
            )}

            {error && <div className="agentError editNote" role="alert">{error}</div>}

            {deleted && (
                <div className="editBar" role="status">
                    <span>Deleted {deleted.path}. It can be put back for a week.</span>
                    <button type="button" className="secondaryButton" onClick={putBack}>Put it back</button>
                    <button type="button" className="editTabClose" aria-label="Dismiss" onClick={() => setDeleted(null)}><X size={13} /></button>
                </div>
            )}

            {shown?.changed && (
                <div className="editBar warn" role="alert">
                    <span>{shown.name} was changed on disk after you opened it, so it was not saved.</span>
                    <button type="button" className="secondaryButton" onClick={() => reload(shown.path)}>Load the one on disk</button>
                    <button type="button" className="secondaryButton" onClick={() => save(true)}>Save mine over it</button>
                </div>
            )}

            {view && <div className="editView">{view.body}</div>}

            {/* The file stays where it is under a view, so what was typed and its undo history are there when it is gone back to */}
            <div className="editFile" hidden={Boolean(view)}>
            {shown ? (
                <LoadGuard message="The editor could not be loaded. Its package may not be installed yet: run start.bat restart, then open this page again.">
                    <Suspense fallback={<div className="editEmpty">Loading the editor…</div>}>
                        <CodeEditor
                            projectId={project.id} file={{ path: shown.path, content: shown.current, revision: shown.revision }} open={files.map(file => file.path)} settings={settings} marks={marks}
                            breaks={agents.breaks ? { lines: (agents.breaks.points[shown.path] ?? []).map(point => point.line), stopped: agents.breaks.stopped?.path === shown.path ? agents.breaks.stopped.line : null, onToggle: line => agents.breaks!.onToggle(shown.path, line) } : undefined}
                            notes={(agents.notes ?? []).filter(note => note.path === shown.path)} go={go && go.path === shown.path ? go : null} onSelection={agents.onSelection} onResolveNote={agents.onResolveNote} problems={(agents.problems ?? []).filter(problem => problem.path === shown.path)} onText={agents.onText} onUses={agents.onUses} onGo={place => { open(place.path).then(() => setGo({ path: place.path, line: place.line, turn: Date.now() })); }}
                            onChange={(path, content) => { typed.current[path] = content; update(path, { current: content }); }}
                            onSave={() => save()} onQuickOpen={() => setFinding(true)} onCommands={() => setCommanding(true)} onPlace={setPlace}
                        />
                    </Suspense>
                </LoadGuard>
            ) : (
                <div className="editEmpty">Open a file from the left, or press Ctrl+P to find one by name.</div>
            )}
            </div>
        </section>
    );

    const status = shown && !view && (
        <>
            <span className="editPath" title={shown.path}>{shown.path}</span>
            {shown.locked_by && <span className="statusItem"><Lock size={11} />Locked for agents</span>}
            <span className="editState">{shown.current === shown.saved ? 'Saved' : 'Not saved'}</span>
            <button type="button" className="statusButton" title="Save (Ctrl+S)" disabled={saving || shown.current === shown.saved} onClick={() => save()}>Save</button>
            <span className="statusSpace" />
            {place && <span className="statusItem">Ln {place.line}, Col {place.column}</span>}
            {place && <span className="statusItem">{place.language}</span>}
        </>
    );

    const extras = (
        <>
            {menu && (
                <div className="menuPopup treeMenu" role="menu" aria-label={`Actions for ${menu.entry.name}`} style={{ left: menu.x, top: menu.y }}>
                    <button type="button" role="menuitem" onClick={() => setNaming({ what: 'file', value: beside(menu.entry) })}>New file here</button>
                    <button type="button" role="menuitem" onClick={() => setNaming({ what: 'folder', value: beside(menu.entry) })}>New folder here</button>
                    <button type="button" role="menuitem" onClick={() => rename(menu.entry)}><span>Rename</span><kbd aria-hidden="true">F2</kbd></button>
                    <button type="button" role="menuitem" onClick={() => moveElsewhere(menu.entry)}>Move to…</button>
                    <button type="button" role="menuitem" onClick={() => copyPath(menu.entry.path, true)}>Copy path</button>
                    <button type="button" role="menuitem" onClick={() => copyPath(menu.entry.path, false)}>Copy path in project</button>
                    <button type="button" role="menuitem" className="danger" onClick={() => remove(menu.entry)}><span>Delete</span><kbd aria-hidden="true">Del</kbd></button>
                </div>
            )}

            {finding && <QuickOpen projectId={project.id} onOpen={open} onClose={() => setFinding(false)} onCommands={() => { setFinding(false); setCommanding(true); }} />}
            {commanding && <CommandPalette commands={commands()} onClose={() => setCommanding(false)} />}
            {setting && <CodeSettingsModal settings={settings} onChange={change} onClose={() => setSetting(false)} />}
        </>
    );

    return {
        tree, editor, status, extras,
        unsaved: files.filter(file => file.current !== file.saved).map(file => file.name),  // what would be lost by leaving now
        saved: savedTimes,
        fontSize: settings.font_size,
        theme: settings.theme,
        dark: DARK.has(settings.theme),  // the editor's theme is a dark one, so what frames it goes dark with it
        // The file in front of the owner and where they are in it, for an agent to be told
        looking: shown && !view ? { path: shown.path, line: place?.line ?? 1, selected: place?.selected ?? null, unsaved: shown.current !== shown.saved } : null,
        view: setViewing,  // puts a view on top, by its id
        // Opens a file, at a line when one is given
        open: (path: string, line?: number) => open(path).then(() => { if (line) setGo({ path, line, turn: Date.now() }); }),
        viewing: view?.id ?? null,  // the view that is on top of the files, when one is
        find: () => setFinding(true),
        command: () => setCommanding(true),
        set: () => setSetting(true),
    };
}
