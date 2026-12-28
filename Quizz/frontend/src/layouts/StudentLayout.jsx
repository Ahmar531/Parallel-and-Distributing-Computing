import { Link, Outlet, useNavigate } from 'react-router-dom';
import { BookOpen, LogOut, Moon, Sun } from 'lucide-react';
import NotificationBell from '../components/NotificationBell';
import { useAuth } from '../context/AuthContext';
import { useTheme } from '../context/ThemeContext';

export default function StudentLayout() {
  const { user, logout } = useAuth();
  const { theme, toggleTheme } = useTheme();
  const navigate = useNavigate();
  const signOut = async () => { await logout(); navigate('/login', { replace: true }); };
  return (
    <div className="student-shell min-h-screen">
      <header className="student-header">
        <div className="mx-auto flex max-w-6xl items-center justify-between gap-3 px-4 py-4 sm:px-6">
          <Link to="/student/dashboard" className="flex items-center gap-3">
            <span className="brand-mark"><BookOpen size={21}/></span>
            <span><strong className="block text-lg font-extrabold tracking-tight">QuizzHub</strong><small className="block text-xs opacity-70">Student workspace</small></span>
          </Link>
          <div className="flex items-center gap-2 sm:gap-4">
            <span className="hidden text-sm font-semibold sm:block">{user?.full_name}</span>
            <NotificationBell variant="student"/>
            <button className="theme-button" onClick={toggleTheme} aria-label="Toggle theme">{theme === 'dark' ? <Sun size={18}/> : <Moon size={18}/>}</button>
            <button className="student-signout" onClick={signOut} aria-label="Sign out"><LogOut size={17}/><span className="hidden sm:inline">Sign out</span></button>
          </div>
        </div>
      </header>
      <main className="mx-auto max-w-6xl px-4 py-7 sm:px-6 lg:py-10"><Outlet/></main>
    </div>
  );
}
