import { useLocation } from 'react-router-dom';
import { PanelLeftClose, PanelLeftOpen } from 'lucide-react';

const titles: Record<string, string> = {
    '/': 'Home',
    '/agents': 'Agents',
    '/training': 'Training',
};

export default function Header({ collapsed, onToggleSidebar }: { collapsed: boolean; onToggleSidebar: () => void }) {
    const { pathname } = useLocation();

    return(
        <header>
            <div className='headerLeft'>
                <button
                    className="sidebarCollapse"
                    onClick={onToggleSidebar}
                    aria-label={collapsed ? 'Expand sidebar' : 'Collapse sidebar'}
                    title={collapsed ? 'Expand sidebar' : 'Collapse sidebar'}
                >
                    {collapsed ? <PanelLeftOpen size={18} /> : <PanelLeftClose size={18} />}
                </button>
                <p className="breadcrumb">{titles[pathname] ?? ''}</p>
            </div>
            <div className='headerRight'>
                <button className="notifications">Notifications</button>
                <button className="profile">Profile</button>
            </div>
        </header>
    );
}