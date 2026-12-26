import { useEffect, useRef } from 'react';
import * as monaco from 'monaco-editor';
import './CodeEditor';  // for the editor's workers, which it sets up once for the whole page

export type SqlBoxProps = {
    value: string;  // what it starts with, and what the stand-in for it in tests shows
    put: { text: string; turn: number } | null;  // a query put in from outside: a saved one, or one from the history
    onChange: (text: string) => void;
    onRun: () => void;  // Ctrl+Enter
    names: { tables: string[]; columns: string[] };  // offered as you type, with SQL's own words
    theme: string;
    fontSize: number;
};

const WORDS = ['SELECT', 'FROM', 'WHERE', 'GROUP BY', 'ORDER BY', 'HAVING', 'LIMIT', 'OFFSET', 'JOIN', 'LEFT JOIN', 'INNER JOIN', 'ON', 'AS', 'AND', 'OR', 'NOT', 'IN', 'LIKE', 'IS NULL', 'IS NOT NULL', 'DISTINCT', 'COUNT', 'SUM', 'AVG', 'MIN', 'MAX', 'INSERT INTO', 'VALUES', 'UPDATE', 'SET', 'DELETE FROM', 'DESC', 'ASC'];

// Where a query is typed: the editor, small, with SQL coloured and the database's own tables and columns offered
export default function SqlBox({ value, put, onChange, onRun, names, theme, fontSize }: SqlBoxProps) {
    const host = useRef<HTMLDivElement>(null);
    const editor = useRef<monaco.editor.IStandaloneCodeEditor | null>(null);
    const latest = useRef({ onChange, onRun, names });

    latest.current = { onChange, onRun, names };

    useEffect(() => {
        if (!host.current) return;

        const made = monaco.editor.create(host.current, {
            value, language: 'sql', automaticLayout: true, minimap: { enabled: false }, lineNumbers: 'off', folding: false, scrollBeyondLastLine: false, wordWrap: 'on',
            renderLineHighlight: 'none', overviewRulerLanes: 0, glyphMargin: false, lineDecorationsWidth: 8, fontFamily: 'ui-monospace, SFMono-Regular, Menlo, Consolas, monospace', ariaLabel: 'Query',
        });

        made.onDidChangeModelContent(() => latest.current.onChange(made.getValue()));
        made.addCommand(monaco.KeyMod.CtrlCmd | monaco.KeyCode.Enter, () => latest.current.onRun());

        const offers = monaco.languages.registerCompletionItemProvider('sql', {
            provideCompletionItems(model, position) {
                if (model !== made.getModel()) return { suggestions: [] };

                const word = model.getWordUntilPosition(position);
                const range = { startLineNumber: position.lineNumber, endLineNumber: position.lineNumber, startColumn: word.startColumn, endColumn: word.endColumn };
                const one = (label: string, kind: monaco.languages.CompletionItemKind, detail: string) => ({ label, kind, detail, insertText: label, range });

                return { suggestions: [
                    ...latest.current.names.tables.map(name => one(name, monaco.languages.CompletionItemKind.Class, 'table')),
                    ...latest.current.names.columns.map(name => one(name, monaco.languages.CompletionItemKind.Field, 'column')),
                    ...WORDS.map(name => one(name, monaco.languages.CompletionItemKind.Keyword, '')),
                ] };
            },
        });

        editor.current = made;

        return () => {
            offers.dispose();
            made.getModel()?.dispose();
            made.dispose();
        };
    }, []);  // eslint-disable-line react-hooks/exhaustive-deps

    // Only what is put in from outside replaces the text. What was typed comes back round as value a moment late, and
    // putting that back would undo the letters typed since
    useEffect(() => {
        if (put && editor.current && editor.current.getValue() !== put.text) editor.current.setValue(put.text);
    }, [put?.turn]);  // eslint-disable-line react-hooks/exhaustive-deps

    useEffect(() => {
        monaco.editor.setTheme(theme);
        editor.current?.updateOptions({ fontSize });
    }, [theme, fontSize]);

    return <div ref={host} className="sqlBox" />;
}
