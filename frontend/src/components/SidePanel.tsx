import { useState } from 'react';
import { ArrowLeft, Globe, ListChecks, FileText, Trash2, X, Pencil } from 'lucide-react';
import { mediaUrl } from '../api';
import type { DocDraft, Panel, PanelDoc } from '../api';
import Markdown from './Markdown';

export type PanelTab = 'browser' | 'docs';

type Props = {
    open: boolean;
    agentName: string;
    panel: Panel | null;
    tab: PanelTab;
    onTab: (tab: PanelTab) => void;
    onClose: () => void;
    onTick: (doc: PanelDoc, index: number, done: boolean) => void;
    onDelete: (doc: PanelDoc) => void;
    onShare?: (doc: PanelDoc, shared: boolean) => void;  // opens a document to all of the user's agents, or closes it again
    onSave?: (doc: PanelDoc | null, draft: DocDraft) => Promise<PanelDoc>;  // the user's own typing. Without it documents can only be read
};

function clock(at: number) {
    return new Date(at * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
}

function progress(doc: PanelDoc) {
    return `${doc.items.filter(item => item.done).length} of ${doc.items.length} done`;
}

// The panel that slides in from the right of the chat. It shows what the agent's browser saw and what the agent wrote for
// the user. Each kind of thing is a tab, so more can be added beside these, such as pages from a connected notes app
export default function SidePanel({ open, agentName, panel, tab, onTab, onClose, onTick, onDelete, onSave, onShare }: Props) {
    const [viewing, setViewing] = useState(-1);  // which look is shown, counted from the newest. -1 is the newest
    const [reading, setReading] = useState<string | null>(null);  // the document that is open
    const views = panel?.views ?? [];
    const docs = panel?.docs ?? [];
    const view = views.length ? views[viewing < 0 || viewing >= views.length ? views.length - 1 : viewing] : null;
    const doc = docs.find(item => item.id === reading) ?? null;
    const [draft, setDraft] = useState<DocDraft | null>(null);  // what the user is typing. Kept here, so the panel refreshing does not wipe it
    const [starting, setStarting] = useState(false);  // the draft is a new document, not a change to the open one
    const [saving, setSaving] = useState(false);
    const [problem, setProblem] = useState('');

    function begin(from: PanelDoc | null) {
        setDraft(from ? { title: from.title, content: from.content, items: from.items.map(item => ({ ...item })) } : { title: '', content: '', items: [] });
        setStarting(!from);
        setProblem('');
    }

    function line(index: number, change: Partial<{ text: string; done: boolean }> | null) {
        setDraft(now => now && { ...now, items: change ? now.items.map((item, at) => (at === index ? { ...item, ...change } : item)) : now.items.filter((_, at) => at !== index) });
    }

    async function save() {
        if (!draft || !onSave) return;

        setSaving(true);
        setProblem('');

        try {
            const saved = await onSave(starting ? null : doc, { ...draft, items: draft.items.filter(item => item.text.trim()) });
            setReading(saved.id);
            setDraft(null);
        } catch (error) {
            setProblem(error instanceof Error ? error.message : 'Could not save the document');
        } finally {
            setSaving(false);
        }
    }

    const editor = draft && (
        <div className="sidePanelBody">
            <div className="docBar">
                <input className="docTitleInput" aria-label="Title" placeholder="Title" value={draft.title} onChange={e => setDraft({ ...draft, title: e.target.value })} />
            </div>
            <ul className="checkLines editing" aria-label="Checklist lines">
                {draft.items.map((item, index) => (
                    <li key={index}>
                        <input type="checkbox" aria-label={`Done: ${item.text || `line ${index + 1}`}`} checked={item.done} onChange={e => line(index, { done: e.target.checked })} />
                        <input type="text" aria-label={`Line ${index + 1}`} value={item.text} onChange={e => line(index, { text: e.target.value })} />
                        <button type="button" className="iconButton" aria-label={`Remove line ${index + 1}`} onClick={() => line(index, null)}><X size={14} /></button>
                    </li>
                ))}
            </ul>
            <button type="button" className="docAddLine" onClick={() => setDraft({ ...draft, items: [...draft.items, { text: '', done: false }] })}>Add a checklist line</button>
            <textarea className="docText" aria-label="Text" placeholder="Write here. Markdown works: # for a heading, - for a bullet." value={draft.content} onChange={e => setDraft({ ...draft, content: e.target.value })} />
            {problem && <p className="docProblem" role="alert">{problem}</p>}
            <div className="docActions">
                <button type="button" className="docCancel" disabled={saving} onClick={() => setDraft(null)}>Cancel</button>
                <button type="button" className="docSave" disabled={saving || !draft.title.trim()} onClick={save}>{saving ? 'Saving…' : 'Save'}</button>
            </div>
            <p className="docHeld">{agentName} is told you changed it and reads it before answering or changing it.</p>
        </div>
    );

    return (
        <aside className={`sidePanel ${open ? 'open' : ''}`} aria-label="Panel" aria-hidden={!open} data-testid="side-panel">
            <div className="sidePanelHeader">
                <div className="sidePanelTabs" role="tablist">
                    <button type="button" role="tab" aria-selected={tab === 'browser'} className={tab === 'browser' ? 'active' : ''} onClick={() => onTab('browser')}>
                        <Globe size={14} /> Browser
                    </button>
                    <button type="button" role="tab" aria-selected={tab === 'docs'} className={tab === 'docs' ? 'active' : ''} onClick={() => onTab('docs')}>
                        <FileText size={14} /> Docs{docs.length > 0 ? ` (${docs.length})` : ''}
                    </button>
                </div>
                <button type="button" className="iconButton" aria-label="Close panel" onClick={onClose}><X size={16} /></button>
            </div>

            {tab === 'browser' && (
                <div className="sidePanelBody">
                    {!view && <p className="sidePanelEmpty">Nothing yet. When {agentName} opens a page in the browser, what it saw shows here.</p>}
                    {view && (
                        <>
                            <div className="browserBar"><span className="browserDot" />{view.path || view.tool}<span className="browserTime">{clock(view.at)}</span></div>
                            <a href={mediaUrl(view.image)} target="_blank" rel="noreferrer" title="Open the picture at full size">
                                <img className="browserShot" src={mediaUrl(view.image)} alt={`What ${agentName}'s browser showed`} />
                            </a>
                            <pre className="browserReport">{view.text}</pre>
                            {views.length > 1 && (
                                <div className="browserStrip" aria-label="Earlier looks">
                                    {views.map((item, index) => (
                                        <button key={item.image} type="button" className={item === view ? 'active' : ''} title={`${item.path || item.tool}, ${clock(item.at)}`} onClick={() => setViewing(index === views.length - 1 ? -1 : index)}>
                                            <img src={mediaUrl(item.image)} alt="" />
                                        </button>
                                    ))}
                                </div>
                            )}
                        </>
                    )}
                </div>
            )}

            {tab === 'docs' && editor}

            {tab === 'docs' && !draft && !doc && (
                <div className="sidePanelBody">
                    {onSave && <button type="button" className="docNew" onClick={() => begin(null)}>New document</button>}
                    {docs.length === 0 && <p className="sidePanelEmpty">Nothing yet. Ask {agentName} to write a plan, notes or a checklist, and it is kept here.</p>}
                    <ul className="docList">
                        {docs.map(item => (
                            <li key={item.id}>
                                <button type="button" onClick={() => setReading(item.id)}>
                                    {item.kind === 'checklist' ? <ListChecks size={16} /> : <FileText size={16} />}
                                    <span className="docTitle">{item.title}{item.from && <em className="docFrom"> · from {item.from}</em>}</span>
                                    <span className="docMeta">{item.kind === 'checklist' ? progress(item) : new Date(item.updated_at).toLocaleDateString()}</span>
                                </button>
                            </li>
                        ))}
                    </ul>
                </div>
            )}

            {tab === 'docs' && !draft && doc && (
                <div className="sidePanelBody">
                    <div className="docBar">
                        <button type="button" className="iconButton" aria-label="Back to all documents" onClick={() => setReading(null)}><ArrowLeft size={16} /></button>
                        <h2>{doc.title}</h2>
                        {onSave && !doc.held && <button type="button" className="iconButton" aria-label={`Edit ${doc.title}`} onClick={() => begin(doc)}><Pencil size={14} /></button>}
                        <button type="button" className="iconButton" aria-label={`Delete ${doc.title}`} onClick={() => { setReading(null); onDelete(doc); }}><Trash2 size={14} /></button>
                    </div>
                    {onShare && !doc.held && (
                        <label className="docShare">
                            <input type="checkbox" checked={!!doc.shared} onChange={e => onShare(doc, e.target.checked)} />
                            Share with all my agents
                            {doc.from && <em className="docFrom"> · started by {doc.from}</em>}
                        </label>
                    )}
                    {doc.held && <p className="docHeld">The job's plan, kept by the tool. A line is ticked when that phase's checks pass.</p>}
                    {doc.kind === 'checklist' && (
                        <ul className="checkLines">
                            {doc.items.map((item, index) => (
                                <li key={index} className={item.done ? 'done' : ''}>
                                    <label>
                                        <input type="checkbox" checked={item.done} disabled={doc.held} onChange={e => onTick(doc, index, e.target.checked)} />
                                        <span>{item.text}</span>
                                    </label>
                                </li>
                            ))}
                        </ul>
                    )}
                    {doc.content && <Markdown text={doc.content} />}
                </div>
            )}
        </aside>
    );
}
