import { ChevronDown, ChevronRight, FileCode, FileJson, FileText, Folder, FolderOpen, Search } from 'lucide-react';
import { useCallback, useEffect, useState } from 'react';
import { useOutletContext, useSearchParams } from 'react-router';
import { ErrorNotice, Loading } from '../components/WorkspaceUI';
import { snapshotPath } from '../lib/repositories';
import type { Page, TreeEntry } from '../lib/repositories';
import { useResource } from '../lib/useResource';
import { readSelection, SourcePane } from './SourcePane';
import type { RepositoryState } from './useRepositories';

export function Explorer() {
  const { selected } = useOutletContext<RepositoryState>();
  const [params, setParams] = useSearchParams();
  const repo = params.get('repo');
  const snapshot = params.get('snapshot');
  const base = repo && snapshot && /^[a-f0-9]{32}$/.test(repo) && /^[a-f0-9]{32}$/.test(snapshot)
    ? `/repositories/${repo}/snapshots/${snapshot}` : selected && snapshotPath(selected);
  const selection = readSelection(params);
  const [sourcePath, setSourcePath] = useState('');
  const effectiveParent = params.get('parent') || (selection.path || sourcePath).split('/').slice(0, -1).join('/');
  const setRange = (start: number, end: number) => setParams((current) => {
    const next = new URLSearchParams(current);
    next.set('start', String(start));
    next.set('end', String(end));
    return next;
  });
  const onSource = useCallback((path: string) => setSourcePath(path), []);

  return <div className="page explorer-page">
    <header className="page-heading"><div><p className="page-kicker">Repository workspace</p><h1>Source explorer</h1>
      <p>Browse indexed files and inspect the exact lines behind an answer.</p></div></header>
    {base ? <div className="explorer-grid">
      <FileTree key={base} base={base} reveal={effectiveParent} selected={selection.file || selection.path}
        onFile={(entry) => {
          setSourcePath(entry.path);
          setParams((current) => {
            const next = new URLSearchParams(current);
            if (selected && !next.get('repo')) next.set('repo', selected._id);
            if (selected?.active_snapshot_id && !next.get('snapshot')) next.set('snapshot', selected.active_snapshot_id);
            next.set('file', entry.file_id ?? '');
            next.set('parent', entry.path.split('/').slice(0, -1).join('/'));
            for (const key of ['path', 'start', 'end', 'peek']) next.delete(key);
            return next;
          });
        }} />
      <SourcePane base={base} selection={selection} onNavigate={setRange} onSource={onSource} />
    </div> : <div className="surface empty-state"><FolderOpen size={25} aria-hidden="true" />
      <h2>No indexed snapshot selected</h2><p>Choose a ready repository to browse its files.</p></div>}
  </div>;
}

function FileTree({ base, reveal, selected, onFile }: {
  base: string; reveal: string; selected?: string; onFile: (entry: TreeEntry) => void;
}) {
  const [input, setInput] = useState('');
  const [query, setQuery] = useState('');
  useEffect(() => {
    const timer = window.setTimeout(() => setQuery(input.trim()), 180);
    return () => window.clearTimeout(timer);
  }, [input]);
  return <aside className="surface file-tree" aria-label="Indexed files">
    <div className="tree-header">
      <h2>Files</h2>
      <label className="search-field"><Search size={16} aria-hidden="true" />
        <input aria-label="Find indexed files" placeholder="Find a file…" value={input} maxLength={120}
          onChange={(event) => setInput(event.target.value)} />
      </label>
    </div>
    <Directory key={query} base={base} parent="" reveal={reveal} query={query}
      selected={selected} onFile={onFile} />
  </aside>;
}

function Directory({ base, parent, reveal, query, selected, onFile }: {
  base: string; parent: string; reveal: string; query: string;
  selected?: string; onFile: (entry: TreeEntry) => void;
}) {
  const [offset, setOffset] = useState(0);
  const params = new URLSearchParams({ parent, offset: String(offset) });
  if (query) params.set('q', query);
  const data = useResource<Page<TreeEntry>>(`${base}/tree?${params}`);
  if (data.loading) return <Loading label={query ? 'Searching files…' : 'Loading files…'} />;
  if (data.error) return <ErrorNotice retry={data.retry}>{data.error}</ErrorNotice>;
  return <>
    {data.data?.items.length === 0 && <p className="tree-empty muted">{query ? 'No matching files.' : 'This directory is empty.'}</p>}
    <ul className="directory-entries">
      {data.data?.items.map((entry) => <TreeRow key={entry.path} {...{ base, entry, reveal, query, selected, onFile }} />)}
    </ul>
    {(offset > 0 || data.data?.next_offset != null) && <div className="tree-pager">
      {offset > 0 && <button type="button" className="text-link" onClick={() => setOffset(Math.max(0, offset - 100))}>Previous</button>}
      {data.data?.next_offset != null && <button type="button" className="text-link" onClick={() => setOffset(data.data?.next_offset ?? 0)}>Next</button>}
    </div>}
  </>;
}

function TreeRow({ base, entry, reveal, query, selected, onFile }: {
  base: string; entry: TreeEntry; reveal: string; query: string; selected?: string; onFile: (entry: TreeEntry) => void;
}) {
  const [override, setOverride] = useState<boolean>();
  const expanded = override ?? (reveal === entry.path || reveal.startsWith(entry.path + '/'));
  if (entry.kind === 'directory') return <li>
    <button type="button" className="tree-entry" aria-expanded={expanded} onClick={() => setOverride(!expanded)}>
      {expanded ? <ChevronDown size={14} aria-hidden="true" /> : <ChevronRight size={14} aria-hidden="true" />}
      {expanded ? <FolderOpen size={17} aria-hidden="true" /> : <Folder size={17} aria-hidden="true" />}
      <span>{entry.name}</span>
    </button>
    {expanded && <div className="nested-tree"><Directory base={base} parent={entry.path} reveal={reveal} query="" selected={selected} onFile={onFile} /></div>}
  </li>;
  const Icon = /\.json$/i.test(entry.name) ? FileJson : /\.(md|txt)$/i.test(entry.name) ? FileText : FileCode;
  return <li><button type="button" className="tree-entry tree-file" aria-pressed={entry.file_id === selected || entry.path === selected}
    onClick={() => onFile(entry)} title={entry.path}>
    <Icon size={17} aria-hidden="true" /><span>{query ? entry.path : entry.name}</span>
  </button></li>;
}
