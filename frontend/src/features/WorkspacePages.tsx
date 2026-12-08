import { Archive, ArrowRight, Code2, FileCode, Folder, FolderTree, GitCommitHorizontal, Github, MessagesSquare, Package } from 'lucide-react';
import { useState } from 'react';
import { Link, useOutletContext, useSearchParams } from 'react-router';
import { ErrorNotice, Loading, Status } from '../components/WorkspaceUI';
import { ServiceHealth } from '../components/ServiceHealth';
import { explorerLink, snapshotPath, terminal } from '../lib/repositories';
import type { Job, OverviewData, Page, Repository, TreeEntry } from '../lib/repositories';
import { useResource } from '../lib/useResource';
import { ImportRepository } from './ImportRepository';
import type { RepositoryState } from './useRepositories';

const number = new Intl.NumberFormat();

export function Overview() {
  const workspace = useOutletContext<RepositoryState>();
  if (workspace.loading && !workspace.selected) return <div className="page"><Loading label="Loading workspace…" /></div>;
  return workspace.selected
    ? <RepositoryOverview key={workspace.selected._id} repo={workspace.selected} workspace={workspace} />
    : <ImportRepository />;
}

function RepositoryOverview({ repo, workspace }: { repo: Repository; workspace: RepositoryState }) {
  const [params] = useSearchParams();
  const base = snapshotPath(repo);
  const overview = useResource<OverviewData>(base && base + '/overview');
  const [retrying, setRetrying] = useState(false);
  const [error, setError] = useState('');
  const { job } = workspace;
  const stage = job?.stage ?? repo.latest_stage ?? (base ? 'ready' : null);
  const revision = overview.data?.provenance.revision ?? (job?.stage === 'ready' ? job.provenance?.revision : undefined);
  const navigation = new URLSearchParams({ repo: repo._id });
  const conversation = params.get('conversation');
  if (conversation) navigation.set('conversation', conversation);
  if (params.get('repo') === repo._id) {
    for (const key of ['snapshot', 'file', 'path', 'parent', 'start', 'end']) {
      const value = params.get(key);
      if (value) navigation.set(key, value);
    }
  }

  async function retry() {
    if (!job) return;
    setRetrying(true);
    setError('');
    try { await workspace.submit(`/jobs/${job._id}/retry`); }
    catch (failure) { setError((failure as Error).message); }
    finally { setRetrying(false); }
  }

  return <div className="page overview-page">
    <header className="page-heading repo-heading">
      <div className="repo-title">
        <span className="repo-avatar">{repo.kind === 'github' ? <Github size={25} aria-hidden="true" /> : <Archive size={25} aria-hidden="true" />}</span>
        <div className="min-w-0">
          <p className="page-kicker">Repository overview</p>
          <h1>{repo.name}</h1>
          <div className="repo-meta">
            <Status stage={stage} />
            <span>{repo.kind === 'github' ? 'Public GitHub' : 'ZIP archive'}</span>
            {revision && <span className="revision" title={revision}><GitCommitHorizontal size={16} aria-hidden="true" /> <code>{revision.slice(0, 12)}</code></span>}
          </div>
        </div>
      </div>
      {base && <div className="heading-actions">
        <Link className="button secondary" to={`/explorer?${navigation}`}><FolderTree size={17} aria-hidden="true" /> Explorer</Link>
        <Link className="action" to={`/chat?${navigation}`}><MessagesSquare size={17} aria-hidden="true" /> Ask RepoLens</Link>
      </div>}
    </header>
    {workspace.error && <ErrorNotice retry={() => void workspace.load()}>{workspace.error}</ErrorNotice>}
    {job && job.stage !== 'ready' && <JobProgress job={job} retrying={retrying} retry={() => void retry()} />}
    {error && <ErrorNotice>{error}</ErrorNotice>}
    {overview.loading && <section className="surface"><Loading label="Loading snapshot statistics…" /></section>}
    {overview.error && <ErrorNotice retry={overview.retry}>{overview.error}</ErrorNotice>}
    {overview.data && repo.active_snapshot_id && <Statistics repo={repo} snapshot={repo.active_snapshot_id} data={overview.data} />}
    {!base && !job && !workspace.error && <section className="surface"><Loading label="Loading indexing status…" /></section>}
    <details className="service-disclosure"><summary>Service health</summary><ServiceHealth /></details>
  </div>;
}

function JobProgress({ job, retry, retrying }: { job: Job; retry: () => void; retrying: boolean }) {
  const skipped = Object.values(job.skipped).reduce((total, count) => total + count, 0);
  return <section className="surface job-panel" aria-label="Indexing progress">
    <span className="sr-only" role="status">{job.stage} · {job.completed} files processed</span>
    <div className="panel-heading"><div><h2>Indexing progress</h2>
      <p>{job.total === null ? 'Waiting for the source inventory.' : `${job.completed} of ${job.total} files processed`}</p></div>
      <Status stage={job.stage} /></div>
    {!terminal(job) && (job.total ? <progress aria-label="Files processed" max={job.total} value={job.completed} />
      : <progress aria-label="Indexing in progress" />)}
    <p className="muted job-counts">{number.format(Math.max(job.completed - skipped, 0))} indexed files <span>·</span> {number.format(job.chunks)} chunks <span>·</span> {number.format(skipped)} skipped</p>
    {skipped > 0 && <ul className="inline-list">{Object.entries(job.skipped).map(([reason, count]) =>
      <li key={reason}>{reason.replaceAll('_', ' ')} <strong>{count}</strong></li>)}</ul>}
    {job.error && <ErrorNotice>{job.error.message}</ErrorNotice>}
    {job.error && (job.source.kind === 'github' ? <button className="button secondary" type="button" disabled={retrying} onClick={retry}>
      {retrying ? 'Retrying…' : 'Retry GitHub import'}
    </button> : <Link className="button secondary" to="/import?method=zip">Upload ZIP again</Link>)}
  </section>;
}

