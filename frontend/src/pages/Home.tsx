import { useState } from 'react';
import { getChat } from '../api';

type ChatMessage = { role: 'user' | 'assistant'; text: string; image?: string | null };

export default function Home() {
    const [messages, setMessages] = useState<ChatMessage[]>([]);
    const [input, setInput] = useState('');
    const [loading, setLoading] = useState(false);

    async function handleSubmit(e: React.FormEvent) {
        e.preventDefault();
        const text = input.trim();
        if (!text || loading) return;
        const history = messages.filter(m => m.text).map(m => ({ role: m.role, content: m.text }));

        setMessages(prev => [...prev, { role: 'user', text }]);
        setInput('');
        setLoading(true);

        try {
            const reply = await getChat(text, history);
            setMessages(prev => [...prev, { role: 'assistant', text: reply.text, image: reply.image }]);
        } catch {
            setMessages(prev => [...prev, { role: 'assistant', text: 'Something went wrong.' }]);
        } finally {
            setLoading(false);
        }
    }

    return (
        <div className="chat">
            <div className="chatMessages">
                {messages.map((m, i) => (
                    <div key={i} className={`chatMessage ${m.role}`}>
                        {m.text}
                        {m.image && <img className="chatImage" src={`data:image/png;base64,${m.image}`} alt="Generated" />}
                    </div>
                ))}
                {loading && <div className="chatMessage assistant">Thinking...</div>}
            </div>
            <form className="chatForm" onSubmit={handleSubmit}>
                <input value={input} onChange={e => setInput(e.target.value)} placeholder="Message your agent..." />
                <button type="submit" disabled={loading}>Send</button>
            </form>
        </div>
    );
}