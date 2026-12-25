import { useEffect, useRef, useState } from 'react';
import * as monaco from 'monaco-editor';
import './CodeEditor';  // for the editor's workers, which it sets up once for the whole page
import { getGitDiff, type GitDiff as Diff } from '../api';

type GitDiffProps = { projectId: string; path: string; staged: boolean; theme: string; fontSize: number; tick: number };

// A changed file as git has it and as it is now, side by side. It only shows: staging and committing are done from the
// Git panel beside it
export default function GitDiff({ projectId, path, staged, theme, fontSize, tick }: GitDiffProps) {
    const host = useRef<HTMLDivElement>(null);
    const editor = useRef<monaco.editor.IStandaloneDiffEditor | null>(null);
    const [found, setFound] = useState<Diff | null>(null);

    useEffect(() => { getGitDiff(projectId, path, staged).then(setFound).catch(() => setFound({ path, cannot_show: 'This change could not be read.' })); }, [projectId, path, staged, tick]);

    useEffect(() => {
        if (!host.current) return;

        const made = monaco.editor.createDiffEditor(host.current, { readOnly: true, originalEditable: false, automaticLayout: true, renderSideBySide: true, useInlineViewWhenSpaceIsLimited: false, renderOverviewRuler: false, fontFamily: 'ui-monospace, SFMono-Regular, Menlo, Consolas, monospace', minimap: { enabled: false }, scrollBeyondLastLine: false });

        editor.current = made;

        return () => {
            const models = made.getModel();

            made.dispose();
            models?.original.dispose();
            models?.modified.dispose();
        };
    }, []);

    useEffect(() => {
        monaco.editor.setTheme(theme);
        editor.current?.updateOptions({ fontSize });
    }, [theme, fontSize]);

    useEffect(() => {
        if (!editor.current || !found || found.cannot_show) return;

        const old = editor.current.getModel();
        const name = path.toLowerCase();
        const language = monaco.languages.getLanguages().find(known => known.extensions?.some(ending => name.endsWith(ending)))?.id;

        editor.current.setModel({ original: monaco.editor.createModel(found.before ?? '', language), modified: monaco.editor.createModel(found.after ?? '', language) });
        old?.original.dispose();
        old?.modified.dispose();
    }, [found]);

    return (
        <div className="diffView">
            <div className="diffBar"><span className="editPath" title={path}>{path}</span><span className="diffNote">{staged ? 'Ready to commit' : 'Not in the commit yet'}</span></div>
            <div className="diffSides" aria-hidden="true">
                <span>{staged ? 'Last commit' : 'What git has'}</span>
                <span>{staged ? 'Ready to commit' : 'The file now'}</span>
            </div>
            {found?.cannot_show && <div className="editEmpty">{found.cannot_show}</div>}
            <div ref={host} className="codeEditorHost" data-testid="gitDiff" hidden={Boolean(found?.cannot_show)} />
        </div>
    );
}
