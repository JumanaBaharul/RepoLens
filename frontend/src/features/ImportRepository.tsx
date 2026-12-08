import { Archive, ArrowDownToLine, ArrowRight, GitBranch, Github, Plus, UploadCloud, X } from 'lucide-react';
import { useRef, useState } from 'react';
import type { FormEvent } from 'react';
import { Link, useNavigate, useOutletContext, useSearchParams } from 'react-router';
import { ErrorNotice, Loading, Status } from '../components/WorkspaceUI';
import { useResource } from '../lib/useResource';
import type { RepositoryState } from './useRepositories';

const mib = 1024 ** 2;

function fileSize(bytes: number) {
  return bytes < mib ? `${Math.max(1, Math.ceil(bytes / 1024))} KiB` : `${(bytes / mib).toFixed(1).replace(/\.0$/, '')} MiB`;
}

export function ImportRepository() {
  const workspace = useOutletContext<RepositoryState>();
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const limits = useResource<{ archive_max_bytes: number }>('/repositories/import-limits');
  const limit = limits.data?.archive_max_bytes;
  const input = useRef<HTMLInputElement>(null);
  const [method, setMethod] = useState<'github' | 'zip'>(params.get('method') === 'zip' ? 'zip' : 'github');
  const [archive, setArchive] = useState<File>();
  const [dragging, setDragging] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  function choose(file?: File) {
    setError('');
    if (!file) return;
    if (!file.name.toLowerCase().endsWith('.zip') || file.size < 4 || (limit !== undefined && file.size > limit)) {
      setArchive(undefined);
      if (input.current) input.current.value = '';
      setError(limit !== undefined && file.size > limit
        ? `Choose an archive up to ${fileSize(limit)}.` : 'Choose a valid .zip archive.');
      return;
    }
    setArchive(file);
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    setError('');
    const form = new FormData(event.currentTarget);
    try {
      let repo;
      if (method === 'github') {
        const url = String(form.get('url') ?? '').trim();
        if (!/^https:\/\/github\.com\/[\w.-]+\/[\w.-]+\/?$/i.test(url)) {
          throw new Error('Enter a public GitHub repository URL in the form https://github.com/owner/repo.');
        }
        const ref = String(form.get('ref') ?? '').trim();
        repo = await workspace.submit('/repositories/github', JSON.stringify({ url, ref: ref || null }));
      } else {
        if (!archive) throw new Error('Choose or drop a ZIP archive.');
        const bytes = new Uint8Array(await archive.slice(0, 4).arrayBuffer());
        if (bytes[0] !== 80 || bytes[1] !== 75
            || !((bytes[2] === 3 && bytes[3] === 4) || (bytes[2] === 5 && bytes[3] === 6))) {
          throw new Error('This file does not contain a recognized ZIP header.');
        }
        const upload = new FormData();
        upload.set('file', archive);
        repo = await workspace.submit('/repositories/zip', upload);
      }
      void navigate({ pathname: '/', search: new URLSearchParams({ repo: repo._id }).toString() });
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="page import-page">
      <header className="import-intro">
        <span className="page-kicker"><GitBranch size={16} aria-hidden="true" /> Codebase intelligence</span>
        <h1>Understand any codebase, intelligently.</h1>
        <p>Import a repository to map its structure, ask implementation questions, and trace answers back to source.</p>
      </header>
      <div className="import-layout">
        <section className="surface import-card" aria-labelledby="import-heading">
          <div className="panel-heading"><div><h2 id="import-heading">Import repository</h2><p>Choose a source to start indexing.</p></div>
            <span className="panel-icon"><Plus size={19} aria-hidden="true" /></span></div>
          <div className="segmented" role="group" aria-label="Repository source">
            <button type="button" aria-pressed={method === 'github'} disabled={busy} onClick={() => { setMethod('github'); setError(''); }}>
              <Github size={17} aria-hidden="true" /> GitHub
            </button>
            <button type="button" aria-pressed={method === 'zip'} disabled={busy} onClick={() => { setMethod('zip'); setError(''); }}>
              <Archive size={17} aria-hidden="true" /> ZIP archive
            </button>
          </div>
          <form className="import-form" onSubmit={(event) => void submit(event)}>
            {method === 'github' ? <>
              <label htmlFor="github-url">Public GitHub URL</label>
              <input id="github-url" name="url" type="url" autoComplete="url" placeholder="https://github.com/owner/repo" required />
              <label htmlFor="github-ref">Branch, tag, or commit <span className="muted">Optional</span></label>
              <input id="github-ref" name="ref" placeholder="Uses the default branch" maxLength={200} />
            </> : <>
              <input ref={input} aria-label="Local ZIP" id="local-zip" className="sr-only" name="file" type="file"
                accept=".zip,application/zip" tabIndex={-1} onChange={(event) => choose(event.target.files?.[0])} />
              <button className="drop-zone" data-dragging={dragging} type="button" disabled={busy}
                onClick={() => input.current?.click()}
                onDragOver={(event) => { event.preventDefault(); setDragging(true); }}
                onDragLeave={() => setDragging(false)}
                onDrop={(event) => {
                  event.preventDefault();
                  setDragging(false);
                  if (busy) return;
                  if (event.dataTransfer.files.length !== 1) { setError('Drop one ZIP archive.'); return; }
                  choose(event.dataTransfer.files[0]);
                }}>
                <UploadCloud size={24} aria-hidden="true" />
                <strong>Drop a ZIP here, or browse</strong>
                <span>One .zip archive{limit ? ` · up to ${fileSize(limit)}` : ''}</span>
              </button>
              {archive && <div className="selected-archive"><Archive size={16} aria-hidden="true" />
                <span><strong>{archive.name}</strong><small>{fileSize(archive.size)}</small></span>
                <button type="button" className="icon-button" aria-label="Remove selected archive" disabled={busy} onClick={() => {
                  setArchive(undefined);
                  if (input.current) input.current.value = '';
                }}><X size={16} aria-hidden="true" /></button>
              </div>}
            </>}
            <button className="action" type="submit" disabled={busy || (method === 'zip' && !archive)}>
              {busy ? 'Submitting import…' : method === 'github' ? 'Import from GitHub' : 'Upload ZIP'}
              <ArrowRight size={16} aria-hidden="true" />
            </button>
            {busy && <span className="sr-only" role="status">Submitting import</span>}
            {error && <ErrorNotice>{error}</ErrorNotice>}
          </form>
          <p className="import-note">Chat sends selected source excerpts to the configured Groq service.</p>
        </section>
        <section className="surface recent-card" aria-labelledby="recent-heading">
          <div className="panel-heading"><div><h2 id="recent-heading">Recent repositories</h2><p>Continue with a workspace you’ve indexed.</p></div>
            <span className="panel-icon"><GitBranch size={18} aria-hidden="true" /></span></div>
          {workspace.loading && <Loading label="Loading repositories…" />}
          {workspace.error && <ErrorNotice retry={() => void workspace.load()}>{workspace.error}</ErrorNotice>}
          {!workspace.loading && !workspace.error && !workspace.repositories.length &&
            <div className="empty-state"><ArrowDownToLine size={24} aria-hidden="true" />
              <h3>Your first repository starts here</h3><p>Import a public project or upload your source archive. Once indexing finishes, open Overview, Chat, or Explorer.</p></div>}
          <ul className="recent-list">{workspace.repositories.map((repo) => <li key={repo._id}>
            <Link to={`/?${new URLSearchParams({ repo: repo._id })}`}>
              <span className="recent-icon">{repo.kind === 'github' ? <Github size={18} aria-hidden="true" /> : <Archive size={18} aria-hidden="true" />}</span>
              <span className="recent-name"><strong>{repo.name}</strong><small>{repo.kind === 'github' ? 'Public GitHub' : 'ZIP archive'}
                {repo.created_at && ` · ${new Date(repo.created_at).toLocaleDateString()}`}</small></span>
              <Status stage={repo.latest_stage ?? (repo.active_snapshot_id ? 'ready' : null)} />
            </Link>
          </li>)}</ul>
          {workspace.nextOffset !== null && <button className="text-link" type="button" onClick={() => void workspace.loadMore()}>Show more repositories</button>}
        </section>
      </div>
    </div>
  );
}
