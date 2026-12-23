import { useEffect, useRef } from 'react';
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

export type EditorFile = { path: string; content: string; revision: number };  // revision goes up when content was read from disk again

type CodeEditorProps = {
    projectId: string;
    file: EditorFile;  // the one being shown
    open: string[];  // every file that has a tab. What was typed in a file is kept for as long as it has one
    onChange: (path: string, content: string) => void;
    onSave: () => void;
    onQuickOpen: () => void;
};

function address(projectId: string, path: string) {
    return monaco.Uri.from({ scheme: 'project', authority: projectId, path: `/${path}` });
}

export default function CodeEditor({ projectId, file, open, onChange, onSave, onQuickOpen }: CodeEditorProps) {
    const host = useRef<HTMLDivElement>(null);
    const editor = useRef<monaco.editor.IStandaloneCodeEditor | null>(null);
    const revisions = useRef(new Map<string, number>());
    const calls = useRef({ onChange, onSave, onQuickOpen });

    calls.current = { onChange, onSave, onQuickOpen };

    useEffect(() => {
        const made = monaco.editor.create(host.current!, {
            model: null, theme: 'vs', automaticLayout: true, fontSize: 13, scrollBeyondLastLine: false,
            fontFamily: 'ui-monospace, SFMono-Regular, Menlo, Consolas, monospace', renderWhitespace: 'selection', tabSize: 4,
        });

        made.addCommand(monaco.KeyMod.CtrlCmd | monaco.KeyCode.KeyS, () => calls.current.onSave());
        made.addCommand(monaco.KeyMod.CtrlCmd | monaco.KeyCode.KeyP, () => calls.current.onQuickOpen());
        editor.current = made;

        return () => {
            made.dispose();
            monaco.editor.getModels().filter(model => model.uri.scheme === 'project').forEach(model => model.dispose());
        };
    }, []);

    // Show the file. Its text, its undo history and where the cursor was are all kept while its tab is open
    useEffect(() => {
        const uri = address(projectId, file.path);
        let model = monaco.editor.getModel(uri);

        if (model === null) {
            model = monaco.editor.createModel(file.content, undefined, uri);
            model.onDidChangeContent(() => calls.current.onChange(file.path, model!.getValue()));
        } else if (revisions.current.get(file.path) !== file.revision) {
            model.setValue(file.content);  // read from disk again, so what is on disk replaces what was typed
        }

        revisions.current.set(file.path, file.revision);
        editor.current?.setModel(model);
        editor.current?.focus();
    }, [projectId, file.path, file.revision]);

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
