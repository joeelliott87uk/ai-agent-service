import { useEffect, useRef, useState, type ReactNode } from 'react';
import { useSearchParams } from 'react-router-dom';
import { ArrowUp, AtSign, Eye, FileText, Folder, FolderPlus, GitBranch, ImagePlus, KeyRound, PanelRight, Paperclip, Plus, X } from 'lucide-react';
import AgentPicker from '../components/AgentPicker';
import ActivityLine, { WorkList, WorkSummary, plainTool } from '../components/ActivityLine';
import ApprovalCard from '../components/ApprovalCard';
import Avatar from '../components/Avatar';
import ChatHistory from '../components/ChatHistory';
import EstimatePill from '../components/EstimatePill';
import SecretsModal from '../components/SecretsModal';
import SidePanel, { type PanelTab } from '../components/SidePanel';
import { announce, askToNotify, titleWhile } from '../notify';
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
import HelperBoard from '../components/HelperBoard';
import WorkflowsModal from '../components/WorkflowsModal';
import ReasoningPicker from '../components/ReasoningPicker';
import {
    deleteConversation,
    deletePanelDoc,
    decideApproval,
    getAgents,
    getChat,
    getJob,
    getPanel,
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
    tellAgent,
    tickPanelLine,
    type Activity,
    type LookingAt,
    type Agent,
    type Approval,
    type ChatSummary,
    type Estimate,
    type FolderList,
    type Model,
    type Panel,
    type PanelDoc,
    type PausedRun,
    type TeamPart,
    type Helper,
    type DocDraft,
    savePanelDoc,
    sharePanelDoc,
    type WorkLog,
    type Workflow,
    type WorkflowState,
    type Pointed,
    type PhaseEdit,
} from '../api';
import { watchAgent } from '../live';
import { ACCEPTED, MAX_DOCUMENTS, MAX_IMAGES, fileProblem, readImage, withoutDocuments, type Attached } from '../images';

const APPROVAL_CHECK_MS = 800;
const JOB_WATCH_MS = 5000;
const LIMITS = [50, 200, 500, 2000];  // change limits offered for one job
const SECRETS = '__secrets';  // the entry in the workflow menu that opens the user's secrets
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
    helpers?: Helper[];
    id?: number;
    created_at?: string | null;
    feedback?: 'up' | 'down' | null;
};

// The documents attached to a message: named when it was sent, or found in its saved text
function filesOf(m: { text: string; files?: string[] }) {
    return m.files?.length ? m.files : withoutDocuments(m.text).files;
}

// When the chat sits inside a project in Code: only the agents let into that project are offered, and it says so when
// the one chosen is working somewhere else
export type ChatPlace = {
    projectId: string;
    projectName: string;
    agentIds: string[];
    empty: ReactNode;  // shown in place of the chat while no agent is in the project
    onWorkHere: (agentId: string) => Promise<unknown>;
    looking?: LookingAt | null;  // the file open in the editor and where the cursor is, which goes with each message
    onReview?: () => void;  // opens what the agents changed, from a card that asks for a phase's work to be approved
    point?: Pointing;  // what the user points at with the next message, and how more is found to point at
    ask?: { id: number; text: string; context?: Pointed[] } | null;  // a message the window wants sent now, such as a request to review. A new id is a new request
};

// The things pointed at for the next message. The window holds them, since it is the editor and the terminals that add
// most of them. find is asked for what matches a few typed letters
export type Pointing = {
    items: Pointed[];
    add: (item: Pointed) => void;
    remove: (index: number) => void;
    clear: () => void;
    find: (query: string) => Promise<Pointed[]>;
};

const PLAN_FIRST = 'code-plan-first';  // where the choice is kept between visits
const AT = /(?:^|\s)@([^\s@]*)$/;  // an @ and what was typed after it, at the end of the message being written

