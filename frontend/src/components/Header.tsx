import { useLocation } from 'react-router-dom';
import { PanelLeftClose, PanelLeftOpen } from 'lucide-react';
import { useAuth } from '../auth/AuthGate';

const titles: Record<string, string> = {
    '/': 'Home',
    '/agents': 'Agents',
    '/code': 'Code',
};

export default function Header({ collapsed, onToggleSidebar }: { collapsed: boolean; onToggleSidebar: () => void }) {
    const { pathname } = useLocation();
    const { user, signOut } = useAuth();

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
                <p className="breadcrumb">{titles[pathname] ?? titles[`/${pathname.split('/')[1]}`] ?? ''}</p>
            </div>
            <div className='headerRight'>
                <button className="notifications">Notifications</button>
                <button className="profile" onClick={user ? signOut : undefined} title={user ? `Signed in as ${user}` : undefined}>{user ? 'Sign out' : 'Profile'}</button>
            </div>
        </header>
    );
}