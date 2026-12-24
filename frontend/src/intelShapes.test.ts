import { describe, expect, it } from 'vitest';
import { completionKind, fixesOf, hoverText, offeredOf, outlineOf, placesOf, split, symbolKind, toAt, toEditorSpan, toSpan } from './intelShapes';

const span = (line: number, from: number, to: number) => ({ start: { line, character: from }, end: { line, character: to } });

describe('what a language server says, as the editor shows it', () => {
  it('counts lines and columns each way', () => {
    expect(toAt({ lineNumber: 3, column: 5 })).toEqual({ line: 2, character: 4 });
    expect(toEditorSpan(span(2, 4, 9))).toEqual({ startLineNumber: 3, startColumn: 5, endLineNumber: 3, endColumn: 10 });
    expect(toSpan(toEditorSpan(span(2, 4, 9)))).toEqual(span(2, 4, 9));
  });

  it('reads hover text in every shape it comes in', () => {
    expect(hoverText({ kind: 'markdown', value: '**start**' })).toEqual(['**start**']);
    expect(hoverText(['plain', { language: 'python', value: 'def start()' }, ''])).toEqual(['plain', '```python\ndef start()\n```']);
    expect(hoverText(null)).toEqual([]);
  });

  it('names kinds by what they are, since the editor numbers them differently', () => {
    expect([completionKind(3), completionKind(14), completionKind(undefined), completionKind(99)]).toEqual(['Function', 'Keyword', 'Text', 'Text']);
    expect([symbolKind(5), symbolKind(12), symbolKind(13)]).toEqual(['Class', 'Function', 'Variable']);
  });

  it('reads what is offered at the cursor from a list or from a list inside an answer', () => {
    const items = [{ label: 'print', kind: 3, detail: 'builtins', documentation: { kind: 'markdown', value: 'Prints.' }, sortText: '09.print' }, { label: 'input', kind: 3, insertText: 'input()' }, { label: 'x', textEdit: { newText: 'x_long' } }, { nothing: true }];

    expect(offeredOf({ isIncomplete: false, items }).map(item => [item.label, item.kind, item.insert, item.sort])).toEqual([['print', 'Function', 'print', '09.print'], ['input', 'Function', 'input()', 'input'], ['x', 'Text', 'x_long', 'x']]);
    expect(offeredOf(items)[0].about).toBe('Prints.');
    expect(offeredOf(null)).toEqual([]);
  });

  it('reads an outline whether it is nested or flat', () => {
    const nested = [{ name: 'App', kind: 5, range: span(0, 0, 9), children: [{ name: 'run', kind: 6, range: span(1, 2, 8) }] }];
    const flat = [{ name: 'PORT', kind: 13, location: { uri: 'file:///x', range: span(0, 0, 4) } }];

    expect(outlineOf(nested)[0].children[0]).toMatchObject({ name: 'run', kind: 'Method' });
    expect(outlineOf(flat)[0]).toMatchObject({ name: 'PORT', kind: 'Variable', span: span(0, 0, 4) });
  });

  it('splits a change across files into the file being edited and the rest', () => {
    const files = [{ path: 'main.py', edits: [{ range: span(0, 0, 4), newText: 'X' }] }, { path: 'config.py', edits: [{ range: span(0, 0, 4), newText: 'X' }] }, { path: 'empty.py', edits: [] }];

    expect(split(files, 'main.py')).toEqual({ here: files[0].edits, others: [files[1]] });
    expect(split(undefined, 'main.py')).toEqual({ here: [], others: [] });
  });

  it('keeps only the places that are in the project', () => {
    const found = [{ uri: 'file:///proj/config.py', path: 'config.py', range: span(3, 4, 9) }, { uri: 'file:///usr/lib/os.py', path: null, range: span(0, 0, 1) }, { targetUri: 'x', path: 'a.ts', targetSelectionRange: span(1, 2, 3), targetRange: span(0, 0, 9) }];

    expect(placesOf(found)).toEqual([{ path: 'config.py', line: 4, column: 5 }, { path: 'a.ts', line: 2, column: 3 }]);
    expect(placesOf({ path: 'one.py', range: span(0, 0, 1) })).toEqual([{ path: 'one.py', line: 1, column: 1 }]);
  });

  it('keeps the quick fixes that come with their changes', () => {
    const actions = [{ title: 'Remove unused import', isPreferred: true, edit: { files: [{ path: 'a.py', edits: [{ range: span(0, 0, 10), newText: '' }] }] } }, { title: 'Run a command', command: { command: 'x' } }];

    expect(fixesOf(actions)).toEqual([{ title: 'Remove unused import', preferred: true, files: [{ path: 'a.py', edits: [{ range: span(0, 0, 10), newText: '' }] }] }]);
  });
});
