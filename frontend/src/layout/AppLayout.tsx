import { useState } from 'react';
import { Outlet, NavLink } from 'react-router-dom';
import { Home, Bot, GraduationCap } from 'lucide-react';
import logo from '../assets/logo.svg';
import Header from '../components/Header';

export default function AppLayout() {
    const [collapsed, setCollapsed] = useState(false);

    return(
        <div className="wrapperMain">
            <aside className={`mainSidebar ${collapsed ? 'collapsed' : ''}`}>
                <div className="logo">
                    <NavLink to="/"><img src={logo} alt="AI Agent Service" className="logo" /></NavLink>
                </div>
                <nav className="mainNav">
                    <ul>
                        <li><NavLink to="/" end><Home size={18} /><span>Home</span></NavLink></li>
                        <li><NavLink to="/agents"><Bot size={18} /><span>Agents</span></NavLink></li>
                        <li><NavLink to="/training"><GraduationCap size={18} /><span>Training</span></NavLink></li>
                    </ul>
                </nav>
            </aside>
            <div className="mainWorkspace">
                <Header collapsed={collapsed} onToggleSidebar={() => setCollapsed(c => !c)} />
                <main className="mainContent">
                    <Outlet />
                </main>
            </div>
        </div>
    );
}