import * as monaco from 'monaco-editor';
import { applyIntel, askIntel } from './api';
import { fixesOf, hoverText, offeredOf, outlineOf, placesOf, split, toAt, toEditorSpan, toSpan, type FileEdits, type Outlined, type Place, type ServerEdit } from './intelShapes';

// Joins the editor to the language servers: hover, go to definition, completion, what a function takes, the outline,
// rename, format and quick fixes. It is done once, for every file of every project the editor shows, whatever its
// language: a language with no server simply gets no answers.

const FILES = { scheme: 'project' };
let joined = false;
let opener: (place: Place) => void = () => {};

const pathOf = (model: monaco.editor.ITextModel) => decodeURIComponent(model.uri.path.slice(1));
const projectOf = (model: monaco.editor.ITextModel) => model.uri.authority;
const edit = (item: ServerEdit) => ({ range: toEditorSpan(item.range), text: item.newText });

function cancelled(token: monaco.CancellationToken) {
    const stop = new AbortController();

    token.onCancellationRequested(() => stop.abort());

    return stop.signal;
}

// Changes to other files are made on disk, and an open file follows the disk. Changes to the file in the editor are
// made by the editor, so Ctrl+Z takes them back
async function make(model: monaco.editor.ITextModel, files: FileEdits[] | undefined): Promise<monaco.languages.WorkspaceEdit> {
    const { here, others } = split(files, pathOf(model));

    if (others.length) await applyIntel(projectOf(model), others);

    return { edits: here.map(item => ({ resource: model.uri, versionId: undefined, textEdit: edit(item) })) };
}

function outlined(items: Outlined[]): monaco.languages.DocumentSymbol[] {
    return items.map(item => ({
        name: item.name, detail: item.detail, kind: monaco.languages.SymbolKind[item.kind as keyof typeof monaco.languages.SymbolKind] ?? monaco.languages.SymbolKind.Variable,
        tags: [], range: toEditorSpan(item.span), selectionRange: toEditorSpan(item.span), children: outlined(item.children),
    }));
}

// Every use of the name at the cursor, across the project
export async function usesAt(model: monaco.editor.ITextModel, position: monaco.Position): Promise<Place[]> {
    return placesOf(await askIntel(projectOf(model), pathOf(model), 'textDocument/references', { position: toAt(position), context: { includeDeclaration: true } }));
}

