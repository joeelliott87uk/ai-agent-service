import { Outlet, NavLink } from 'react-router-dom';
import logo from '../assets/logo.svg';
import Header from '../components/Header';


export default function AppLayout() {

    return(
    <>
        <div className="wrapperMain">
            <aside className="mainSidebar">
                <div className="logo">
                    <NavLink to="/" ><img src={logo} alt="AI Agent Service" className="logo" /></NavLink>
                </div>
                <nav className="mainNav">
                    <ul>
                        <li><NavLink to="/" end>Home</NavLink></li>
                        <li><NavLink to="/agents" >Agents</NavLink></li>
                        <li><NavLink to="/" >Training</NavLink></li>
                        <li><NavLink to="/" ></NavLink></li>
                    </ul>
                </nav>
            </aside>
            <div className='mainWorkspace'>
                <Header />
                <main className="mainContent">
                    <Outlet />
                </main>
            </div>
        </div>
     </>   
    ); 
}