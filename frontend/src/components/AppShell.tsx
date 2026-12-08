import { ChevronDown, CodeXml, FolderTree, LayoutGrid, Menu, MessagesSquare, Moon, PanelLeftClose, PanelLeftOpen, Plus, Sun, X } from 'lucide-react';
import { useEffect, useLayoutEffect, useRef } from 'react';
import { Link, NavLink, Outlet, useLocation } from 'react-router';
import { useRepositories } from '../features/useRepositories';
import { useWorkspaceUI } from '../stores/workspace';
import { Status } from './WorkspaceUI';

const navigation = [
  { to: '/', label: 'Overview', Icon: LayoutGrid },
  { to: '/chat', label: 'Chat', Icon: MessagesSquare },
  { to: '/explorer', label: 'Explorer', Icon: FolderTree },
];

export function AppShell() {
  const workspace = useRepositories();
  const location = useLocation();
  const navigationOpen = useWorkspaceUI((state) => state.navigationOpen);
  const setNavigationOpen = useWorkspaceUI((state) => state.setNavigationOpen);
  const collapsed = useWorkspaceUI((state) => state.railCollapsed);
  const toggleRail = useWorkspaceUI((state) => state.toggleRail);
  const theme = useWorkspaceUI((state) => state.theme);
  const toggleTheme = useWorkspaceUI((state) => state.toggleTheme);
  const current = navigation.find((item) => item.to === location.pathname)?.label ?? 'Import repository';
  const stage = workspace.job?.stage ?? workspace.selected?.latest_stage ?? (workspace.selected?.active_snapshot_id ? 'ready' : null);
  const main = useRef<HTMLElement>(null);
  const previousPath = useRef(location.pathname);

  useLayoutEffect(() => { document.documentElement.dataset.theme = theme; }, [theme]);
  useEffect(() => {
    if (previousPath.current === location.pathname) return;
    previousPath.current = location.pathname;
    main.current?.focus({ preventScroll: true });
    window.scrollTo(0, 0);
  }, [location.pathname]);
  useEffect(() => {
    if (!navigationOpen) return;
    const close = (event: KeyboardEvent) => { if (event.key === 'Escape') setNavigationOpen(false); };
    window.addEventListener('keydown', close);
    return () => window.removeEventListener('keydown', close);
  }, [navigationOpen, setNavigationOpen]);

  return (
    <div className="app-shell" data-collapsed={collapsed}>
      <a className="skip-link" href="#content">Skip to content</a>
      <header className="brand-bar">
        <div className="brand-zone">
          <button type="button" className="icon-button mobile-toggle" aria-label="Toggle workspace navigation"
            aria-controls="workspace-sidebar" aria-expanded={navigationOpen} onClick={() => setNavigationOpen(!navigationOpen)}>
            {navigationOpen ? <X size={19} aria-hidden="true" /> : <Menu size={19} aria-hidden="true" />}
          </button>
          <Link to={{ pathname: '/', search: location.search }} className="brand" onClick={() => setNavigationOpen(false)}>
            <span className="brand-icon"><CodeXml size={19} aria-hidden="true" /></span>RepoLens
          </Link>
        </div>
        <div className="toolbar-context">
          <button type="button" className="icon-button desktop-toggle" title={collapsed ? 'Expand navigation' : 'Collapse navigation'}
            aria-label={collapsed ? 'Expand navigation' : 'Collapse navigation'} aria-controls="workspace-sidebar"
            aria-expanded={!collapsed} onClick={toggleRail}>
            {collapsed ? <PanelLeftOpen size={17} aria-hidden="true" /> : <PanelLeftClose size={17} aria-hidden="true" />}
          </button>
          <div className="toolbar-crumb">
            <span className="toolbar-repo">{workspace.selected?.name ?? 'Workspace'}</span>
            <span aria-hidden="true" className="crumb-separator">/</span><span className="toolbar-page">{current}</span>
          </div>
        </div>
        <div className="toolbar-actions">
          {workspace.selected && <span className="toolbar-status"><Status stage={stage} /></span>}
          <button type="button" className="icon-button" title={`Switch to ${theme === 'dark' ? 'light' : 'dark'} theme`}
            aria-label={`Switch to ${theme === 'dark' ? 'light' : 'dark'} theme`} onClick={toggleTheme}>
            {theme === 'dark' ? <Sun size={18} aria-hidden="true" /> : <Moon size={18} aria-hidden="true" />}
          </button>
        </div>
      </header>
      <aside className="sidebar" id="workspace-sidebar" aria-label="Repository navigation" data-open={navigationOpen}>
        <div className="repository-context rail-detail">
          <label className="section-label" htmlFor="repository-select">Repository</label>
          <div className="repository-select-wrap">
            <select id="repository-select" value={workspace.selected?._id ?? ''} disabled={!workspace.repositories.length}
              onChange={(event) => { workspace.select(event.target.value); setNavigationOpen(false); }}>
              {!workspace.repositories.length && <option value="">No repositories</option>}
              {workspace.repositories.map((repo) => <option key={repo._id} value={repo._id}>{repo.name}</option>)}
            </select>
            <ChevronDown size={15} aria-hidden="true" />
          </div>
          {workspace.nextOffset !== null && <button type="button" className="text-link" onClick={() => void workspace.loadMore()}>More repositories</button>}
        </div>
        <p className="section-label rail-detail navigation-label">Workspace</p>
        <nav className="workspace-nav" aria-label="Workspace">
          {navigation.map(({ to, label, Icon }) => (
            <NavLink key={to} title={label} aria-label={label} to={{ pathname: to, search: location.search }} end onClick={() => setNavigationOpen(false)}>
              <Icon size={17} aria-hidden="true" /> <span className="rail-detail">{label}</span>
            </NavLink>
          ))}
          <NavLink title="Import repository" aria-label="Import repository" className="import-nav"
            to={{ pathname: '/import', search: location.search }} onClick={() => setNavigationOpen(false)}>
            <Plus size={18} aria-hidden="true" /><span className="rail-detail">Import repository</span>
          </NavLink>
        </nav>
      </aside>
      <main id="content" className="main-content" tabIndex={-1} ref={main}><Outlet context={workspace} /></main>
    </div>
  );
}
