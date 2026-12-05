

export default function Header() {
    
    
    
    return(
        <header>
            <div className='headerLeft'>
                <button className="sidebarCollapse">Collapse</button>
                <p className="breadcrumb">Where You Are</p>
            </div>
            <div className='headerRight'>
                <button className="notifications">Notifications</button>
                <button className="profile">Profile</button>
            </div>
        </header>
    );
}