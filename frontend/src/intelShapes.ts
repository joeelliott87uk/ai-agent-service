// Turning what a language server says into what the editor shows, and back. The two count lines and columns
// differently and name the same things by different numbers. Nothing here touches the editor itself, so all of it can
// be tested without one.

export type At = { line: number; character: number };  // as a server counts: from 0
export type Span = { start: At; end: At };
export type EditorSpan = { startLineNumber: number; startColumn: number; endLineNumber: number; endColumn: number };  // as the editor counts: from 1
export type ServerEdit = { range: Span; newText: string };
export type FileEdits = { path: string; edits: ServerEdit[] };

export const toAt = (place: { lineNumber: number; column: number }): At => ({ line: place.lineNumber - 1, character: place.column - 1 });
export const toSpan = (span: EditorSpan): Span => ({ start: { line: span.startLineNumber - 1, character: span.startColumn - 1 }, end: { line: span.endLineNumber - 1, character: span.endColumn - 1 } });
export const toEditorSpan = (span: Span): EditorSpan => ({ startLineNumber: span.start.line + 1, startColumn: span.start.character + 1, endLineNumber: span.end.line + 1, endColumn: span.end.character + 1 });

// What a server says on hover, in any of the shapes it may come in, as pieces of text to show
export function hoverText(contents: unknown): string[] {
    const one = (piece: unknown): string => {
        if (typeof piece === 'string') return piece;
        if (!piece || typeof piece !== 'object') return '';

        const { language, value } = piece as { language?: string; value?: string };

        return language && value ? `\`\`\`${language}\n${value}\n\`\`\`` : value ?? '';
    };

    return (Array.isArray(contents) ? contents : [contents]).map(one).filter(text => text.trim());
}

// The kinds of thing a completion or a symbol can be, by name, in the order servers number them from 1. The editor
// numbers the same names differently, so each is looked up by its name
export const COMPLETION_KINDS = ['Text', 'Method', 'Function', 'Constructor', 'Field', 'Variable', 'Class', 'Interface', 'Module', 'Property', 'Unit', 'Value', 'Enum', 'Keyword', 'Snippet', 'Color', 'File', 'Reference', 'Folder', 'EnumMember', 'Constant', 'Struct', 'Event', 'Operator', 'TypeParameter'];
export const SYMBOL_KINDS = ['File', 'Module', 'Namespace', 'Package', 'Class', 'Method', 'Property', 'Field', 'Constructor', 'Enum', 'Interface', 'Function', 'Variable', 'Constant', 'String', 'Number', 'Boolean', 'Array', 'Object', 'Key', 'Null', 'EnumMember', 'Struct', 'Event', 'Operator', 'TypeParameter'];

export const completionKind = (number: unknown) => COMPLETION_KINDS[(typeof number === 'number' ? number : 1) - 1] ?? 'Text';
export const symbolKind = (number: unknown) => SYMBOL_KINDS[(typeof number === 'number' ? number : 13) - 1] ?? 'Variable';

export type Offered = { label: string; kind: string; insert: string; detail: string; about: string; sort: string; filter: string };

// What a server offers at the cursor, whichever of its two shapes the list came in
export function offeredOf(result: unknown): Offered[] {
    const items = Array.isArray(result) ? result : (result as { items?: unknown[] } | null)?.items ?? [];

    return (items as Record<string, unknown>[]).filter(item => item && typeof item.label === 'string').map(item => {
        const label = item.label as string;
        const about = item.documentation;
        const edit = item.textEdit as { newText?: string } | undefined;

        return {
            label, kind: completionKind(item.kind), insert: (typeof item.insertText === 'string' && item.insertText) || edit?.newText || label,
            detail: typeof item.detail === 'string' ? item.detail : '', about: typeof about === 'string' ? about : (about as { value?: string } | undefined)?.value ?? '',
            sort: typeof item.sortText === 'string' ? item.sortText : label, filter: typeof item.filterText === 'string' ? item.filterText : label,
        };
    });
}

export type Outlined = { name: string; detail: string; kind: string; span: Span; children: Outlined[] };

// A file's outline, whichever of the two shapes it came in: nested, or a flat list with each thing's place
export function outlineOf(result: unknown): Outlined[] {
    return ((Array.isArray(result) ? result : []) as Record<string, unknown>[]).filter(item => item && typeof item.name === 'string').map(item => ({
        name: item.name as string, detail: typeof item.detail === 'string' ? item.detail : '', kind: symbolKind(item.kind),
        span: (item.range ?? (item.location as { range?: Span } | undefined)?.range ?? { start: { line: 0, character: 0 }, end: { line: 0, character: 0 } }) as Span,
        children: outlineOf(item.children),
    }));
}

// A set of changes to files, split into the ones for the file in the editor, which the editor makes itself so they can
// be undone there, and the ones for other files, which are made on disk
export function split(files: FileEdits[] | undefined, here: string): { here: ServerEdit[]; others: FileEdits[] } {
    const all = files ?? [];

    return { here: all.filter(file => file.path === here).flatMap(file => file.edits), others: all.filter(file => file.path !== here && file.edits.length > 0) };
}

export type Place = { path: string; line: number; column: number };

// The places a server points at that are in the project, for going to a definition or listing every use
export function placesOf(result: unknown): Place[] {
    const items = (Array.isArray(result) ? result : result ? [result] : []) as Record<string, unknown>[];

    return items.filter(item => item && typeof item.path === 'string').map(item => {
        const span = (item.targetSelectionRange ?? item.range ?? item.targetRange) as Span | undefined;

        return { path: item.path as string, line: (span?.start.line ?? 0) + 1, column: (span?.start.character ?? 0) + 1 };
    });
}

// A quick fix a server offers, when it comes with the changes to make and not only the name of a command to run
export type Fix = { title: string; preferred: boolean; files: FileEdits[] };

export function fixesOf(result: unknown): Fix[] {
    return ((Array.isArray(result) ? result : []) as Record<string, unknown>[])
        .map(item => ({ title: String(item?.title ?? ''), preferred: Boolean(item?.isPreferred), files: ((item?.edit as { files?: FileEdits[] } | undefined)?.files ?? []) }))
        .filter(fix => fix.title && fix.files.length > 0);
}
