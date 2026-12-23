import { BrowserRouter, Routes, Route } from 'react-router-dom';
import AppLayout from './layout/AppLayout';
import Home from './pages/Home';
import Agents from './pages/Agents';
import Code from './pages/Code';


export default function App() {
    return (
        <BrowserRouter>
            <Routes>
                <Route path="/" element={<AppLayout />}>
                    <Route index element={<Home />} />
                    <Route path='agents' element={<Agents />} />
                    <Route path='code' element={<Code />} />
                    <Route path='code/:projectId' element={<Code />} />
                </Route>
            </Routes>
        </BrowserRouter>
    );
}