import { useEffect, useRef, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { ArrowUp } from 'lucide-react';
import AgentPicker from '../components/AgentPicker';
import Avatar from '../components/Avatar';
import Markdown from '../components/Markdown';
import { getAgents, getChat, type Agent } from '../api';
import { trimHistory } from '../history';

type ChatMessage = { role: 'user' | 'assistant'; text: string; image?: string | null; error?: boolean };

export default function Home() {
    const [searchParams, setSearchParams] = useSearchParams();
    const [agents, setAgents] = useState<Agent[]>([]);
    const [loadError, setLoadError] = useState('');
    const [messages, setMessages] = useState<ChatMessage[]>([]);
    const [input, setInput] = useState('');
    const [loading, setLoading] = useState(false);
    const activeId = useRef<string | null>(null);
    const inputRef = useRef<HTMLTextAreaElement>(null);
    const endRef = useRef<HTMLDivElement>(null);

    useEffect(() => {
        getAgents().then(setAgents).catch(() => setLoadError('Could not load agents.'));
    }, []);

    const wanted = searchParams.get('agent');
    const agent = agents.find(a => a.id === wanted) ?? agents[0] ?? null;

    // A different agent means a fresh conversation
    useEffect(() => {
        activeId.current = agent?.id ?? null;
        setMessages([]);
        setLoading(false);
    }, [agent?.id]);

    // Grow the input with its content
    useEffect(() => {
        const box = inputRef.current;
        if (!box) return;
        box.style.height = 'auto';
        box.style.height = `${box.scrollHeight}px`;
    }, [input]);

    // Keep the newest message in view
    useEffect(() => {
        endRef.current?.scrollIntoView({ behavior: 'smooth' });
    }, [messages, loading]);

    async function handleSubmit(e: React.FormEvent) {
        e.preventDefault();
        const text = input.trim();
        if (!text || loading || !agent) return;

        const agentId = agent.id;
        // Failed exchanges are shown but never sent back to the model
        const history = trimHistory(
            messages
                .filter(m => m.text && !m.error)
                .map(m => ({ role: m.role, content: m.text })),
        );

        setMessages(prev => [...prev, { role: 'user', text }]);
        setInput('');
        setLoading(true);

        try {
            const reply = await getChat(text, history, agentId);
            if (activeId.current === agentId) {
                setMessages(prev => [...prev, { role: 'assistant', text: reply.text, image: reply.image }]);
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

    function handleKeyDown(e: React.KeyboardEvent<HTMLTextAreaElement>) {
        if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
            e.preventDefault();
            e.currentTarget.form?.requestSubmit();
        }
    }

    return (
        <div className="chat">
            <div className="chatHeader">
                <AgentPicker
                    agents={agents}
                    selected={agent}
                    onSelect={a => setSearchParams({ agent: a.id })}
                />
                {loadError && <span className="chatError">{loadError}</span>}
            </div>

            <div className="chatMessages">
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
                            {m.role === 'assistant' && !m.error ? <Markdown text={m.text} /> : m.text}
                            {m.image && <img className="chatImage" src={`data:image/png;base64,${m.image}`} alt="Generated" />}
                        </div>
                    </div>
                ))}

                {loading && agent && (
                    <div className="chatRow assistant">
                        <Avatar name={agent.name} headshot={agent.headshot} size={2} />
                        <div className="chatMessage assistant">
                            <div className="typing"><span /><span /><span /></div>
                        </div>
                    </div>
                )}

                <div ref={endRef} />
            </div>

            <form className="composer" onSubmit={handleSubmit}>
                <textarea
                    ref={inputRef}
                    rows={1}
                    value={input}
                    onChange={e => setInput(e.target.value)}
                    onKeyDown={handleKeyDown}
                    placeholder={agent ? `Message ${agent.name}...` : 'Loading agents...'}
                />
                <button
                    type="submit"
                    className="sendButton"
                    aria-label="Send"
                    disabled={loading || !agent || !input.trim()}
                >
                    <ArrowUp size={18} />
                </button>
            </form>
        </div>
    );
}