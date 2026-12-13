import { useEffect, useRef, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { ArrowUp, FileText, Folder, FolderPlus, GitBranch, ImagePlus, Paperclip, Plus, X } from 'lucide-react';
import AgentPicker from '../components/AgentPicker';
import ActivityLine, { WorkList, WorkSummary } from '../components/ActivityLine';
import ApprovalCard from '../components/ApprovalCard';
import Avatar from '../components/Avatar';
import ChatHistory from '../components/ChatHistory';
import EstimatePill from '../components/EstimatePill';
import ImageViewer from '../components/ImageViewer';
import MessageActions from '../components/MessageActions';
import Markdown from '../components/Markdown';
import ModelPicker from '../components/ModelPicker';
import PausedRunCard from '../components/PausedRunCard';
import PhaseTracker from '../components/PhaseTracker';
import RunsModal from '../components/RunsModal';
import SwarmSettingsModal from '../components/SwarmSettingsModal';
import FolderModal from '../components/FolderModal';
import TeamBoard from '../components/TeamBoard';
import WorkflowsModal from '../components/WorkflowsModal';
import ReasoningPicker from '../components/ReasoningPicker';
import {
    deleteConversation,
    decideApproval,
    getActivity,
    getAgents,
    getApprovals,
    getChat,
    getJob,
    getPausedRuns,
    getConversation,
    getConversations,
    getCurrency,
    getEstimate,
    getFolders,
    getModels,
    getPermissions,
    getSuggestion,
    getWorkflows,
    mediaUrl,
    setCurrency,
    discardRun,
    resumeChat,
    resumeRun,
    setAgentModel,
    setAgentReasoning,
    setMessageFeedback,
    stopRun,
    type Activity,
    type Agent,
    type Approval,
    type ChatSummary,
    type Estimate,
    type FolderList,
    type Model,
    type PausedRun,
    type TeamPart,
    type WorkLog,
    type Workflow,
    type WorkflowState,
} from '../api';
import { ACCEPTED, MAX_DOCUMENTS, MAX_IMAGES, fileProblem, readImage, withoutDocuments, type Attached } from '../images';

const APPROVAL_CHECK_MS = 800;
const JOB_WATCH_MS = 5000;
const LIMITS = [50, 200, 500, 2000];  // change limits offered for one job
const SWARM = '__swarm';  // the entry in the workflow menu that opens the limits on helpers and teams
const MANAGE = '__manage';  // the entry in the workflow menu that opens the editor

type ChatMessage = {
    role: 'user' | 'assistant';
    text: string;
    image?: string | null;
    images?: string[];
    files?: string[];  // names of documents attached to this message
    error?: boolean;
    log?: WorkLog | null;
    workflow?: WorkflowState | null;
    team?: TeamPart[];
    id?: number;
    created_at?: string | null;
    feedback?: 'up' | 'down' | null;
};

// The documents attached to a message: named when it was sent, or found in its saved text
function filesOf(m: { text: string; files?: string[] }) {
    return m.files?.length ? m.files : withoutDocuments(m.text).files;
}

export default function Home() {
    const [searchParams, setSearchParams] = useSearchParams();
    const [agents, setAgents] = useState<Agent[]>([]);
    const [models, setModels] = useState<Model[]>([]);
    const [loadError, setLoadError] = useState('');
    const [messages, setMessages] = useState<ChatMessage[]>([]);
    const [chats, setChats] = useState<ChatSummary[]>([]);
    const [conversationId, setConversationId] = useState<string | null>(null);
    const [input, setInput] = useState('');
    const [attached, setAttached] = useState<Attached[]>([]);
    const [attachError, setAttachError] = useState('');
    const [dragging, setDragging] = useState(false);
    const [viewing, setViewing] = useState<string | null>(null);
    const [loading, setLoading] = useState(false);
    const [approvals, setApprovals] = useState<Approval[]>([]);
    const [paused, setPaused] = useState<PausedRun[]>([]);
    const [activity, setActivity] = useState<Activity | null>(null);
    const [watch, setWatch] = useState(0);
    const [showRuns, setShowRuns] = useState(false);
    const [canChangeModel, setCanChangeModel] = useState(false);
    const [estimate, setEstimate] = useState<Estimate | null>(null);
    const [suggested, setSuggested] = useState<string | null>(null);
    const [, setCurrencyCode] = useState('USD');
    const [workflows, setWorkflows] = useState<Workflow[]>([]);
    const [workflowId, setWorkflowId] = useState('');
    const [limit, setLimit] = useState('');  // this job's own change limit, or '' for the workflow's
    const [showWorkflows, setShowWorkflows] = useState(false);
    const [showSwarm, setShowSwarm] = useState(false);
    const [showAdd, setShowAdd] = useState(false);  // the menu behind the plus button
    const [showFolders, setShowFolders] = useState(false);
    const [folders, setFolders] = useState<FolderList>({ folders: [], max_folders: 1 });
    const answered = useRef(new Set<string>());
    const activeId = useRef<string | null>(null);
    const inputRef = useRef<HTMLTextAreaElement>(null);
    const fileRef = useRef<HTMLInputElement>(null);
    const endRef = useRef<HTMLDivElement>(null);
    const messagesRef = useRef<HTMLDivElement>(null);
    const userScrolledUp = useRef<boolean>(false);

    function handleScroll() {
        const el = messagesRef.current;
        if (!el) return;
        const distanceToBottom = el.scrollHeight - el.scrollTop - el.clientHeight;
        userScrolledUp.current = distanceToBottom > 100;
    }

    useEffect(() => {
        getAgents().then(setAgents).catch(() => setLoadError('Could not load agents.'));
        getModels('chat').then(setModels).catch(() => {});
        getPermissions().then(p => setCanChangeModel(p.change_model)).catch(() => {});
        // Costs are shown in the currency the service is set to. Until it is known, and if it cannot be loaded, they are in dollars
        getCurrency().then(found => { setCurrency(found); setCurrencyCode(found.code); }).catch(() => {});
        getWorkflows().then(setWorkflows).catch(() => {});
    }, []);

    const picked = workflows.find(w => w.id === workflowId) ?? null;
    const inUse = folders.folders.find(folder => folder.in_use && !folder.missing) ?? null;
    const wanted = searchParams.get('agent');
    const agent = agents.find(a => a.id === wanted) ?? agents[0] ?? null;

    function refreshChats(agentId: string) {
        getConversations(agentId)
            .then(list => {
                if (activeId.current === agentId) setChats(list);
            })
            .catch(() => {});
    }

    // A different agent means a fresh conversation
    useEffect(() => {
        activeId.current = agent?.id ?? null;
        userScrolledUp.current = false;
        setMessages([]);
        setChats([]);
        setConversationId(null);
        setAttached([]);
        setFolders({ folders: [], max_folders: 1 });
        setShowAdd(false);
        if (agent) getFolders(agent.id).then(found => { if (activeId.current === agent.id) setFolders(found); }).catch(() => {});
        setAttachError('');
        setLoading(false);
        setEstimate(null);
        if (agent) refreshChats(agent.id);
    }, [agent?.id]);

    // What the next job is likely to cost, shown before it is sent. It is worked out again after each reply, from the real costs so far
    useEffect(() => {
        if (!agent || loading) return;

        const agentId = agent.id;

        getEstimate(agentId)
            .then(found => { if (activeId.current === agentId) setEstimate(found); })
            .catch(() => { if (activeId.current === agentId) setEstimate(null); });
    }, [agent?.id, agent?.model_id, agent?.autonomous, loading]);

    useEffect(() => {
        if (!agent) return;

        let current = true;

        getSuggestion(agent.autonomous ? 'medium' : 'small')
            .then(found => { if (current) setSuggested(found.pick?.model ?? null); })
            .catch(() => { if (current) setSuggested(null); });

        return () => { current = false; };
    }, [agent?.id, agent?.autonomous]);

    // A run may still be going from before a refresh, so pick it up where it is
    useEffect(() => {
        if (!agent) return;

        const agentId = agent.id;
        let cancelled = false;

        async function pickUp() {
            const job = await getJob(agentId);
            if (cancelled || job.status !== 'running') return;

            const saved = job.conversation_id ? await getConversation(job.conversation_id) : null;
            if (cancelled) return;

            setMessages([
                ...(saved ? saved.messages.map(m => ({ role: m.role, text: m.content, image: m.image, images: m.images.map(mediaUrl) })) : []),
                { role: 'user', text: job.message },
            ]);
            setConversationId(job.conversation_id);
            setLoading(true);

            try {
                const reply = await resumeChat(agentId);
                if (cancelled) return;
                await openChat(reply.conversationId);
                setMessages(prev => prev.map((m, i) => (i === prev.length - 1 ? { ...m, log: reply.log } : m)));
                refreshChats(agentId);
            } catch (error) {
                if (cancelled) return;
                const reason = error instanceof Error ? error.message : 'Something went wrong.';
                setMessages(prev => [...prev, { role: 'assistant', text: reason, error: true }]);
            } finally {
                if (!cancelled) setLoading(false);
            }
        }

        pickUp().catch(() => {});

        return () => {
            cancelled = true;
        };
    }, [agent?.id]);

    // A run that stopped part way, such as when the credit ran out, can be carried on from where it stopped
    useEffect(() => {
        setPaused([]);
    }, [agent?.id]);

    useEffect(() => {
        if (!agent || loading) return;

        let cancelled = false;

        getPausedRuns(agent.id)
            .then(found => {
                if (!cancelled) setPaused(found);
            })
            .catch(() => {});

        return () => {
            cancelled = true;
        };
    }, [agent?.id, loading]);

    // Grow the input with its content
    useEffect(() => {
        const box = inputRef.current;
        if (!box) return;
        box.style.height = 'auto';
        box.style.height = `${box.scrollHeight}px`;
    }, [input]);

    // While a reply is on its way, check what the agent is doing and whether it is waiting for a yes or no
    useEffect(() => {
        if (!loading || !agent) {
            setApprovals([]);
            setActivity(null);
            return;
        }

        const agentId = agent.id;
        let stopped = false;

        async function check() {
            try {
                const waiting = await getApprovals(agentId);
                if (!stopped) setApprovals(waiting.filter(item => !answered.current.has(item.id)));
            } catch {
                // Try again on the next tick
            }

            try {
                const doing = await getActivity(agentId);
                if (!stopped) setActivity(doing);
            } catch {
                // The activity line is a nicety, so a missed check is fine
            }
        }

        check();
        const timer = setInterval(check, APPROVAL_CHECK_MS);

        return () => {
            stopped = true;
            clearInterval(timer);
        };
    }, [loading, agent?.id]);

    // Keep the newest message in view unless user scrolled up
    useEffect(() => {
        if (!userScrolledUp.current) {
            endRef.current?.scrollIntoView({ behavior: 'auto' });
        }
    }, [messages, loading, approvals, activity?.events?.length]);

    async function resumePaused(run: PausedRun) {
        if (!agent || loading) return;

        const agentId = agent.id;
        setPaused([]);
        setLoading(true);

        try {
            if (run.conversationId) await openChat(run.conversationId);
            const reply = await resumeRun(run.id, agentId);
            if (activeId.current === agentId) {
                await openChat(reply.conversationId);
                setMessages(prev => prev.map((m, i) => (i === prev.length - 1 ? { ...m, log: reply.log } : m)));
                refreshChats(agentId);
            }
        } catch (error) {
            if (activeId.current === agentId) {
                const reason = error instanceof Error ? error.message : 'Something went wrong.';
                setMessages(prev => [...prev, { role: 'assistant', text: reason, error: true }]);
            }
        } finally {
            setLoading(false);
        }
    }

    async function dropPaused(run: PausedRun) {
        setPaused(prev => prev.filter(item => item.id !== run.id));

        try {
            await discardRun(run.id);
        } catch {
            // It was already gone
        }
    }

    async function stopAgent() {
        if (!agent) return;

        try {
            await stopRun(agent.id);
        } catch {
            // It had already finished
        }
    }

    async function changeModel(modelId: string) {
        if (!agent || modelId === agent.model_id) return;

        try {
            const updated = await setAgentModel(agent.id, modelId);
            setAgents(prev => prev.map(a => (a.id === updated.id ? updated : a)));
            setLoadError('');
        } catch (error) {
            setLoadError(error instanceof Error ? error.message : 'Could not change the model.');
        }
    }

    async function changeReasoning(level: string) {
        if (!agent) return;

        try {
            const updated = await setAgentReasoning(agent.id, level || null);
            setAgents(prev => prev.map(a => (a.id === updated.id ? updated : a)));
            setLoadError('');
        } catch (error) {
            setLoadError(error instanceof Error ? error.message : 'Could not change the reasoning level.');
        }
    }

    async function answerApproval(approval: Approval, approved: boolean, remember = false) {
        answered.current.add(approval.id);
        setApprovals(prev => prev.filter(item => item.id !== approval.id));

        try {
            if (remember) { await decideApproval(approval.id, approved, true); } else { await decideApproval(approval.id, approved); }
        } catch {
            // It already timed out or was answered elsewhere
        }
    }

    async function addFiles(files: File[]) {
        if (files.length === 0 || !agent) return;

        let imageRoom = MAX_IMAGES - attached.filter(a => !a.name).length;
        let documentRoom = MAX_DOCUMENTS - attached.filter(a => a.name).length;
        const usable: File[] = [];
        let problem = '';

        for (const file of files) {
            const issue = fileProblem(file);
            const picture = file.type.startsWith('image/');

            if (issue) problem = issue;
            else if (picture && imageRoom-- <= 0) problem = `You can attach up to ${MAX_IMAGES} images.`;
            else if (!picture && documentRoom-- <= 0) problem = `You can attach up to ${MAX_DOCUMENTS} documents.`;
            else usable.push(file);
        }

        try {
            const added = await Promise.all(usable.map(readImage));
            setAttached(prev => [...prev, ...added]);
        } catch (error) {
            problem = error instanceof Error ? error.message : 'Could not read that file.';
        }

        setAttachError(problem);
    }

    function handlePaste(e: React.ClipboardEvent) {
        const files = [...e.clipboardData.files].filter(file => file.type.startsWith('image/'));
        if (files.length === 0) return;

        e.preventDefault();
        addFiles(files);
    }

    function hasFiles(e: React.DragEvent) {
        return [...e.dataTransfer.types].includes('Files');
    }

    function handleDragOver(e: React.DragEvent) {
        if (!hasFiles(e)) return;
        e.preventDefault();
        setDragging(true);
    }

    function handleDragLeave(e: React.DragEvent) {
        if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setDragging(false);
    }

    function handleDrop(e: React.DragEvent) {
        if (!hasFiles(e)) return;
        e.preventDefault();
        setDragging(false);
        addFiles([...e.dataTransfer.files]);
    }

    function handleFilePick(e: React.ChangeEvent<HTMLInputElement>) {
        addFiles([...(e.target.files ?? [])]);
        e.target.value = '';
    }

    async function handleSubmit(e: React.FormEvent) {
        e.preventDefault();
        await send(input.trim(), attached);
    }

    async function send(text: string, sent: Attached[], fromBox = true) {
        if ((!text && sent.length === 0) || loading || !agent) return;

        const agentId = agent.id;

        userScrolledUp.current = false;
        const pictures = sent.filter(a => !a.name);
        const documents = sent.filter(a => a.name).map(a => ({ name: a.name ?? '', data: a.data }));

        setMessages(prev => [...prev, { role: 'user', text, images: pictures.map(a => a.preview), files: documents.map(d => d.name) }]);
        if (fromBox) {
            setInput('');
            setAttached([]);
        }
        setAttachError('');
        setLoading(true);

        try {
            const chosen = workflows.some(w => w.id === workflowId) ? workflowId : null;
            const images = pictures.map(a => a.data);
            const reply = documents.length
                ? await getChat(text, agentId, conversationId, images, chosen, chosen && limit !== '' ? Number(limit) : null, documents)
                : chosen && limit !== ''
                    ? await getChat(text, agentId, conversationId, images, chosen, Number(limit))
                    : chosen
                        ? await getChat(text, agentId, conversationId, images, chosen)
                        : await getChat(text, agentId, conversationId, images);
            if (activeId.current === agentId) {
                setConversationId(reply.conversationId);
                setMessages(prev => [...prev, { role: 'assistant', text: reply.text, image: reply.image, log: reply.log, workflow: reply.workflow, team: reply.team, created_at: new Date().toISOString() }]);
                refreshChats(agentId);
                syncSaved(reply.conversationId, agentId);
            }
        } catch (error) {
            if (activeId.current === agentId) {
                const reason = error instanceof Error ? error.message : 'Something went wrong.';
                setMessages(prev => [
                    ...prev.map((m, i) => (i === prev.length - 1 ? { ...m, error: true } : m)),
                    { role: 'assistant', text: reason, error: true },
                ]);
            }
        } finally {
            setLoading(false);
        }
    }

    // A reply is shown before the server has given it an id, so the ids and times are filled in afterwards, once the saved chat matches what is on screen
    async function syncSaved(id: string, agentId: string) {
        try {
            const saved = await getConversation(id);
            if (!saved?.messages || activeId.current !== agentId) return;

            setMessages(prev => (prev.length !== saved.messages.length ? prev : prev.map((m, i) => (
                saved.messages[i].role === m.role
                    ? { ...m, id: saved.messages[i].id, created_at: saved.messages[i].created_at ?? m.created_at, feedback: saved.messages[i].feedback }
                    : m
            ))));
        } catch {
            // The bar still works without it, apart from rating
        }
    }

    async function rate(index: number, value: 'up' | 'down') {
        const message = messages[index];
        if (!message?.id) return;

        const next = message.feedback === value ? null : value;
        setMessages(prev => prev.map((m, i) => (i === index ? { ...m, feedback: next } : m)));

        try {
            await setMessageFeedback(message.id, next);
        } catch (error) {
            setMessages(prev => prev.map((m, i) => (i === index ? { ...m, feedback: message.feedback } : m)));
            setLoadError(error instanceof Error ? error.message : 'Could not save that rating.');
        }
    }

    function startNewChat() {
        setMessages([]);
        setConversationId(null);
    }

    async function openChat(id: string) {
        const agentId = activeId.current;

        try {
            const saved = await getConversation(id);
            if (activeId.current !== agentId) return;
            setMessages(saved.messages.map(m => ({
                role: m.role,
                text: m.content,
                image: m.image,
                images: m.images.map(mediaUrl),
                id: m.id,
                created_at: m.created_at,
                feedback: m.feedback,
            })));
            setConversationId(id);
            setLoadError('');
        } catch (error) {
            setLoadError(error instanceof Error ? error.message : 'Could not open that chat.');
        }
    }

    async function removeChat(chat: ChatSummary) {
        if (!window.confirm(`Delete "${chat.title}"?`)) return;

        try {
            await deleteConversation(chat.id);
            setChats(prev => prev.filter(c => c.id !== chat.id));
            if (chat.id === conversationId) startNewChat();
        } catch {
            setLoadError('Could not delete that chat.');
        }
    }

    function handleKeyDown(e: React.KeyboardEvent<HTMLTextAreaElement>) {
        if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
            e.preventDefault();
            e.currentTarget.form?.requestSubmit();
        }
    }

    return (
        <div
            className="chat"
            data-testid="chat"
            onDragOver={handleDragOver}
            onDragLeave={handleDragLeave}
            onDrop={handleDrop}
        >
            <div className="chatHeader">
                <AgentPicker
                    agents={agents}
                    selected={agent}
                    onSelect={a => setSearchParams({ agent: a.id })}
                />
                <span className="headerSpacer" />
                {agent && (
                    <ChatHistory
                        chats={chats}
                        activeId={conversationId}
                        disabled={loading}
                        onOpen={openChat}
                        onNew={startNewChat}
                        onDelete={removeChat}
                    />
                )}
                {agent && (
                    <button type="button" className="pickerButton" disabled={loading} title="Past runs, and branching a new attempt from any step" onClick={() => setShowRuns(true)}>
                        <GitBranch size={16} />
                        <span className="pickerName">Runs</span>
                    </button>
                )}
                {loadError && <span className="chatError">{loadError}</span>}
            </div>

            <div className="chatMessages" ref={messagesRef} onScroll={handleScroll}>
                {agent && messages.length === 0 && !loading && (
                    <div className="chatEmpty">
                        <Avatar name={agent.name} headshot={agent.headshot} size={5} />
                        <h2>{agent.name}</h2>
                        <p>{agent.description}</p>
                    </div>
                )}

                {messages.map((m, i) => (
                    <div key={i} className={`chatRow ${m.role}`}>
                        {m.role === 'assistant' && agent && (
                            <Avatar name={agent.name} headshot={agent.headshot} size={2} />
                        )}
                        <div className={`chatMessage ${m.role}`}>
                            {m.images && m.images.length > 0 && (
                                <div className="chatAttachments">
                                    {m.images.map((src, n) => (
                                        <button
                                            key={n}
                                            type="button"
                                            className="chatAttachment"
                                            aria-label="View image"
                                            onClick={() => setViewing(src)}
                                        >
                                            <img src={src} alt="Attached" />
                                        </button>
                                    ))}
                                </div>
                            )}
                            {m.role === 'assistant' && m.log && <WorkSummary log={m.log} />}
                            {m.role === 'assistant' && m.workflow && <PhaseTracker state={m.workflow} />}
                            {m.role === 'assistant' && m.team && <TeamBoard parts={m.team} />}
                            {m.role === 'user' && filesOf(m).length > 0 && (
                                <div className="chatFiles">
                                    {filesOf(m).map((name, n) => <span key={n} className="fileChip"><FileText size={14} />{name}</span>)}
                                </div>
                            )}
                            {m.role === 'assistant' && !m.error ? <Markdown text={m.text} /> : withoutDocuments(m.text).text}
                            {m.image && (
                                <img
                                    className="chatImage"
                                    src={mediaUrl(m.image)}
                                    alt="Generated"
                                    onClick={() => setViewing(mediaUrl(m.image as string))}
                                />
                            )}
                            {m.role === 'assistant' && !m.error && !(loading && i === messages.length - 1) && (
                                <MessageActions
                                    text={m.text}
                                    createdAt={m.created_at}
                                    feedback={m.feedback}
                                    canRate={m.id !== undefined}
                                    canRetry={i === messages.length - 1 && !loading && i > 0 && messages[i - 1].role === 'user' && !(messages[i - 1].images?.length)}
                                    onRate={value => rate(i, value)}
                                    onRetry={() => send(messages[i - 1].text, [], false)}
                                />
                            )}
                        </div>
                    </div>
                ))}

                {loading && agent && <div className="workFeed"><WorkList events={activity?.events} /></div>}

                {agent && approvals.map(approval => (
                    <div key={approval.id} className="chatRow assistant">
                        <ApprovalCard agentName={agent.name} agentId={agent.id} headshot={agent.headshot} approval={approval} onAnswer={answerApproval} />
                    </div>
                ))}

                {loading && agent && approvals.length === 0 && !activity?.running && (
                    <div className="chatRow assistant">
                        <Avatar name={agent.name} headshot={agent.headshot} size={2} />
                        <div className="chatMessage assistant">
                            <div className="typing"><span /><span /><span /></div>
                        </div>
                    </div>
                )}

                {loading && agent && approvals.length === 0 && activity?.running && <ActivityLine activity={activity} onStop={stopAgent} />}

                {!loading && agent && paused.map(run => (
                    <div key={run.id} className="chatRow assistant">
                        <PausedRunCard agentName={agent.name} headshot={agent.headshot} run={run} onResume={resumePaused} onDiscard={dropPaused} />
                    </div>
                ))}

                <div ref={endRef} />
            </div>

            {loading && (activity?.workflow || (activity?.team && activity.team.length > 0)) && (
                <div className="runStatus" data-testid="runStatus">
                    {activity.workflow && <PhaseTracker state={activity.workflow} pinned />}
                    {activity.team && <TeamBoard parts={activity.team} pinned />}
                </div>
            )}

            <form className="composer" onSubmit={handleSubmit}>
                {attachError && <div className="chatError" role="alert">{attachError}</div>}
                {attached.length > 0 && (
                    <div className="attachStrip">
                        {attached.map(a => (
                            <div key={a.id} className={a.name ? 'attachFile' : 'attachThumb'}>
                                {a.name ? <span className="fileChip"><FileText size={14} />{a.name}</span> : <img src={a.preview} alt="Attachment preview" />}
                                <button
                                    type="button"
                                    className="attachRemove"
                                    aria-label={a.name ? `Remove ${a.name}` : 'Remove image'}
                                    onClick={() => setAttached(prev => prev.filter(x => x.id !== a.id))}
                                >
                                    <X size={12} />
                                </button>
                            </div>
                        ))}
                    </div>
                )}
                <input
                    ref={fileRef}
                    type="file"
                    accept={ACCEPTED}
                    multiple
                    hidden
                    data-testid="file-input"
                    onChange={handleFilePick}
                />
                <div className="addMenuAnchor">
                    <button
                        type="button"
                        className="attachButton"
                        aria-label="Add"
                        aria-haspopup="menu"
                        aria-expanded={showAdd}
                        title="Add files or a folder"
                        disabled={!agent}
                        onClick={() => setShowAdd(open => !open)}
                    >
                        <Plus size={18} />
                    </button>
                    {showAdd && (
                        <>
                            <div className="addMenuShade" onClick={() => setShowAdd(false)} />
                            <div className="addMenu" role="menu">
                                <button
                                    type="button"
                                    role="menuitem"
                                    disabled={loading}
                                    title="Attach images or documents to your message"
                                    onClick={() => { setShowAdd(false); fileRef.current?.click(); }}
                                >
                                    <Paperclip size={16} />
                                    Add files
                                </button>
                                <button type="button" role="menuitem" onClick={() => { setShowAdd(false); setShowFolders(true); }}>
                                    <FolderPlus size={16} />
                                    Add a folder
                                </button>
                            </div>
                        </>
                    )}
                </div>
                <textarea
                    ref={inputRef}
                    rows={1}
                    value={input}
                    onChange={e => setInput(e.target.value)}
                    onKeyDown={handleKeyDown}
                    onPaste={handlePaste}
                    placeholder={agent ? `Message ${agent.name}...` : 'Loading agents...'}
                />
                <button
                    type="submit"
                    className="sendButton"
                    aria-label="Send"
                    disabled={loading || !agent || (!input.trim() && attached.length === 0)}
                >
                    <ArrowUp size={18} />
                </button>
                <div className="composerDock">
                    {agent && canChangeModel && models.length > 0 && (
                        <ModelPicker models={models} value={agent.model_id} disabled={loading} suggested={suggested} opens="up" onChange={changeModel} />
                    )}
                    {agent && canChangeModel && (
                        <ReasoningPicker
                            model={models.find(m => m.id === agent.model_id)}
                            value={agent.reasoning}
                            disabled={false}
                            onChange={changeReasoning}
                        />
                    )}
                    {agent && (
                        <select
                            className="modelPicker"
                            aria-label="Workflow"
                            title="The structure the next job follows"
                            value={workflows.some(w => w.id === workflowId) ? workflowId : ''}
                            disabled={loading}
                            onChange={e => (e.target.value === MANAGE ? setShowWorkflows(true) : e.target.value === SWARM ? setShowSwarm(true) : setWorkflowId(e.target.value))}
                        >
                            <option value="">No workflow</option>
                            {workflows.map(w => <option key={w.id} value={w.id}>{w.name}</option>)}
                            <option value={MANAGE}>Manage workflows…</option>
                            <option value={SWARM}>Helpers and teams…</option>
                        </select>
                    )}
                    {agent && picked && (
                        <select
                            className="modelPicker"
                            aria-label="Change limit"
                            title="The most lines this job may add and remove"
                            value={limit}
                            disabled={loading}
                            onChange={e => setLimit(e.target.value)}
                        >
                            <option value="">Limit: {picked.max_changed_lines ? `${picked.max_changed_lines} lines` : 'none'}</option>
                            {LIMITS.map(lines => <option key={lines} value={lines}>Limit: {lines} lines</option>)}
                            <option value="0">Limit: none for this job</option>
                        </select>
                    )}
                    {agent && inUse && (
                        <button type="button" className="folderChip" title={`${agent.name} works in ${inUse.path}`} onClick={() => setShowFolders(true)}>
                            <Folder size={14} />
                            {inUse.name}
                        </button>
                    )}
                    <span className="headerSpacer" />
                    {agent && estimate && !loading && <EstimatePill estimate={estimate} autonomous={Boolean(agent.autonomous)} />}
                </div>
            </form>

            {dragging && (
                <div className="dropZone">
                    <ImagePlus size={32} />
                    <span>Drop to attach</span>
                </div>
            )}

            {viewing && <ImageViewer src={viewing} onClose={() => setViewing(null)} />}
            {showSwarm && <SwarmSettingsModal onClose={() => setShowSwarm(false)} />}
            {showFolders && agent && (
                <FolderModal agentId={agent.id} agentName={agent.name} folders={folders} onChange={setFolders} onClose={() => setShowFolders(false)} />
            )}
            {showWorkflows && <WorkflowsModal workflows={workflows} onChange={setWorkflows} onClose={() => setShowWorkflows(false)} />}
            {showRuns && agent && (
                <RunsModal
                    agent={agent}
                    agents={agents}
                    onClose={() => setShowRuns(false)}
                    onForked={({ agentId }) => {
                        if (agentId === agent.id) getPausedRuns(agent.id).then(setPaused).catch(() => {});
                    }}
                />
            )}
        </div>
    );
}
