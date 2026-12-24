import { useEffect, useRef } from 'react';
import type { FileMarks, CodeSettings } from '../api';
import { EDITOR_ACTION } from './editorActions';
import * as monaco from 'monaco-editor';
import editorWorker from 'monaco-editor/editor/editor.worker?worker';
import cssWorker from 'monaco-editor/language/css/css.worker?worker';
import htmlWorker from 'monaco-editor/language/html/html.worker?worker';
import jsonWorker from 'monaco-editor/language/json/json.worker?worker';
import tsWorker from 'monaco-editor/language/typescript/ts.worker?worker';

// The editor is Monaco, the one inside VS Code. It is loaded from this app's own files, never from the internet, and
// only when a file is first opened, so the rest of the app does not carry its weight.

const WORKERS: Record<string, new () => Worker> = {
    json: jsonWorker,
    css: cssWorker, scss: cssWorker, less: cssWorker,
    html: htmlWorker, handlebars: htmlWorker, razor: htmlWorker,
    typescript: tsWorker, javascript: tsWorker,
};

self.MonacoEnvironment = {
    getWorker(_id: string, label: string) {
        return new (WORKERS[label] ?? editorWorker)();
    },
};

// A file is checked for mistakes in how it is written. What its names mean across the whole project is not checked
// yet: without the project's own packages that only fills a file with false alarms
type Checks = { setDiagnosticsOptions?: (options: { noSemanticValidation: boolean; noSyntaxValidation: boolean }) => void };
const scripts = (monaco as unknown as { typescript?: Record<string, Checks> }).typescript
    ?? (monaco.languages as unknown as { typescript?: Record<string, Checks> }).typescript;

for (const kind of ['typescriptDefaults', 'javascriptDefaults']) {
    scripts?.[kind]?.setDiagnosticsOptions?.({ noSemanticValidation: true, noSyntaxValidation: false });
}

// Kinds of file the editor has no colours of its own for, shown with the ones of the kind they are written most like
monaco.languages.register({ id: 'ini', extensions: ['.toml', '.cfg', '.conf', '.env', '.editorconfig'], filenames: ['.env', '.gitconfig', '.npmrc'], filenamePatterns: ['.env.*'] });
monaco.languages.register({ id: 'shell', filenames: ['.gitignore', '.dockerignore', '.gitattributes'] });

export type EditorFile = { path: string; content: string; revision: number };  // revision goes up when content was read from disk again

type CodeEditorProps = {
    projectId: string;
    file: EditorFile;  // the one being shown
    open: string[];  // every file that has a tab. What was typed in a file is kept for as long as it has one
    settings: CodeSettings;
    onChange: (path: string, content: string) => void;
    onSave: () => void;
    onQuickOpen: () => void;
    onCommands: () => void;
    marks?: FileMarks | null;  // the lines an agent changed that still wait to be reviewed, marked down the side
    onPlace?: (place: { line: number; column: number; language: string; selected: [number, number] | null } | null) => void;  // told where the cursor is, what is selected, and what kind of file this is
};

function look(settings: CodeSettings): monaco.editor.IEditorOptions {
    return { fontSize: settings.font_size, wordWrap: settings.word_wrap ? 'on' : 'off', minimap: { enabled: settings.minimap } };
}

function address(projectId: string, path: string) {
    return monaco.Uri.from({ scheme: 'project', authority: projectId, path: `/${path}` });
}

