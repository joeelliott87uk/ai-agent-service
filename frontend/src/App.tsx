import React, { useEffect, useState } from 'react';
import { getHealth } from './api';
import Header from './components/Header';

export default function App() {
  const [status, setStatus] = useState('Checking API');
  useEffect(() => {
    const check = () => getHealth().then(() => setStatus('Backend connected')).catch(() => setStatus('Backend offline'));
    check();
    const timer = setInterval(check, 5000);
    return () => clearInterval(timer);
  }, []);
  return <>
    <Header />
  </>;
}