function Statistics({ data, repo, snapshot }: { data: OverviewData; repo: Repository; snapshot: string }) {
  const stats = data.statistics;
  const root = useResource<Page<TreeEntry>>(`/repositories/${repo._id}/snapshots/${snapshot}/tree?limit=8`);
  const languages = Object.entries(stats.languages).sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
  const total = languages.reduce((sum, [, count]) => sum + count, 0);
  const colors = ['var(--chart-a)', 'var(--chart-b)', 'var(--chart-c)', 'var(--chart-d)', 'var(--chart-e)'];
  return <>
    <div className="metric-grid" aria-label="Snapshot statistics">
      {[
        ['Indexed files', number.format(stats.indexed_files), `of ${number.format(stats.discovered_files)} discovered`],
        ['Nonblank lines', number.format(stats.indexed_lines), 'Indexed source'],
        ['Functions', number.format(stats.functions), `${stats.classes} classes · ${stats.methods} methods`],
        ['Generated chunks', number.format(stats.chunks), `${(stats.duration_ms / 1000).toFixed(2)} s indexing time`],
      ].map(([label, value, detail]) => <div className="metric" key={label}><span>{label}</span><strong>{value}</strong><small>{detail}</small></div>)}
    </div>
    <div className="dashboard-grid">
      <section className="surface">
        <div className="panel-heading"><div><h2>Language distribution</h2><p>Share of indexed files</p></div><Code2 size={19} aria-hidden="true" /></div>
        {total > 0 ? <><div className="distribution" aria-hidden="true">{languages.map(([name, count], i) =>
          <span key={name} style={{ flex: count, background: colors[i % colors.length] }} />)}</div>
          <dl className="detail-list">{languages.map(([name, count], i) => <div key={name}><dt><i style={{ background: colors[i % colors.length] }} aria-hidden="true" />{name}</dt>
            <dd>{count} {count === 1 ? 'file' : 'files'} <small>{Math.round(count / total * 100)}%</small></dd></div>)}</dl></>
          : <p className="muted">No indexed languages in this snapshot.</p>}
      </section>
      <section className="surface">
        <div className="panel-heading"><div><h2>Repository structure</h2><p>Top-level indexed entries</p></div>
          <Link className="icon-button" aria-label="Open repository structure in Explorer" to={explorerLink(repo._id, snapshot)}><ArrowRight size={17} aria-hidden="true" /></Link></div>
        {root.loading && <Loading label="Loading root directory…" />}
        {root.error && <ErrorNotice retry={root.retry}>{root.error}</ErrorNotice>}
        <ul className="preview-tree">{root.data?.items.map((entry) => <li key={entry.path}><Link to={explorerLink(repo._id, snapshot,
          entry.kind === 'directory' ? { parent: entry.path } : { file: entry.file_id ?? '' })}>
          {entry.kind === 'directory' ? <Folder size={16} aria-hidden="true" /> : <FileCode size={16} aria-hidden="true" />}<span>{entry.name}</span>
        </Link></li>)}</ul>
        {root.data && !root.data.items.length && <p className="muted">No files indexed.</p>}
      </section>
      <section className="surface">
        <div className="panel-heading"><div><h2>API endpoints <span className="count">{stats.endpoint_count}</span></h2>
          <p>Statically detected routes</p></div><Code2 size={19} aria-hidden="true" /></div>
        {stats.endpoints.length ? <ul className="endpoint-list">{stats.endpoints.map((route, index) =>
          <li key={`${route.file}:${route.line}:${index}`}><Link to={explorerLink(repo._id, snapshot, {
            path: route.file, start: String(route.line), end: String(route.line),
          })}><span className="method-label">{route.method}</span><code>{route.path}</code>
            <small>{route.file}:{route.line}</small><ArrowRight size={15} aria-hidden="true" /></Link></li>)}</ul>
          : <p className="muted">No routes detected by static analysis.</p>}
      </section>
      <section className="surface">
        <div className="panel-heading"><div><h2>Dependencies <span className="count">{stats.dependency_count}</span></h2>
          <p>Declared in indexed manifests</p></div><Package size={18} aria-hidden="true" /></div>
        {stats.dependencies.length ? <ul className="inline-list dependency-list">{stats.dependencies.map((item) => <li key={item}><code>{item}</code></li>)}</ul>
          : <p className="muted">No supported dependency declarations found.</p>}
      </section>
      <section className="surface snapshot-details">
        <div className="panel-heading"><div><h2>Snapshot details</h2><p>Static findings from indexed source.</p></div>
          <GitCommitHorizontal size={20} aria-hidden="true" /></div>
        <dl className="detail-list">
          <div><dt>{data.provenance.kind === 'github' ? 'Commit' : 'Archive SHA-256'}</dt><dd><code>{data.provenance.revision}</code></dd></div>
          {data.provenance.resolved_ref && <div><dt>Reference</dt><dd>{data.provenance.resolved_ref}</dd></div>}
          {data.provenance.url && <div><dt>Source</dt><dd><code>{data.provenance.url}</code></dd></div>}
          <div><dt>Secret redactions</dt><dd>{stats.redactions}</dd></div>
          <div><dt>Skipped files</dt><dd>{Object.values(stats.skipped).reduce((sum, count) => sum + count, 0)}</dd></div>
          {Object.entries(stats.skipped).map(([reason, count]) =>
            <div key={reason}><dt>Skipped · {reason.replaceAll('_', ' ')}</dt><dd>{count}</dd></div>)}
        </dl>
      </section>
    </div>
  </>;
}
