import { Compartment, EditorState } from '@codemirror/state';
import type { Extension } from '@codemirror/state';
import { HighlightStyle, syntaxHighlighting } from '@codemirror/language';
import { Decoration, EditorView, lineNumbers } from '@codemirror/view';
import { tags } from '@lezer/highlight';
import { ChevronRight, FileCode, Focus } from 'lucide-react';
import { useEffect, useRef } from 'react';
import { CopyButton, ErrorNotice, Loading } from '../components/WorkspaceUI';
import type { SourceFile } from '../lib/repositories';
import { useResource } from '../lib/useResource';
import { useWorkspaceUI } from '../stores/workspace';

export type SourceSelection = { file?: string; path?: string; start: number; end: number };

const highlighting = HighlightStyle.define([
  { tag: [tags.keyword, tags.operatorKeyword, tags.modifier], color: 'var(--accent)' },
  { tag: [tags.string, tags.regexp], color: 'var(--success)' },
  { tag: [tags.number, tags.bool, tags.null], color: 'var(--warning)' },
  { tag: tags.comment, color: 'var(--muted)', fontStyle: 'italic' },
  { tag: [tags.function(tags.variableName), tags.className], color: 'var(--code-symbol)' },
]);

export function readSelection(params: URLSearchParams): SourceSelection {
  const file = params.get('file');
  return {
    file: file && /^[a-f0-9]{64}$/.test(file) ? file : undefined,
    path: params.get('path') || undefined,
    start: Number(params.get('start')),
    end: Number(params.get('end')),
  };
}

async function languageExtension(source: SourceFile): Promise<Extension> {
  switch (source.language) {
    case 'python': return (await import('@codemirror/lang-python')).python();
    case 'javascript':
    case 'typescript': return (await import('@codemirror/lang-javascript')).javascript({
      typescript: source.language === 'typescript', jsx: /\.[jt]sx$/i.test(source.path),
    });
    case 'json': return (await import('@codemirror/lang-json')).json();
    default: return [];
  }
}

export function SourcePane({ base, selection, compact = false, onNavigate, onSource }: {
  base: string;
  selection: SourceSelection;
  compact?: boolean;
  onNavigate?: (start: number, end: number) => void;
  onSource?: (path: string) => void;
}) {
  const lookup = useResource<{ items: { file_id: string | null }[] }>(
    !selection.file && selection.path ? `${base}/tree?${new URLSearchParams({ path: selection.path })}` : null,
  );
  const id = selection.file || lookup.data?.items[0]?.file_id;
  const source = useResource<SourceFile>(id ? `${base}/files/${id}` : null);
  useEffect(() => { if (source.data) onSource?.(source.data.path); }, [source.data, onSource]);

  if (lookup.error || source.error) return <section className="surface source-pane">
    <ErrorNotice retry={lookup.error ? lookup.retry : source.retry}>{lookup.error || source.error}</ErrorNotice>
  </section>;
  if (lookup.loading || source.loading) return <section className="surface source-pane"><Loading label="Loading source…" /></section>;
  if (!source.data) return <section className="surface source-pane empty-state">
    <FileCode size={26} aria-hidden="true" />
    <h2>{lookup.data ? 'File unavailable' : 'Select a file'}</h2>
    <p>{lookup.data ? 'This path is absent from the indexed snapshot.' : 'Choose an indexed file to review its source and symbols.'}</p>
  </section>;
  return <SourceViewer data={source.data} start={selection.start} end={selection.end}
    compact={compact} onNavigate={onNavigate} />;
}

function SourceViewer({ data, start, end, compact, onNavigate }: {
  data: SourceFile; start: number; end: number; compact: boolean; onNavigate?: (start: number, end: number) => void;
}) {
  const host = useRef<HTMLDivElement>(null);
  const theme = useWorkspaceUI((state) => state.theme);
  const valid = Number.isInteger(start) && Number.isInteger(end) && start > 0 && start <= end && end <= data.line_count;
  useEffect(() => {
    if (!host.current) return;
    let alive = true;
    const language = new Compartment();
    const document = EditorState.create({ doc: data.source }).doc;
    const marks = valid && end <= document.lines
      ? Array.from({ length: end - start + 1 }, (_, index) =>
        Decoration.line({ class: 'cited-source-line' }).range(document.line(start + index).from))
      : [];
    const editor = new EditorView({
      parent: host.current,
      state: EditorState.create({
        doc: document,
        extensions: [
          lineNumbers({ formatNumber: (line) => line <= data.line_count ? String(line) : '' }),
          EditorState.readOnly.of(true), EditorView.editable.of(false),
          language.of([]), syntaxHighlighting(highlighting),
          EditorView.decorations.of(Decoration.set(marks)),
          EditorView.contentAttributes.of({ 'aria-label': 'Source code', tabindex: '0' }),
          EditorView.theme({
            '&': { maxHeight: compact ? '32rem' : 'min(65vh, 50rem)', background: 'var(--code-bg)', color: 'var(--text)' },
            '.cm-scroller': { overflow: 'auto' },
            '.cm-gutters': { background: 'var(--surface-raised)', color: 'var(--muted)', borderColor: 'var(--border)' },
          }, { dark: theme === 'dark' }),
        ],
      }),
    });
    if (marks.length) editor.dispatch({ effects: EditorView.scrollIntoView(document.line(start).from, { y: 'center' }) });
    void languageExtension(data).then((extension) => {
      if (alive) editor.dispatch({ effects: language.reconfigure(extension) });
    }).catch(() => { /* Keep the source viewer usable if the language chunk cannot load. */ });
    return () => { alive = false; editor.destroy(); };
  }, [data, start, end, compact, valid, theme]);

  return <section aria-label="Source file" className="surface source-pane">
    <div className="source-header">
      <div className="min-w-0">
        <h2 className="source-breadcrumb" aria-label={data.path}>{data.path.split('/').map((piece, index) =>
          <span key={index}>{index > 0 && <ChevronRight size={13} aria-hidden="true" />}{piece}</span>)}</h2>
        <p>{data.language} · {data.line_count} lines{data.redactions ? ' · Secrets masked' : ''}</p>
      </div>
      <CopyButton key={data._id} value={data.source} label="Copy source" compact={compact} />
    </div>
    {valid && <div className="source-range"><Focus size={15} aria-hidden="true" />{start === end ? `Line ${start}` : `Lines ${start}–${end}`}</div>}
    {!!data.symbols?.length && onNavigate && <div className="symbol-picker">
      <label>Jump to symbol <select value="" onChange={(event) => {
        const symbol = data.symbols?.[Number(event.target.value)];
        if (symbol) onNavigate(symbol.start_line, symbol.end_line);
      }}>
        <option value="" disabled>Select a symbol</option>
        {data.symbols.map((symbol, index) => <option key={index} value={index}>{symbol.name} · {symbol.kind} · L{symbol.start_line}</option>)}
      </select></label>
    </div>}
    <div ref={host} className="source-viewer" />
  </section>;
}
