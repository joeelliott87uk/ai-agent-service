import logo from '../assets/logo.svg';


export default function Header() {
    
    
    
    return(
        <header>
            <div className="header-inner">
                <img src={logo} alt="AI Agent Service" className="logo" />
                <nav>
                    <ul>
                        <li><a href="">Home</a></li>
                        <li><a href="">Agents</a></li>
                    </ul>
                </nav>
            </div>
        </header>
    );
}