export function joinLanguageServers(open: (place: Place) => void) {
    opener = open;  // the newest window's way of opening a file is the one used

    if (joined) return;

    joined = true;

    monaco.languages.registerHoverProvider(FILES, {
        async provideHover(model, position, token) {
            const said = await askIntel<{ contents?: unknown; range?: ServerEdit['range'] }>(projectOf(model), pathOf(model), 'textDocument/hover', { position: toAt(position) }, cancelled(token));
            const text = hoverText(said?.contents);

            return text.length ? { contents: text.map(value => ({ value })), range: said?.range ? toEditorSpan(said.range) : undefined } : null;
        },
    });

    // Going to where a name is defined. In the same file the editor goes there itself. In another file of the project
    // the window opens that file at the line
    monaco.languages.registerDefinitionProvider(FILES, {
        async provideDefinition(model, position, token) {
            const here = pathOf(model);
            const places = placesOf(await askIntel(projectOf(model), here, 'textDocument/definition', { position: toAt(position) }, cancelled(token)));
            const elsewhere = places.find(place => place.path !== here);

            if (elsewhere && !places.some(place => place.path === here)) {
                opener(elsewhere);

                return null;
            }

            return places.filter(place => place.path === here).map(place => ({ uri: model.uri, range: new monaco.Range(place.line, place.column, place.line, place.column) }));
        },
    });

    monaco.languages.registerCompletionItemProvider(FILES, {
        triggerCharacters: ['.', '"', "'", '/', '@', '<'],
        async provideCompletionItems(model, position, context, token) {
            const said = await askIntel(projectOf(model), pathOf(model), 'textDocument/completion', {
                position: toAt(position), context: { triggerKind: context.triggerCharacter ? 2 : 1, triggerCharacter: context.triggerCharacter },
            }, cancelled(token));
            const word = model.getWordUntilPosition(position);
            const range = new monaco.Range(position.lineNumber, word.startColumn, position.lineNumber, word.endColumn);

            return {
                suggestions: offeredOf(said).map(item => ({
                    label: item.label, kind: monaco.languages.CompletionItemKind[item.kind as keyof typeof monaco.languages.CompletionItemKind] ?? monaco.languages.CompletionItemKind.Text,
                    insertText: item.insert, detail: item.detail, documentation: item.about ? { value: item.about } : undefined, sortText: item.sort, filterText: item.filter, range,
                })),
            };
        },
    });

    monaco.languages.registerSignatureHelpProvider(FILES, {
        signatureHelpTriggerCharacters: ['(', ','],
        async provideSignatureHelp(model, position, token) {
            type Told = { signatures?: { label: string; documentation?: string | { value: string }; parameters?: { label: string | [number, number]; documentation?: string | { value: string } }[] }[]; activeSignature?: number; activeParameter?: number };
            const said = await askIntel<Told>(projectOf(model), pathOf(model), 'textDocument/signatureHelp', { position: toAt(position) }, cancelled(token));
            const words = (about: string | { value: string } | undefined) => (typeof about === 'string' ? about : about ? { value: about.value } : undefined);

            if (!said?.signatures?.length) return null;

            return {
                value: {
                    signatures: said.signatures.map(item => ({ label: item.label, documentation: words(item.documentation), parameters: (item.parameters ?? []).map(parameter => ({ label: parameter.label, documentation: words(parameter.documentation) })) })),
                    activeSignature: said.activeSignature ?? 0, activeParameter: said.activeParameter ?? 0,
                },
                dispose() {},
            };
        },
    });

    monaco.languages.registerDocumentSymbolProvider(FILES, {
        async provideDocumentSymbols(model, token) {
            return outlined(outlineOf(await askIntel(projectOf(model), pathOf(model), 'textDocument/documentSymbol', {}, cancelled(token))));
        },
    });

    monaco.languages.registerRenameProvider(FILES, {
        async provideRenameEdits(model, position, newName) {
            const said = await askIntel<{ files?: FileEdits[] }>(projectOf(model), pathOf(model), 'textDocument/rename', { position: toAt(position), newName });

            if (!said?.files?.length) return { edits: [], rejectReason: 'This cannot be renamed here.' };

            try {
                return await make(model, said.files);
            } catch (problem) {
                return { edits: [], rejectReason: problem instanceof Error ? problem.message : 'Could not rename that' };
            }
        },
    });

    monaco.languages.registerDocumentFormattingEditProvider(FILES, {
        async provideDocumentFormattingEdits(model, options, token) {
            const said = await askIntel<ServerEdit[]>(projectOf(model), pathOf(model), 'textDocument/formatting', { options: { tabSize: options.tabSize, insertSpaces: options.insertSpaces } }, cancelled(token));

            return (said ?? []).map(edit);
        },
    });

    // Quick fixes, from the lightbulb or Ctrl+. on an underlined problem
    monaco.languages.registerCodeActionProvider(FILES, {
        async provideCodeActions(model, range, context, token) {
            const problems = context.markers.map(marker => ({
                range: toSpan(marker), message: marker.message, source: marker.source, code: typeof marker.code === 'string' ? marker.code : marker.code?.value,
                severity: marker.severity === monaco.MarkerSeverity.Error ? 1 : marker.severity === monaco.MarkerSeverity.Warning ? 2 : 3,
            }));
            const said = await askIntel(projectOf(model), pathOf(model), 'textDocument/codeAction', { range: toSpan(range), context: { diagnostics: problems } }, cancelled(token));
            const here = pathOf(model);

            return {
                actions: fixesOf(said).filter(fix => fix.files.every(file => file.path === here)).map(fix => ({
                    title: fix.title, kind: 'quickfix', isPreferred: fix.preferred, diagnostics: context.markers,
                    edit: { edits: split(fix.files, here).here.map(item => ({ resource: model.uri, versionId: undefined, textEdit: edit(item) })) },
                })),
                dispose() {},
            };
        },
    });
}
