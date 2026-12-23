import { useState } from 'react';
import { Outlet, NavLink, useMatch } from 'react-router-dom';
import { Home, Bot, SquareTerminal } from 'lucide-react';
import logo from '../assets/logo.svg';
import Header from '../components/Header';

export default function AppLayout() {
    const [collapsed, setCollapsed] = useState(false);
    const inProject = useMatch('/code/:projectId');

    // A project in Code takes the whole window, and has its own ways back to the pages
    if (inProject) return <div className="wrapperMain"><Outlet /></div>;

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
                        <li><NavLink to="/code"><SquareTerminal size={18} /><span>Code</span></NavLink></li>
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