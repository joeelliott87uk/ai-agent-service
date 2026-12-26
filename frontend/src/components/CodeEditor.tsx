import { useEffect, useRef, useState } from 'react';
import { rewriteCode, suggestCode, type CodeNote, type FileMarks, type CodeSettings, type Problem } from '../api';
import { suggester } from '../assist';
import RewriteBar from './RewriteBar';
import { joinLanguageServers, usesAt } from '../intelProviders';
import { APPLY_CODE, editorIsOpen } from '../applyCode';
import type { Place } from '../intelShapes';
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
    notes?: CodeNote[];  // comments agents left on lines of this file, shown under those lines
    go?: { line: number; turn: number } | null;  // a line to bring into view and put the cursor on. A new turn goes there again
    onSelection?: (chosen: { path: string; first: number; last: number; text: string }) => void;  // the selected lines, to point an agent at
    onResolveNote?: (id: string) => void;
    problems?: Problem[];  // what the language servers say is wrong in this file, underlined where it is
    onText?: (path: string, text: string) => void;
    onGo?: (place: Place) => void;  // opens another file of the project at a line, for going to where a name is defined
    onUses?: (places: Place[]) => void;  // shown every use of the name at the cursor  // told what the file holds each time it is shown or changed, for the language servers
    breaks?: { lines: number[]; stopped: number | null; onToggle: (line: number) => void };  // this file's breakpoints, the line the debugger is stopped on, and what a click beside a line's number does
    marks?: FileMarks | null;  // the lines an agent changed that still wait to be reviewed, marked down the side
    onPlace?: (place: { line: number; column: number; language: string; selected: [number, number] | null } | null) => void;  // told where the cursor is, what is selected, and what kind of file this is
};

function look(settings: CodeSettings): monaco.editor.IEditorOptions {
    return { fontSize: settings.font_size, wordWrap: settings.word_wrap ? 'on' : 'off', minimap: { enabled: settings.minimap } };
}

function address(projectId: string, path: string) {
    return monaco.Uri.from({ scheme: 'project', authority: projectId, path: `/${path}` });
}

