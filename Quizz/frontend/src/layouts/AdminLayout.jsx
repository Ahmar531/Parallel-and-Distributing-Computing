import { useState } from 'react';
import { NavLink, Outlet, useLocation, useNavigate } from 'react-router-dom';
import { Activity, Award, BarChart3, BookOpen, ClipboardList, LogOut, Menu, Moon, ShieldAlert, Sun, Users, X } from 'lucide-react';
import NotificationBell from '../components/NotificationBell';
import { useAuth } from '../context/AuthContext';
import { useTheme } from '../context/ThemeContext';

const links = [
  ['/admin/dashboard', 'Overview', BookOpen],
  ['/admin/students', 'Students', Users],
  ['/admin/quizzes', 'Quizzes', ClipboardList],
  ['/admin/monitoring', 'Live monitor', Activity],
  ['/admin/reapprovals', 'Reapprovals', ShieldAlert],
  ['/admin/warnings', 'Warnings', ShieldAlert],
  ['/admin/results', 'Results', Award],
  ['/admin/analytics', 'Analytics', BarChart3],
];

export default function AdminLayout() {
  const { user, logout } = useAuth();
  const { theme, toggleTheme } = useTheme();
  const navigate = useNavigate();
  const { pathname } = useLocation();
  const [open, setOpen] = useState(false);
  const title = links.find(([path]) => pathname.startsWith(path))?.[1] || 'Workspace';
  const signOut = async () => { await logout(); navigate('/login', { replace: true }); };
  const sidebar = (
    <>
      <div className="workspace-brand">
        <span className="brand-mark"><BookOpen size={21} /></span>
        <div><strong>QuizzHub</strong><small>ADMIN WORKSPACE</small></div>
        <button className="ml-auto lg:hidden" onClick={() => setOpen(false)} aria-label="Close menu"><X size={20}/></button>
      </div>
      <div className="nav-caption">WORKSPACE</div>
      <nav className="workspace-nav">
        {links.map(([path, label, Icon]) => <NavLink key={path} to={path} onClick={() => setOpen(false)}><Icon size={18}/><span>{label}</span></NavLink>)}
      </nav>
      <div className="workspace-bottom"><button onClick={signOut}><LogOut size={17}/> Sign out</button></div>
    </>
  );
  return (
    <div className="workspace-shell">
      <aside className="workspace-sidebar">{sidebar}</aside>
      {open && <div className="fixed inset-0 z-50 bg-slate-950/50 lg:hidden" onClick={() => setOpen(false)}>
        <aside className="workspace-sidebar mobile-sidebar" onClick={e => e.stopPropagation()}>{sidebar}</aside>
      </div>}
      <div className="workspace-main">
        <header className="workspace-header">
          <button className="lg:hidden" onClick={() => setOpen(true)} aria-label="Open menu"><Menu size={21}/></button>
          <div className="workspace-breadcrumb"><span>Workspace</span><b>/</b><strong>{title}</strong></div>
          <div className="workspace-actions">
            <button className="theme-button" onClick={toggleTheme} aria-label="Toggle theme">{theme === 'dark' ? <Sun size={18}/> : <Moon size={18}/>}</button>
            <NotificationBell variant="admin" />
            <div className="profile-chip"><span>{user?.full_name?.slice(0,2).toUpperCase() || 'AD'}</span><div><strong>{user?.full_name || 'Administrator'}</strong><small>Administrator</small></div></div>
          </div>
        </header>
        <main className="workspace-content"><Outlet /></main>
      </div>
    </div>
  );
}
