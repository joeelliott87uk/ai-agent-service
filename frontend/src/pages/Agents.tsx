import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { ArrowUpDown, EllipsisVertical, MessageSquare, NotebookPen, Pencil, Plus, Search, Trash2 } from 'lucide-react';
import { createAgent, deleteAgent, getAgents, getModels, updateAgent } from '../api';
import type { Agent, Model, NewAgent } from '../api';
import AgentModal from '../components/AgentModal';
import Avatar from '../components/Avatar';
import NotesModal from '../components/NotesModal';

const PROVIDER_NAMES: Record<string, string> = { openai: 'OpenAI', google: 'Google', anthropic: 'Anthropic', sogni: 'Sogni' };

export default function Agents() {
    const navigate = useNavigate();
    const [agents, setAgents] = useState<Agent[]>([]);
    const [models, setModels] = useState<Model[]>([]);
    const [search, setSearch] = useState('');
    const [provider, setProvider] = useState('all');
    const [sortAsc, setSortAsc] = useState(true);
    const [menuFor, setMenuFor] = useState<string | null>(null);
    const [modal, setModal] = useState<{ agent: Agent | null } | null>(null);
    const [notesFor, setNotesFor] = useState<Agent | null>(null);
    const [error, setError] = useState('');

    useEffect(() => {
        getAgents().then(setAgents).catch(() => setError('Could not load agents.'));
        getModels('chat').then(setModels).catch(() => setError('Could not load models.'));
    }, []);

    useEffect(() => {
        if (!menuFor) return;
        const close = () => setMenuFor(null);
        window.addEventListener('click', close);
        return () => window.removeEventListener('click', close);
    }, [menuFor]);

    function providerOf(agent: Agent) {
        return models.find(m => m.id === agent.model_id)?.provider ?? 'unknown';
    }

    const providers = [...new Set(agents.map(providerOf))];
    const query = search.trim().toLowerCase();
    const shown = agents
        .filter(a => provider === 'all' || providerOf(a) === provider)
        .filter(a => !query || `${a.name} ${a.description} ${a.model_id}`.toLowerCase().includes(query))
        .sort((a, b) => a.name.localeCompare(b.name) * (sortAsc ? 1 : -1));

    async function handleSave(data: NewAgent) {
        if (modal?.agent) {
            const updated = await updateAgent(modal.agent.id, data);
            setAgents(prev => prev.map(a => (a.id === updated.id ? updated : a)));
        } else {
            const created = await createAgent(data);
            setAgents(prev => [...prev, created]);
        }
        setModal(null);
    }

    async function handleDelete(agent: Agent) {
        if (!window.confirm(`Delete ${agent.name}?`)) return;

        try {
            await deleteAgent(agent.id);
            setAgents(prev => prev.filter(a => a.id !== agent.id));
        } catch {
            setError('Could not delete agent.');
        }
    }

    return (
        <div className="agentsPage">
            <h1 className="pageTitle">Agents</h1>

            <div className="tabs">
                <div className="tab">My Agents</div>
                <button className="primaryButton" onClick={() => setModal({ agent: null })}>
                    <Plus size={16} />
                    Create Agent
                </button>
            </div>

            <div className="agentsToolbar">
                <div className="searchBox">
                    <Search size={18} />
                    <input
                        value={search}
                        onChange={e => setSearch(e.target.value)}
                        placeholder="Search My Agents..."
                    />
                </div>
                <button
                    className="toolbarButton"
                    onClick={() => setSortAsc(prev => !prev)}
                    aria-label="Toggle sort order"
                    title={sortAsc ? 'Sorted A to Z' : 'Sorted Z to A'}
                >
                    <ArrowUpDown size={18} />
                </button>
            </div>

            <div className="chipRow">
                <button className={`chip ${provider === 'all' ? 'active' : ''}`} onClick={() => setProvider('all')}>
                    All
                </button>
                {providers.map(p => (
                    <button key={p} className={`chip ${provider === p ? 'active' : ''}`} onClick={() => setProvider(p)}>
                        {PROVIDER_NAMES[p] ?? p}
                    </button>
                ))}
            </div>

            {error && <div className="agentError">{error}</div>}

            <div className="agentCount">
                {shown.length === agents.length
                    ? `${agents.length} ${agents.length === 1 ? 'agent' : 'agents'}`
                    : `${shown.length} of ${agents.length} agents`}
            </div>

            <div className="agentList">
                {shown.map(agent => (
                    <div key={agent.id} className="agentRow">
                        <div className="agentIdentity">
                            <Avatar name={agent.name} headshot={agent.headshot} />
                            <div className="agentText">
                                <div className="agentName">{agent.name}</div>
                                <div className="agentDescription">{agent.description}</div>
                            </div>
                        </div>
                        <div className="agentColumn">
                            <div>{PROVIDER_NAMES[providerOf(agent)] ?? providerOf(agent)}</div>
                            <div className="agentMuted">{agent.model_id}</div>
                        </div>
                        <div className="agentColumn agentMuted">{agent.voice_id ?? 'No voice'}</div>
                        <button
                            className="iconButton"
                            aria-label={`Chat with ${agent.name}`}
                            title={`Chat with ${agent.name}`}
                            onClick={() => navigate(`/?agent=${agent.id}`)}
                        >
                            <MessageSquare size={18} />
                        </button>
                        <div className="agentMenu">
                            <button
                                className="iconButton"
                                aria-label="Agent actions"
                                onClick={e => {
                                    e.stopPropagation();
                                    setMenuFor(menuFor === agent.id ? null : agent.id);
                                }}
                            >
                                <EllipsisVertical size={18} />
                            </button>
                            {menuFor === agent.id && (
                                <div className="menuPopup">
                                    <button onClick={() => setModal({ agent })}>
                                        <Pencil size={16} />
                                        Edit
                                    </button>
                                    <button onClick={() => setNotesFor(agent)}>
                                        <NotebookPen size={16} />
                                        Notes
                                    </button>
                                    <button className="danger" onClick={() => handleDelete(agent)}>
                                        <Trash2 size={16} />
                                        Delete
                                    </button>
                                </div>
                            )}
                        </div>
                    </div>
                ))}
                {agents.length === 0 && <div className="agentEmpty">No agents yet. Create your first one.</div>}
                {agents.length > 0 && shown.length === 0 && <div className="agentEmpty">No agents match your search.</div>}
            </div>

            {modal && (
                <AgentModal
                    key={modal.agent?.id ?? 'new'}
                    agent={modal.agent}
                    models={models}
                    onSave={handleSave}
                    onClose={() => setModal(null)}
                />
            )}

            {notesFor && <NotesModal key={notesFor.id} agent={notesFor} onClose={() => setNotesFor(null)} />}
        </div>
    );
}
