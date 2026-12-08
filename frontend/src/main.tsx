import { StrictMode, Suspense, lazy } from 'react';
import { createRoot } from 'react-dom/client';
import { BrowserRouter, Link, Route, Routes } from 'react-router';
import { AppShell } from './components/AppShell';
import { Overview } from './features/WorkspacePages';
import { ImportRepository } from './features/ImportRepository';
import './styles.css';

const Chat = lazy(() => import('./features/Chat').then((module) => ({ default: module.Chat })));
const Explorer = lazy(() => import('./features/Explorer').then((module) => ({ default: module.Explorer })));

const container = document.getElementById('root');
if (!container) throw new Error('Root element is missing');

createRoot(container).render(
  <StrictMode>
    <BrowserRouter>
      <Routes>
        <Route element={<AppShell />}>
          <Route index element={<Overview />} />
          <Route path="import" element={<ImportRepository />} />
          <Route path="chat" element={<Suspense fallback={<p role="status">Loading chat…</p>}><Chat /></Suspense>} />
          <Route path="explorer" element={<Suspense fallback={<p role="status">Loading Explorer…</p>}><Explorer /></Suspense>} />
          <Route path="*" element={<><h1>Page not found</h1><Link to="/">Return to overview</Link></>} />
        </Route>
      </Routes>
    </BrowserRouter>
  </StrictMode>,
);