export default function Home({ place }: { place?: ChatPlace }) {
    const [searchParams, setSearchParams] = useSearchParams();
    const [everyAgent, setAgents] = useState<Agent[]>([]);
    const [chosen, setChosen] = useState<string | null>(null);  // the agent picked inside a project, where the address is the project's
    const [models, setModels] = useState<Model[]>([]);
    const [loadError, setLoadError] = useState('');
    const [messages, setMessages] = useState<ChatMessage[]>([]);
    const [chats, setChats] = useState<ChatSummary[]>([]);
    const [conversationId, setConversationId] = useState<string | null>(null);
    const [input, setInput] = useState('');
    const [planFirst, setPlanFirst] = useState(() => { try { return window.localStorage.getItem(PLAN_FIRST) === 'yes'; } catch { return false; } });  // in Code: no change to a file until a plan is approved
    const [offered, setOffered] = useState<Pointed[]>([]);  // what can be pointed at for the @ being typed
    const asked = useRef(0);
    const [attached, setAttached] = useState<Attached[]>([]);
    const [attachError, setAttachError] = useState('');
    const [dragging, setDragging] = useState(false);
    const [viewing, setViewing] = useState<string | null>(null);
    const [loading, setLoading] = useState(false);
    const [approvals, setApprovals] = useState<Approval[]>([]);
    const announced = useRef(new Set<string>());  // cards the user has already been told about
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
    const [budget, setBudget] = useState('');  // this job's own budget in dollars, or '' for the one in the settings
    const [limit, setLimit] = useState('');  // this job's own change limit, or '' for the workflow's
    const [showWorkflows, setShowWorkflows] = useState(false);
    const [showSwarm, setShowSwarm] = useState(false);
    const [showSecrets, setShowSecrets] = useState(false);
    const [panel, setPanel] = useState<Panel | null>(null);  // what the panel beside the chat shows for this agent
    const [panelOpen, setPanelOpen] = useState(false);
    const [panelTab, setPanelTab] = useState<PanelTab>('browser');
    const panelSeen = useRef('');  // what the panel held when it was last looked at, so something new can open it
    const [showAdd, setShowAdd] = useState(false);  // the menu behind the plus button
    const [showFolders, setShowFolders] = useState(false);
    const [folders, setFolders] = useState<FolderList>({ folders: [], max_folders: 1 });
    const [foldersOf, setFoldersOf] = useState<string | null>(null);  // the agent the folders above were read for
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
    const agents = place ? everyAgent.filter(a => place.agentIds.includes(a.id)) : everyAgent;
    const wanted = place ? chosen : searchParams.get('agent');
    const agent = agents.find(a => a.id === wanted) ?? agents[0] ?? null;

    function readFolders(agentId: string) {
        return getFolders(agentId).then(found => { if (activeId.current === agentId) { setFolders(found); setFoldersOf(agentId); } }).catch(() => {});
    }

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
        if (agent) readFolders(agent.id);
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

    // The panel is kept up to date while the agent works and while it is open. When the agent's browser shows something
    // new, or the agent writes or changes a document, the panel opens on it by itself
    useEffect(() => {
        if (!agent) {
            setPanel(null);
            return;
        }

        const agentId = agent.id;
        let stopped = false;
        let first = panelSeen.current.split('|')[0] !== agentId;

        async function refresh() {
            try {
                const found = await getPanel(agentId);
                if (stopped) return;

                const looks = found.views.length ? String(found.views[found.views.length - 1].at) : '';
                const written = found.docs.map(doc => doc.id + doc.updated_at).join(',');
                const [, lastLooks, lastWritten] = panelSeen.current.split('|');

                if (!first && looks !== lastLooks && looks) {
                    setPanelTab('browser');
                    setPanelOpen(true);
                } else if (!first && written !== lastWritten && written && loading) {
                    setPanelTab('docs');
                    setPanelOpen(true);
                }

                first = false;
                panelSeen.current = [agentId, looks, written].join('|');
                setPanel(found);
            } catch {
                // Try again on the next tick
            }
        }

        refresh();

        if (!loading && !panelOpen) return () => { stopped = true; };

        const timer = window.setInterval(refresh, 2000);

        return () => {
            stopped = true;
            window.clearInterval(timer);
        };
    }, [agent, loading, panelOpen]);

    const [queued, setQueued] = useState<string[]>([]);  // said to the working agent and not yet read by it
    const [tellError, setTellError] = useState('');
    const read = (activity?.events ?? []).filter(event => event.kind === 'told').map(event => event.text);
    const unread = queued.filter(text => !read.some(seen => text.startsWith(seen.replace(/…$/, ''))));

    useEffect(() => {
        if (!loading) { setQueued([]); setTellError(''); }
    }, [loading]);

    // On a wide screen the open panel takes its own space and the chat moves over, so both can be read at once
    useEffect(() => {
        document.body.classList.toggle('panelOpen', panelOpen);

        return () => document.body.classList.remove('panelOpen');
    }, [panelOpen]);

    async function tickLine(doc: PanelDoc, index: number, done: boolean) {
        try {
            const saved = await tickPanelLine(doc.id, index, done);
            setPanel(prev => prev && { ...prev, docs: prev.docs.map(item => (item.id === saved.id ? saved : item)) });
        } catch (error) {
            setLoadError(error instanceof Error ? error.message : 'Could not save that tick');
        }
    }

    // What the user typed into a document, or a new one of theirs. The error goes back to the editor, which keeps the text
    async function saveDoc(doc: PanelDoc | null, draft: DocDraft) {
        const saved = await savePanelDoc(agent!.id, doc?.id ?? null, draft);
        setPanel(prev => prev && { ...prev, docs: doc ? prev.docs.map(item => (item.id === saved.id ? saved : item)) : [...prev.docs, saved] });

        return saved;
    }

    async function shareDoc(doc: PanelDoc, shared: boolean) {
        setPanel(prev => prev && { ...prev, docs: prev.docs.map(item => (item.id === doc.id ? { ...item, shared } : item)) });

        try {
            await sharePanelDoc(doc.id, shared);
        } catch {
            setPanel(prev => prev && { ...prev, docs: prev.docs.map(item => (item.id === doc.id ? { ...item, shared: !shared } : item)) });
        }
    }

    async function removeDoc(doc: PanelDoc) {
        try {
            await deletePanelDoc(doc.id);
            setPanel(prev => prev && { ...prev, docs: prev.docs.filter(item => item.id !== doc.id) });
        } catch (error) {
            setLoadError(error instanceof Error ? error.message : 'Could not delete the document');
        }
    }

    // A card that arrives while the user is looking elsewhere is announced, and the tab's title says one is waiting
    useEffect(() => {
        const fresh = approvals.filter(item => !announced.current.has(item.id));

        fresh.forEach(item => announced.current.add(item.id));
        if (fresh.length > 0 && agent) announce(`${fresh[0].worker || agent.name} needs your approval`, `To ${plainTool(fresh[0].tool)}. The job waits until you answer.`);

        return titleWhile(approvals.length > 0 ? `(${approvals.length}) Approval needed` : null);
    }, [approvals, agent]);

    // While a reply is on its way, check what the agent is doing and whether it is waiting for a yes or no
    useEffect(() => {
        if (!loading || !agent) {
            setApprovals([]);
            setActivity(null);
            return;
        }

        // The server sends each change as it happens. Where it cannot, the page asks every APPROVAL_CHECK_MS instead
        return watchAgent(agent.id, live => {
            if (live.approvals) setApprovals(live.approvals.filter(item => !answered.current.has(item.id)));
            if (live.activity) setActivity(live.activity);
        }, APPROVAL_CHECK_MS);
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

    async function answerApproval(approval: Approval, approved: boolean, remember = false, more: { reason?: string; edits?: PhaseEdit[] } = {}) {
        answered.current.add(approval.id);
        setApprovals(prev => prev.filter(item => item.id !== approval.id));

        try {
            if (more.reason || more.edits?.length) { await decideApproval(approval.id, approved, remember, more); } else if (remember) { await decideApproval(approval.id, approved, true); } else { await decideApproval(approval.id, approved); }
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

        if (loading) {
            await tell(input.trim());
            return;
        }

        await send(input.trim(), attached);
    }

    // While the agent works, what is typed is said to it there and then: it reads it at its next step and is not stopped
    async function tell(text: string) {
        if (!text || !agent) return;

        setInput('');
        setQueued(before => [...before, text]);

        try {
            await tellAgent(agent.id, text);
        } catch (error) {
            setQueued(before => before.filter(item => item !== text));
            setInput(text);
            setTellError(error instanceof Error ? error.message : 'Could not reach the agent');
        }
    }

    async function send(text: string, sent: Attached[], fromBox = true, more: Pointed[] = []) {
        if ((!text && sent.length === 0) || loading || !agent) return;

        const agentId = agent.id;

        userScrolledUp.current = false;
        askToNotify();  // so a card that needs an answer can reach the user while they are away from the page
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
            const cap = Number(budget) > 0 ? Number(budget) : null;
            const looking = place?.looking && !elsewhere ? place.looking : null;
            const context = place?.point && !elsewhere ? [...(fromBox ? place.point.items : []), ...more] : [];

            if (fromBox) place?.point?.clear();

            const plan = Boolean(place) && !elsewhere && planFirst && !chosen;  // a workflow that was picked is the plan already
            const reply = looking || context.length || plan
                ? await getChat(text, agentId, conversationId, images, chosen, chosen && limit !== '' ? Number(limit) : null, documents, cap, looking, context, plan)
                : documents.length || cap !== null
                ? await getChat(text, agentId, conversationId, images, chosen, chosen && limit !== '' ? Number(limit) : null, documents, cap)
                : chosen && limit !== ''
                    ? await getChat(text, agentId, conversationId, images, chosen, Number(limit))
                    : chosen
                        ? await getChat(text, agentId, conversationId, images, chosen)
                        : await getChat(text, agentId, conversationId, images);
            if (activeId.current === agentId) {
                setConversationId(reply.conversationId);
                setMessages(prev => [...prev, { role: 'assistant', text: reply.text, image: reply.image, log: reply.log, workflow: reply.workflow, team: reply.team, helpers: reply.helpers, created_at: new Date().toISOString() }]);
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

    const elsewhere = place && agent && foldersOf === agent.id && !folders.folders.some(folder => folder.project_id === place.projectId && folder.in_use);
    const typedAt = place?.point && !elsewhere ? AT.exec(input) : null;
    const atQuery = typedAt ? typedAt[1] : null;

    // What matches the @ being typed is found as it is typed
    useEffect(() => {
        if (atQuery === null || !place?.point) {
            setOffered([]);
            return;
        }

        let wanted = true;

        place.point.find(atQuery).then(found => { if (wanted) setOffered(found); }).catch(() => { if (wanted) setOffered([]); });

        return () => { wanted = false; };
    }, [atQuery, place?.projectId]);

    // Points at one of the things offered, and takes the @ and what was typed after it out of the message
    function pointAt(item: Pointed) {
        if (!typedAt || !place?.point) return;

        setInput(input.slice(0, typedAt.index + (typedAt[0].startsWith('@') ? 0 : 1)));
        setOffered([]);
        place.point.add(item);
        inputRef.current?.focus();
    }

    // A message the window asks for is sent as if it had been typed, once the agent is free to take it
    useEffect(() => {
        if (!place?.ask || place.ask.id === asked.current || !agent || loading) return;

        asked.current = place.ask.id;
        send(place.ask.text, [], false, place.ask.context ?? []);
    }, [place?.ask?.id, agent?.id, loading]);

    function handleKeyDown(e: React.KeyboardEvent<HTMLTextAreaElement>) {
        if (typedAt && offered.length > 0 && (e.key === 'Enter' || e.key === 'Tab') && !e.nativeEvent.isComposing) {
            e.preventDefault();
            pointAt(offered[0]);
            return;
        }

        if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
            e.preventDefault();
            e.currentTarget.form?.requestSubmit();
        }
    }

    if (place && agents.length === 0 && (everyAgent.length > 0 || place.agentIds.length === 0)) return <>{place.empty}</>;

    return (
        <div
            className={place ? 'chat placed' : 'chat'}
            data-testid="chat"
            onDragOver={handleDragOver}
            onDragLeave={handleDragLeave}
            onDrop={handleDrop}
        >
            <div className="chatHeader">
                <AgentPicker
                    agents={agents}
                    selected={agent}
                    onSelect={a => (place ? setChosen(a.id) : setSearchParams({ agent: a.id }))}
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
                {agent && (
                    <button type="button" className="pickerButton" aria-pressed={panelOpen} title="What the agent's browser saw, and the documents and checklists it wrote" onClick={() => setPanelOpen(open => !open)}>
                        <PanelRight size={16} />
                        <span className="pickerName">Panel</span>
                    </button>
                )}
                {loadError && <span className="chatError">{loadError}</span>}
            </div>

            {elsewhere && (
                <div className="chatElsewhere" role="status">
                    <span>{agent.name} is working in {inUse ? inUse.name : 'its own workspace'} right now, not in {place.projectName}.</span>
                    <button type="button" className="secondaryButton" disabled={loading} onClick={() => place.onWorkHere(agent.id).then(() => readFolders(agent.id))}>Work here</button>
                </div>
            )}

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
                            {m.role === 'assistant' && m.helpers && <HelperBoard helpers={m.helpers} />}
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
                {loading && agent && unread.length > 0 && (
                    <ul className="toldWaiting" aria-label="Waiting to be read">
                        {unread.map((text, i) => <li key={i}><span className="workWorker">You: </span>{text} <em>· {agent.name} reads this at the next step</em></li>)}
                    </ul>
                )}
                {tellError && <div className="chatError" role="alert">{tellError}</div>}

                {agent && approvals.slice(0, 1).map(approval => (
                    <div key={approval.id} className="chatRow assistant">
                        <ApprovalCard agentName={agent.name} agentId={agent.id} headshot={agent.headshot} approval={approval} onAnswer={answerApproval} onReview={place?.onReview} waiting={approvals.length} />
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

            {loading && (activity?.workflow || (activity?.team && activity.team.length > 0) || (activity?.helpers && activity.helpers.length > 0)) && (
                <div className="runStatus" data-testid="runStatus">
                    {activity.workflow && <PhaseTracker state={activity.workflow} pinned />}
                    {activity.team && <TeamBoard parts={activity.team} pinned />}
                    {activity.helpers && <HelperBoard helpers={activity.helpers} pinned />}
                </div>
            )}

            <form className="composer" onSubmit={handleSubmit}>
                {attachError && <div className="chatError" role="alert">{attachError}</div>}
                {agent && place?.looking && !elsewhere && (
                    <div className="chatLooking" title={`${agent.name} is told which file you have open and where you are in it, so you can say "this file" or "line ${place.looking.line}"`}>
                        <Eye size={12} />
                        <span>{place.looking.path}</span>
                        {place.looking.selected ? `lines ${place.looking.selected[0]} to ${place.looking.selected[1]}` : `line ${place.looking.line}`}
                    </div>
                )}
                {agent && place?.point && !elsewhere && place.point.items.length > 0 && (
                    <div className="pointedStrip" role="list" aria-label="Pointed at with this message">
                        {place.point.items.map((item, index) => (
                            <span key={`${item.kind} ${item.label}`} role="listitem" className="pointedChip" title={`${agent.name} is given this with your message`}>
                                <AtSign size={11} />
                                <span>{item.label}</span>
                                <button type="button" aria-label={`Stop pointing at ${item.label}`} onClick={() => place.point!.remove(index)}><X size={11} /></button>
                            </span>
                        ))}
                    </div>
                )}
                {typedAt && offered.length > 0 && (
                    <div className="pointMenu" role="listbox" aria-label="Point at">
                        {offered.map((item, index) => (
                            <button key={`${item.kind} ${item.label}`} type="button" role="option" aria-selected={index === 0} className={index === 0 ? 'first' : ''} onMouseDown={e => e.preventDefault()} onClick={() => pointAt(item)}>
                                <span className="pointKind">{item.kind === 'selection' ? 'lines' : item.kind}</span>
                                <span className="pointLabel">{item.label}</span>
                            </button>
                        ))}
                    </div>
                )}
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
                    placeholder={agent ? (loading ? `Tell ${agent.name} something mid-run...` : `Message ${agent.name}...`) : 'Loading agents...'}
                />
                <button
                    type="submit"
                    className="sendButton"
                    aria-label={loading ? 'Tell the agent now' : 'Send'}
                    title={loading ? 'Read at the next step. The work is not stopped.' : undefined}
                    disabled={!agent || (loading ? !input.trim() : !input.trim() && attached.length === 0)}
                >
                    <ArrowUp size={18} />
                </button>
                <div className="composerDock">
                    {agent && place && !elsewhere && (
                        <label className="modelPicker planFirst" title={`${agent.name} must lay the job out in steps and have your yes before it changes any file. For long jobs.`}>
                            <input type="checkbox" checked={planFirst} disabled={loading} onChange={e => { setPlanFirst(e.target.checked); try { window.localStorage.setItem(PLAN_FIRST, e.target.checked ? 'yes' : 'no'); } catch { /* then it is only for this visit */ } }} />
                            <span>Plan first</span>
                        </label>
                    )}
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
                            onChange={e => (e.target.value === MANAGE ? setShowWorkflows(true) : e.target.value === SWARM ? setShowSwarm(true) : e.target.value === SECRETS ? setShowSecrets(true) : setWorkflowId(e.target.value))}
                        >
                            <option value="">No workflow</option>
                            {workflows.map(w => <option key={w.id} value={w.id}>{w.name}</option>)}
                            <option value={MANAGE}>Manage workflows…</option>
                            <option value={SWARM}>Helpers and teams…</option>
                            <option value={SECRETS}>Secrets…</option>
                        </select>
                    )}
                    <button type="button" className="modelPicker" aria-label="Secrets and servers" title="Keys, your server and tool servers. Open at any time, even mid-run." onClick={() => setShowSecrets(true)}>
                        <KeyRound size={14} /><span>Secrets</span>
                    </button>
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
                    {agent && inUse && !(place && !elsewhere) && (
                        <button type="button" className="folderChip" title={`${agent.name} works in ${inUse.path}`} onClick={() => setShowFolders(true)}>
                            <Folder size={14} />
                            {inUse.name}
                        </button>
                    )}
                    <span className="headerSpacer" />
                    {agent?.autonomous && !loading && (
                        <input
                            className="budgetInput"
                            type="number"
                            min="0.01"
                            step="0.01"
                            aria-label="Budget for this job in US dollars"
                            title="The most this job may spend, in US dollars. It stops there until you resume it. Leave empty for the budget in the settings"
                            placeholder={`Budget $${estimate?.cap ?? ''}`}
                            value={budget}
                            onChange={e => setBudget(e.target.value)}
                        />
                    )}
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
            {showSecrets && <SecretsModal onClose={() => setShowSecrets(false)} />}
            {agent && (
                <SidePanel
                    open={panelOpen}
                    agentName={agent.name}
                    panel={panel}
                    tab={panelTab}
                    onTab={setPanelTab}
                    onClose={() => setPanelOpen(false)}
                    onTick={tickLine}
                    onDelete={removeDoc}
                    onSave={saveDoc}
                    onShare={shareDoc}
                />
            )}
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
