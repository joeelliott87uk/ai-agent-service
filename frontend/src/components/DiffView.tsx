import { useEffect, useRef, useState } from 'react';
import * as monaco from 'monaco-editor';
import './CodeEditor';  // for the editor's workers, which it sets up once for the whole page
import { ChevronDown, ChevronUp } from 'lucide-react';
import { getChangedFile, type Block, type ChangedFile, type JobFile } from '../api';

type DiffViewProps = {
    projectId: string;
    jobId: string;
    file: JobFile | null;  // how the file stands, from the list. null once the job no longer lists it
    path: string;
    theme: string;
    fontSize: number;
    moved: number;  // goes up when a file was accepted or put back, so this one is read again
    busy: boolean;
    left: number;  // how many files wait to be reviewed, this one included when it does
    onAccept: () => void;
    onReject: () => void;
    onSkip: (() => void) | null;  // on to the next one that waits, leaving this one undecided. null when no other waits
    onRejectBlock: (seen: string, block: Block) => void;  // puts one block back as it was and leaves the rest of the file
};

function keyOf(block: Block) {
    return `${block.was[0]}-${block.was[1]}`;  // by its lines before the job, which stay the same whatever is put back around it
}

const WHY = { 'too large': 'This file is too large to show side by side.', 'not text': 'This file is not text, so it cannot be shown side by side.' };

// One file an agent changed, as it was before the job on the left and as it is now on the right. Nothing is typed
// here: the file is accepted as it is or put back as it was, and edited in its own tab
export default function DiffView({ projectId, jobId, file, path, theme, fontSize, moved, busy, left, onAccept, onReject, onSkip, onRejectBlock }: DiffViewProps) {
    const host = useRef<HTMLDivElement>(null);
    const editor = useRef<monaco.editor.IStandaloneDiffEditor | null>(null);
    const [found, setFound] = useState<ChangedFile | null>(null);
    const [error, setError] = useState('');
    const [blocks, setBlocks] = useState<Block[]>([]);  // each place the file differs from before the job
    const [kept, setKept] = useState<string[]>([]);  // the blocks the owner has said to keep, while this file is being gone through
    const [at, setAt] = useState(0);

    useEffect(() => {
        let wanted = true;

        setError('');
        getChangedFile(projectId, jobId, path)
            .then(read => { if (wanted) setFound(read); })
            .catch(problem => { if (wanted) setError(problem instanceof Error ? problem.message : 'Could not show that change'); });

        return () => { wanted = false; };
    }, [projectId, jobId, path, moved, file?.state, file?.added, file?.removed]);

    useEffect(() => {
        if (!host.current) return;

        const made = monaco.editor.createDiffEditor(host.current, {
            readOnly: true, originalEditable: false, renderSideBySide: true, useInlineViewWhenSpaceIsLimited: false, automaticLayout: true, scrollBeyondLastLine: false, renderOverviewRuler: false,
            fontFamily: 'ui-monospace, SFMono-Regular, Menlo, Consolas, monospace', fontSize, minimap: { enabled: false },
        });

        editor.current = made;

        const told = made.onDidUpdateDiff(() => setBlocks((made.getLineChanges() ?? []).map(change => ({
            was: [change.originalStartLineNumber, change.originalEndLineNumber], now: [change.modifiedStartLineNumber, change.modifiedEndLineNumber],
        }))));

        return () => {
            told.dispose();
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
        const name = found.path.toLowerCase();
        const language = monaco.languages.getLanguages().find(known => known.extensions?.some(ending => name.endsWith(ending)))?.id;  // so it is coloured as the kind of file it is

        editor.current.setModel({
            original: monaco.editor.createModel(found.before ?? '', language),
            modified: monaco.editor.createModel(found.after ?? '', language),
        });
        old?.original.dispose();
        old?.modified.dispose();
    }, [found]);

    const settled = !file || file.state === 'put back';
    const open = blocks.filter(block => !kept.includes(keyOf(block)));  // the blocks not decided yet
    const block = open[Math.min(at, open.length - 1)] ?? null;
    const byBlock = !settled && !file?.accepted && !found?.cannot_show && blocks.length > 1;  // with one block the file's own buttons say it all

    // The block being decided is brought into view
    useEffect(() => {
        if (byBlock && block) editor.current?.getModifiedEditor().revealLineInCenter(Math.max(block.now[0], 1));
    }, [byBlock, block?.was[0], block?.now[0]]);

    // Keeping the last undecided block is accepting the file
    function keep() {
        if (!block) return;

        if (open.length === 1) onAccept();
        else setKept(now => [...now, keyOf(block)]);
    }

    function lines(found: Block) {
        const [first, last] = found.now[1] ? found.now : found.was;

        return `${found.now[1] ? '' : 'removed '}${first === last ? `line ${first}` : `lines ${first} to ${last}`}`;
    }

    return (
        <div className="diffView">
            <div className="diffBar">
                <span className="editPath" title={path}>{path}</span>
                {file?.changed_since && <span className="diffNote">Changed again since the job</span>}
                {file?.state === 'put back' && <span className="diffNote">Put back as it was</span>}
                <span className="statusSpace" />
                {left > 0 && <span className="diffNote">{left} to review</span>}
                {onSkip && <button type="button" className="secondaryButton" disabled={busy} title="Leave this one for later and show the next" onClick={onSkip}>Skip</button>}
                <button type="button" className="secondaryButton" disabled={busy || settled || Boolean(file?.locked_by)} title={file?.locked_by ? 'Locked, so it is never put back' : 'Put this file back as it was before the job'} onClick={onReject}>Put back</button>
                <button type="button" className="primaryButton" disabled={busy || settled || file?.accepted} onClick={onAccept}>{file?.accepted ? 'Accepted' : 'Accept'}</button>
            </div>
            {byBlock && block && (
                <div className="diffBlocks" role="group" aria-label="This file, block by block">
                    <span className="diffNote">Block {blocks.length - open.length + Math.min(at, open.length - 1) + 1} of {blocks.length}, {lines(block)}</span>
                    <button type="button" className="treeButton" aria-label="Previous block" title="Previous block" disabled={open.length < 2} onClick={() => setAt((Math.min(at, open.length - 1) + open.length - 1) % open.length)}><ChevronUp size={14} /></button>
                    <button type="button" className="treeButton" aria-label="Next block" title="Next block" disabled={open.length < 2} onClick={() => setAt((Math.min(at, open.length - 1) + 1) % open.length)}><ChevronDown size={14} /></button>
                    <span className="statusSpace" />
                    <button type="button" className="secondaryButton" disabled={busy || Boolean(file?.locked_by)} title="Put only this block back as it was before the job" onClick={() => found && onRejectBlock(found.seen, block)}>Put back block</button>
                    <button type="button" className="secondaryButton" disabled={busy} title="Keep this block and go to the next. Keeping the last one accepts the file" onClick={keep}>Keep block</button>
                </div>
            )}
            <div className="diffSides" aria-hidden="true">
                <span>{found?.before === null ? 'Before the job: not there' : 'Before the job'}</span>
                <span>{found?.after === null ? (found.before === null ? 'Now: not there' : 'Now: deleted') : 'Now'}</span>
            </div>
            {error && <div className="agentError editNote" role="alert">{error}</div>}
            {found?.cannot_show && <div className="editEmpty">{WHY[found.cannot_show]}</div>}
            <div ref={host} className="codeEditorHost" data-testid="diffEditor" hidden={Boolean(found?.cannot_show)} />
        </div>
    );
}
