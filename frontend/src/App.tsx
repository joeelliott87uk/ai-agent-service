import React, { useEffect, useState } from 'react';
import { getHealth } from './api';

export default function App() {
  const [status, setStatus] = useState('Checking API');
  useEffect(() => {
    const check = () => getHealth().then(() => setStatus('Backend connected')).catch(() => setStatus('Backend offline'));
    check();
    const timer = setInterval(check, 5000);
    return () => clearInterval(timer);
  }, []);
  return <><header><strong>AI Agent Service</strong><span>{status}</span></header><main><p className="eyebrow">RESEARCH WORKSPACE / V0.1</p><h1>Agent engineering laboratory</h1><p>Build, observe and evaluate reliable conversational agents.</p><section><h2>Runtime foundation</h2><p>Project scaffold. Agent execution, voice and evaluations are not yet implemented.</p></section></main></>;
}
