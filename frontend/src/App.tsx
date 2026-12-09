import React, { useEffect, useState } from 'react';
import { BrowserRouter, Routes, Route } from 'react-router-dom';
import AppLayout from './layout/AppLayout';
import { getHealth } from './api';
import Home from './pages/Home';
import Agents from './pages/Agents';
import Training from './pages/Training';


export default function App() {
  const [status, setStatus] = useState('Checking API');
  useEffect(() => {
    const check = () => getHealth().then(() => setStatus('Backend connected')).catch(() => setStatus('Backend offline'));
    check();
    const timer = setInterval(check, 5000);
    return () => clearInterval(timer);
  }, []);

  return (
      <BrowserRouter>
          <Routes>
              <Route path="/" element={<AppLayout />}>
                <Route index element={<Home />} />
                <Route path='agents' element={<Agents />} />
                <Route path='training' element={<Training />} />
              </Route>
          </Routes>
      </BrowserRouter>
  );
}
