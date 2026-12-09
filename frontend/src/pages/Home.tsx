import { useEffect, useRef, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { ArrowUp, ImagePlus, Paperclip, X } from 'lucide-react';
import AgentPicker from '../components/AgentPicker';
import ActivityLine, { WorkList, WorkSummary } from '../components/ActivityLine';
import ApprovalCard from '../components/ApprovalCard';
import Avatar from '../components/Avatar';
import ChatHistory from '../components/ChatHistory';
import ImageViewer from '../components/ImageViewer';
import Markdown from '../components/Markdown';
import ModelPicker from '../components/ModelPicker';
import {
    deleteConversation,
    decideApproval,
    getActivity,
    getAgents,
    getApprovals,
    getChat,
    getConversation,
    getConversations,
    getModels,
    getPermissions,
    mediaUrl,
    setAgentModel,
    stopRun,
    type Activity,
    type Agent,
    type Approval,
    type ChatSummary,
    type Model,
    type WorkLog,
} from '../api';
import { IMAGE_TYPES, MAX_IMAGES, imageProblem, readImage, type Attached } from '../images';

const APPROVAL_CHECK_MS = 800;

type ChatMessage = {
    role: 'user' | 'assistant';
    text: string;
    image?: string | null;
    images?: string[];
    error?: boolean;
    log?: WorkLog | null;
};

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
    const [activity, setActivity] = useState<Activity | null>(null);
    const [canChangeModel, setCanChangeModel] = useState(false);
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
    }, []);

    const wanted = searchParams.get('agent');
    const agent = agents.find(a => a.id === wanted) ?? agents[0] ?? null;

    // When the model list is unknown, let the server decide
    const capabilities = models.find(m => m.id === agent?.model_id)?.capabilities;
    const canSee = !capabilities || capabilities.includes('vision');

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
        setAttachError('');
        setLoading(false);
        if (agent) refreshChats(agent.id);
    }, [agent?.id]);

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

    async function answerApproval(approval: Approval, approved: boolean) {
        answered.current.add(approval.id);
        setApprovals(prev => prev.filter(item => item.id !== approval.id));

        try {
            await decideApproval(approval.id, approved);
        } catch {
            // It already timed out or was answered elsewhere
        }
    }

    async function addFiles(files: File[]) {
        if (files.length === 0 || !agent) return;

        if (!canSee) {
            setAttachError(`${agent.name}'s model cannot look at images. Pick another model for this agent.`);
            return;
        }

        const room = MAX_IMAGES - attached.length;
        const usable: File[] = [];
        let problem = '';

        for (const file of files) {
            const issue = imageProblem(file);
            if (issue) problem = issue;
            else usable.push(file);
        }

        if (usable.length > room) problem = `You can attach up to ${MAX_IMAGES} images.`;

        try {
            const added = await Promise.all(usable.slice(0, Math.max(room, 0)).map(readImage));
            setAttached(prev => [...prev, ...added].slice(0, MAX_IMAGES));
        } catch (error) {
            problem = error instanceof Error ? error.message : 'Could not read that image.';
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
        const text = input.trim();
        if ((!text && attached.length === 0) || loading || !agent) return;

        const agentId = agent.id;
        const sent = attached;

        userScrolledUp.current = false;
        setMessages(prev => [...prev, { role: 'user', text, images: sent.map(a => a.preview) }]);
        setInput('');
        setAttached([]);
        setAttachError('');
        setLoading(true);

        try {
            const reply = await getChat(text, agentId, conversationId, sent.map(a => a.data));
            if (activeId.current === agentId) {
                setConversationId(reply.conversationId);
                setMessages(prev => [...prev, { role: 'assistant', text: reply.text, image: reply.image, log: reply.log }]);
                refreshChats(agentId);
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
                {agent && canChangeModel && models.length > 0 && (
                    <ModelPicker models={models} value={agent.model_id} disabled={loading} onChange={changeModel} />
                )}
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
                            {m.role === 'assistant' && !m.error ? <Markdown text={m.text} /> : m.text}
                            {m.image && (
                                <img
                                    className="chatImage"
                                    src={mediaUrl(m.image)}
                                    alt="Generated"
                                    onClick={() => setViewing(mediaUrl(m.image as string))}
                                />
                            )}
                        </div>
                    </div>
                ))}

                {loading && agent && <div className="workFeed"><WorkList events={activity?.events} /></div>}

                {agent && approvals.map(approval => (
                    <div key={approval.id} className="chatRow assistant">
                        <Avatar name={agent.name} headshot={agent.headshot} size={2} />
                        <ApprovalCard agentName={agent.name} approval={approval} onAnswer={answerApproval} />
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

                <div ref={endRef} />
            </div>

            {attachError && <div className="chatError">{attachError}</div>}

            <form className="composer" onSubmit={handleSubmit}>
                {attached.length > 0 && (
                    <div className="attachStrip">
                        {attached.map(a => (
                            <div key={a.id} className="attachThumb">
                                <img src={a.preview} alt="Attachment preview" />
                                <button
                                    type="button"
                                    className="attachRemove"
                                    aria-label="Remove image"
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
                    accept={IMAGE_TYPES.join(',')}
                    multiple
                    hidden
                    data-testid="file-input"
                    onChange={handleFilePick}
                />
                <button
                    type="button"
                    className="attachButton"
                    aria-label="Attach image"
                    title={canSee ? 'Attach an image' : 'This model cannot look at images'}
                    disabled={!agent || loading}
                    onClick={() => fileRef.current?.click()}
                >
                    <Paperclip size={18} />
                </button>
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
            </form>

            {dragging && (
                <div className="dropZone">
                    <ImagePlus size={32} />
                    <span>Drop to attach</span>
                </div>
            )}

            {viewing && <ImageViewer src={viewing} onClose={() => setViewing(null)} />}
        </div>
    );
}