export default function CodeEditor({ projectId, file, open, settings, marks, onChange, onSave, onQuickOpen, onCommands, onPlace }: CodeEditorProps) {
    const host = useRef<HTMLDivElement>(null);
    const editor = useRef<monaco.editor.IStandaloneCodeEditor | null>(null);
    const revisions = useRef(new Map<string, number>());
    const marked = useRef<monaco.editor.IEditorDecorationsCollection | null>(null);
    const calls = useRef({ onChange, onSave, onQuickOpen, onCommands, onPlace });

    calls.current = { onChange, onSave, onQuickOpen, onCommands, onPlace };

    // Says where the cursor is, with the kind of file by the name people know it by
    function tell() {
        const at = editor.current?.getPosition();
        const id = editor.current?.getModel()?.getLanguageId();

        if (!at || !id) return;

        const known = monaco.languages.getLanguages().find(language => language.id === id);

        const chosen = editor.current?.getSelection();

        calls.current.onPlace?.({
            line: at.lineNumber, column: at.column, language: known?.aliases?.[0] ?? id,
            selected: chosen && !chosen.isEmpty() ? [chosen.startLineNumber, chosen.endColumn === 1 && chosen.endLineNumber > chosen.startLineNumber ? chosen.endLineNumber - 1 : chosen.endLineNumber] : null,
        });
    }

    useEffect(() => {
        const made = monaco.editor.create(host.current!, {
            model: null, theme: settings.theme, automaticLayout: true, scrollBeyondLastLine: false,
            fontFamily: 'ui-monospace, SFMono-Regular, Menlo, Consolas, monospace', renderWhitespace: 'selection', ...look(settings),
        });

        made.addCommand(monaco.KeyMod.CtrlCmd | monaco.KeyCode.KeyS, () => calls.current.onSave());
        made.addCommand(monaco.KeyMod.CtrlCmd | monaco.KeyCode.KeyP, () => calls.current.onQuickOpen());
        made.addCommand(monaco.KeyMod.CtrlCmd | monaco.KeyMod.Shift | monaco.KeyCode.KeyP, () => calls.current.onCommands());
        editor.current = made;
        made.onDidChangeCursorPosition(tell);
        made.onDidChangeCursorSelection(tell);

        const act = (event: Event) => {
            made.focus();
            made.trigger('page', (event as CustomEvent<string>).detail, null);
        };

        window.addEventListener(EDITOR_ACTION, act);

        return () => {
            window.removeEventListener(EDITOR_ACTION, act);
            calls.current.onPlace?.(null);
            made.dispose();
            monaco.editor.getModels().filter(model => model.uri.scheme === 'project').forEach(model => model.dispose());
        };
    }, []);

    // The owner's settings, as soon as they change
    useEffect(() => {
        monaco.editor.setTheme(settings.theme);
        editor.current?.updateOptions(look(settings));
        monaco.editor.getModels().filter(model => model.uri.scheme === 'project').forEach(model => model.updateOptions({ tabSize: settings.tab_size }));
    }, [settings.theme, settings.font_size, settings.tab_size, settings.word_wrap, settings.minimap]);

    // Show the file. Its text, its undo history and where the cursor was are all kept while its tab is open
    useEffect(() => {
        const uri = address(projectId, file.path);
        let model = monaco.editor.getModel(uri);

        if (model === null) {
            model = monaco.editor.createModel(file.content, undefined, uri);
            model.updateOptions({ tabSize: settings.tab_size });
            model.onDidChangeContent(() => calls.current.onChange(file.path, model!.getValue()));
        } else if (revisions.current.get(file.path) !== file.revision) {
            model.setValue(file.content);  // read from disk again, so what is on disk replaces what was typed
        }

        revisions.current.set(file.path, file.revision);
        editor.current?.setModel(model);
        editor.current?.focus();
        tell();
    }, [projectId, file.path, file.revision]);

    // Comes after the file is shown, so the lines it marks are there to be marked.
    // What an agent changed in this file and the owner has not settled yet, as a bar down the side of those lines: green
    // for lines it added or changed, and a red tick where it took lines out
    useEffect(() => {
        const said = marks ? `${marks.working ? 'Being changed' : 'Changed'} by ${marks.agent}, waiting for your review` : '';
        const last = editor.current?.getModel()?.getLineCount() ?? 0;
        const shown = (marks?.lines ?? []).filter(([first]) => first <= last).map(([first, end]) => ({
            range: new monaco.Range(first, 1, Math.min(end, last), 1),
            options: { isWholeLine: true, linesDecorationsClassName: `agentMark${marks?.working ? ' working' : ''}`, linesDecorationsTooltip: said, overviewRuler: { color: '#1a7f3780', position: monaco.editor.OverviewRulerLane.Left } },
        }));
        const gone = (marks?.removed_after ?? []).filter(line => line <= last).map(line => ({
            range: new monaco.Range(Math.max(line, 1), 1, Math.max(line, 1), 1),
            options: { linesDecorationsClassName: line < 1 ? 'agentGone above' : 'agentGone', linesDecorationsTooltip: `${marks?.agent} took lines out here` },
        }));

        marked.current?.clear();
        marked.current = editor.current?.createDecorationsCollection([...shown, ...gone]) ?? null;
    }, [marks, file.path, file.revision]);

    // A file whose tab was closed is let go of
    useEffect(() => {
        const kept = new Set(open.map(path => address(projectId, path).toString()));

        for (const model of monaco.editor.getModels()) {
            if (model.uri.scheme === 'project' && !kept.has(model.uri.toString())) {
                revisions.current.delete(model.uri.path.slice(1));
                model.dispose();
            }
        }
    }, [projectId, open.join('\n')]);

    return <div ref={host} className="codeEditorHost" data-testid="codeEditor" />;
}