export default function CodeEditor({ projectId, file, open, settings, marks, breaks, notes, go, problems, onText, onGo, onUses, onChange, onSave, onQuickOpen, onCommands, onPlace, onSelection, onResolveNote }: CodeEditorProps) {
    const host = useRef<HTMLDivElement>(null);
    const editor = useRef<monaco.editor.IStandaloneCodeEditor | null>(null);
    const revisions = useRef(new Map<string, number>());
    const marked = useRef<monaco.editor.IEditorDecorationsCollection | null>(null);
    const broken = useRef<monaco.editor.IEditorDecorationsCollection | null>(null);
    const toggle = useRef(breaks?.onToggle);

    toggle.current = breaks?.onToggle;
    const texts = useRef(onText);
    const tidy = useRef(settings.format_on_save);

    tidy.current = settings.format_on_save;
    const going = useRef({ onGo, onUses });

    texts.current = onText;
    going.current = { onGo, onUses };
    const [rewriting, setRewriting] = useState<{ range: monaco.Range; lines: [number, number] } | null>(null);  // the selection a model is being asked to rewrite
    const calls = useRef({ onChange, onSave, onQuickOpen, onCommands, onPlace, onSelection, onResolveNote, notes, path: file.path });

    calls.current = { onChange, onSave, onQuickOpen, onCommands, onPlace, onSelection, onResolveNote, notes, path: file.path };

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
            model: null, theme: settings.theme, automaticLayout: true, scrollBeyondLastLine: false, glyphMargin: true,
            fontFamily: 'ui-monospace, SFMono-Regular, Menlo, Consolas, monospace', renderWhitespace: 'selection', ...look(settings),
        });

        // A click in the margin left of a line's number sets a breakpoint there, or takes it away
        made.onMouseDown(e => {
            if (e.target.type === monaco.editor.MouseTargetType.GUTTER_GLYPH_MARGIN && e.target.position) toggle.current?.(e.target.position.lineNumber);
        });

        // Saving. With the setting on, the file is formatted first by its language's formatter, when it has one
        made.addCommand(monaco.KeyMod.CtrlCmd | monaco.KeyCode.KeyS, async () => {
            if (tidy.current) await made.getAction('editor.action.formatDocument')?.run().catch(() => {});

            calls.current.onSave();
        });
        made.addCommand(monaco.KeyMod.CtrlCmd | monaco.KeyCode.KeyP, () => calls.current.onQuickOpen());
        made.addCommand(monaco.KeyMod.CtrlCmd | monaco.KeyMod.Shift | monaco.KeyCode.KeyP, () => calls.current.onCommands());
        // Two things to do from the keyboard or the menu on a right click: point an agent at what is selected, and
        // resolve the comment an agent left on the line the cursor is on
        made.addAction({
            id: 'point-at-selection', label: 'Send to chat', contextMenuGroupId: 'navigation', contextMenuOrder: 0,
            keybindings: [monaco.KeyMod.CtrlCmd | monaco.KeyMod.Shift | monaco.KeyCode.KeyL],
            run: shown => {
                const chosen = shown.getSelection();
                const model = shown.getModel();

                if (!chosen || !model) return;

                const whole = chosen.isEmpty() ? new monaco.Range(chosen.startLineNumber, 1, chosen.startLineNumber, model.getLineMaxColumn(chosen.startLineNumber)) : chosen;
                const last = whole.endColumn === 1 && whole.endLineNumber > whole.startLineNumber ? whole.endLineNumber - 1 : whole.endLineNumber;

                calls.current.onSelection?.({ path: calls.current.path, first: whole.startLineNumber, last, text: model.getValueInRange(whole) });
            },
        });
        joinLanguageServers(place => going.current.onGo?.(place));
        made.addAction({
            id: 'find-every-use', label: 'Find every use', keybindings: [monaco.KeyMod.Shift | monaco.KeyCode.F12], contextMenuGroupId: 'navigation', contextMenuOrder: 1.6,
            run: async shown => {
                const model = shown.getModel();
                const position = shown.getPosition();

                if (model && position) going.current.onUses?.(await usesAt(model, position));
            },
        });

        // Code an agent wrote in the chat is put in at the cursor, in place of whatever is selected, as one step
        const put = (event: Event) => {
            const text = (event as CustomEvent<string>).detail;
            const chosen = made.getSelection();

            if (!chosen || !made.getModel()) return;

            made.pushUndoStop();
            made.executeEdits('apply-code', [{ range: chosen, text, forceMoveMarkers: true }]);
            made.pushUndoStop();
            made.focus();
        };

        window.addEventListener(APPLY_CODE, put);
        editorIsOpen(true);

        // A model rewrites what is selected, where it stands. With nothing selected it is the line the cursor is on
        made.addAction({
            id: 'rewrite-selection', label: 'Rewrite the selection with a model', keybindings: [monaco.KeyMod.CtrlCmd | monaco.KeyCode.KeyK], contextMenuGroupId: 'navigation', contextMenuOrder: 0.5,
            run: shown => {
                const chosen = shown.getSelection();
                const model = shown.getModel();

                if (!chosen || !model) return;

                const last = chosen.endColumn === 1 && chosen.endLineNumber > chosen.startLineNumber ? chosen.endLineNumber - 1 : chosen.endLineNumber;
                const range = chosen.isEmpty() ? new monaco.Range(chosen.startLineNumber, 1, chosen.startLineNumber, model.getLineMaxColumn(chosen.startLineNumber)) : monaco.Range.lift(chosen);

                setRewriting({ range, lines: [range.startLineNumber, last] });
            },
        });
        made.addAction({
            id: 'resolve-comment', label: 'Resolve the comment on this line', contextMenuGroupId: 'navigation', contextMenuOrder: 1,
            run: shown => {
                const line = shown.getPosition()?.lineNumber ?? 0;
                const found = (calls.current.notes ?? []).find(note => note.line <= line && line <= note.end_line);

                if (found) calls.current.onResolveNote?.(found.id);
            },
        });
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
            window.removeEventListener(APPLY_CODE, put);
            editorIsOpen(false);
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
            model.onDidChangeContent(() => { calls.current.onChange(file.path, model!.getValue()); texts.current?.(file.path, model!.getValue()); });
        } else if (revisions.current.get(file.path) !== file.revision) {
            model.setValue(file.content);  // read from disk again, so what is on disk replaces what was typed
        }

        revisions.current.set(file.path, file.revision);
        editor.current?.setModel(model);
        editor.current?.focus();
        tell();
        texts.current?.(file.path, model.getValue());
    }, [projectId, file.path, file.revision]);

    // What is wrong in this file, underlined in the colour of how bad it is, with the reason on hover
    useEffect(() => {
        const model = monaco.editor.getModel(address(projectId, file.path));

        if (!model) return;

        const lines = model.getLineCount();
        const level = { error: monaco.MarkerSeverity.Error, warning: monaco.MarkerSeverity.Warning, info: monaco.MarkerSeverity.Info, hint: monaco.MarkerSeverity.Hint };

        monaco.editor.setModelMarkers(model, 'intel', (problems ?? []).filter(problem => problem.line <= lines).map(problem => ({
            severity: level[problem.kind], message: problem.message, source: problem.source, code: problem.code || undefined,
            startLineNumber: problem.line, startColumn: problem.column, endLineNumber: Math.min(problem.end_line, lines), endColumn: problem.end_column,
        })));
    }, [projectId, file.path, file.revision, JSON.stringify(problems ?? [])]);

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

    // The breakpoints of this file as red dots in the margin, and the line the debugger is stopped on
    useEffect(() => {
        const last = editor.current?.getModel()?.getLineCount() ?? 0;
        const dots = (breaks?.lines ?? []).filter(line => line <= last && line !== breaks?.stopped).map(line => ({
            range: new monaco.Range(line, 1, line, 1), options: { glyphMarginClassName: 'breakDot', glyphMarginHoverMessage: { value: 'Breakpoint. Click to remove it' } },
        }));
        const here = breaks?.stopped && breaks.stopped <= last ? [{ range: new monaco.Range(breaks.stopped, 1, breaks.stopped, 1), options: { isWholeLine: true, className: 'stoppedLine', glyphMarginClassName: 'stoppedArrow' } }] : [];

        broken.current?.clear();
        broken.current = editor.current?.createDecorationsCollection([...dots, ...here]) ?? null;
    }, [JSON.stringify(breaks?.lines ?? []), breaks?.stopped, file.path, file.revision]);

    // What agents said about lines of this file, each under the lines it is about, with those lines tinted. A comment is
    // text beside the code and never part of it
    useEffect(() => {
        const shown = editor.current;
        const last = shown?.getModel()?.getLineCount() ?? 0;
        const mine = (notes ?? []).filter(note => note.line <= last);

        if (!shown || mine.length === 0) return;

        const zones: string[] = [];
        const tinted = shown.createDecorationsCollection(mine.map(note => ({
            range: new monaco.Range(note.line, 1, Math.min(note.end_line, last), 1), options: { isWholeLine: true, className: 'codeNoteLines' },
        })));

        shown.changeViewZones(places => {
            for (const note of mine) {
                const box = document.createElement('div');
                const who = document.createElement('strong');
                const said = document.createElement('span');

                box.className = 'codeNote';
                who.textContent = `${note.author}: `;
                said.textContent = note.text;
                box.append(who, said);
                zones.push(places.addZone({ afterLineNumber: Math.min(note.end_line, last), heightInLines: Math.ceil(note.text.length / 80) + 1, domNode: box }));
            }
        });

        return () => {
            tinted.clear();
            shown.changeViewZones(places => zones.forEach(zone => places.removeZone(zone)));
        };
    }, [notes, file.path, file.revision]);

    // Go to a line when asked to, such as the line a comment is on
    useEffect(() => {
        if (!go || !editor.current) return;

        editor.current.revealLineInCenter(go.line);
        editor.current.setPosition({ lineNumber: go.line, column: 1 });
        editor.current.focus();
    }, [go?.turn, file.path]);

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

    // Suggestions while typing, when the owner has turned them on and chosen a model. They show greyed out at the
    // cursor: Tab takes one, and typing on ignores it
    useEffect(() => {
        if (!settings.suggest || !settings.assist_model) return;

        const next = suggester((before, after, signal) => suggestCode(projectId, calls.current.path, before, after, signal));
        const provider = monaco.languages.registerInlineCompletionsProvider('*', {
            provideInlineCompletions: async (model, position, _context, token) => {
                if (model !== editor.current?.getModel()) return { items: [] };

                const text = model.getValue();
                const at = model.getOffsetAt(position);
                const found = await next(text.slice(0, at), text.slice(at), token);

                return { items: found ? [{ insertText: found, range: new monaco.Range(position.lineNumber, position.column, position.lineNumber, position.column) }] : [] };
            },
            disposeInlineCompletions() {},
            freeInlineCompletions() {},
        } as monaco.languages.InlineCompletionsProvider);

        editor.current?.updateOptions({ inlineSuggest: { enabled: true } });

        return () => provider.dispose();
    }, [settings.suggest, settings.assist_model, projectId]);

    async function rewrite(instruction: string) {
        const shown = editor.current;
        const model = shown?.getModel();

        if (!shown || !model || !rewriting) return;

        const text = model.getValue();
        const [from, to] = [model.getOffsetAt(rewriting.range.getStartPosition()), model.getOffsetAt(rewriting.range.getEndPosition())];
        const made = await rewriteCode(projectId, calls.current.path, text.slice(0, from), text.slice(from, to), text.slice(to), instruction);

        if (model.isDisposed() || model.getValue() !== text) throw new Error('The file changed while the model was writing, so nothing was replaced. Ask again.');

        shown.pushUndoStop();
        shown.executeEdits('rewrite', [{ range: rewriting.range, text: made }]);  // one step, so Ctrl+Z takes it back
        shown.pushUndoStop();
        shown.focus();
    }

    return (
        <>
            {rewriting && <RewriteBar lines={rewriting.lines} onAsk={rewrite} onClose={() => { setRewriting(null); editor.current?.focus(); }} />}
            <div ref={host} className="codeEditorHost" data-testid="codeEditor" />
        </>
    );
}
