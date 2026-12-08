import { ArrowUp, Braces, ChevronRight, Code2, FileCode, GitCommitHorizontal, MessageSquare, Plus, X } from 'lucide-react';
import { isValidElement, useEffect, useRef, useState } from 'react';
import type { FormEvent, MouseEvent, ReactNode } from 'react';
import { Link, useOutletContext, useSearchParams } from 'react-router';
import Markdown from 'react-markdown';
import hljs from 'highlight.js/lib/core';
import python from 'highlight.js/lib/languages/python';
import javascript from 'highlight.js/lib/languages/javascript';
import typescript from 'highlight.js/lib/languages/typescript';
import json from 'highlight.js/lib/languages/json';
import { CopyButton, ErrorNotice, Loading } from '../components/WorkspaceUI';
import { readSelection, SourcePane } from './SourcePane';
import { api, snapshotPath } from '../lib/repositories';
import type { OverviewData, Page, Repository } from '../lib/repositories';
import type { RepositoryState } from './useRepositories';

hljs.registerLanguage('python', python);
hljs.registerLanguage('javascript', javascript);
hljs.registerLanguage('typescript', typescript);
hljs.registerLanguage('json', json);
hljs.registerAliases(['py'], { languageName: 'python' });
hljs.registerAliases(['js', 'jsx'], { languageName: 'javascript' });
hljs.registerAliases(['ts', 'tsx'], { languageName: 'typescript' });

type Conversation = { _id: string; title: string; snapshot_id: string };
type Citation = { id: string; path: string; href: string; start_line: number; end_line: number };
type Answer = {
  status: 'answered' | 'partial' | 'insufficient_evidence';
  claims: { text: string; citation_ids: string[] }[];
  citations: Citation[];
  uncertainty?: string | null;
};
type Turn = {
  turn_id: string; question: string; state: 'pending' | 'completed' | 'failed';
  answer?: Answer; error?: { message: string };
};

const jsonOptions = (body: unknown) => ({
  method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
});

export function Chat() {
  const { selected, loading, error } = useOutletContext<RepositoryState>();
  return <div className="page chat-page">
    <header className="page-heading"><div><p className="page-kicker">Repository workspace</p><h1>Chat</h1>
      <p>{selected ? `Explore ${selected.name} with answers grounded in indexed source.` : 'Ask implementation questions and inspect their source evidence.'}</p></div></header>
    {selected?.active_snapshot_id ? <ChatRepository key={selected._id} repo={selected} />
      : error ? <ErrorNotice>{error}</ErrorNotice> : loading ? <Loading label="Loading repositories…" />
        : <section className="surface empty-state"><MessageSquare size={26} aria-hidden="true" /><h2>Select an indexed repository</h2>
          <p>Import a codebase to start a snapshot-specific conversation.</p><Link className="action" to="/import">Import repository</Link></section>}
  </div>;
}

function ChatRepository({ repo }: { repo: Repository }) {
  const [params, setParams] = useSearchParams();
  const [conversations, setConversations] = useState<Conversation[]>();
  const [overview, setOverview] = useState<OverviewData>();
  const [title, setTitle] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [attempt, setAttempt] = useState(0);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [offset, setOffset] = useState<number | null>(null);
  const path = `/repositories/${repo._id}/conversations`;
  const requested = params.get('conversation');
  const active = conversations?.find((item) => item._id === requested) ?? conversations?.[0];
  const snapshot = active?.snapshot_id ?? repo.active_snapshot_id;
  const overviewUrl = snapshot ? `/repositories/${repo._id}/snapshots/${snapshot}/overview` : snapshotPath(repo);

  useEffect(() => {
    const controller = new AbortController();
    void api<Page<Conversation>>(path, { signal: controller.signal }).then(async (page) => {
      if (requested && !page.items.some((item) => item._id === requested)) {
        const pinned = await api<Conversation>(`/repositories/${repo._id}/conversations/${encodeURIComponent(requested)}`, { signal: controller.signal }).catch(() => null);
        if (pinned) page.items.push(pinned);
      }
      if (!controller.signal.aborted) {
        setConversations(page.items);
        setOffset(page.next_offset);
      }
    }).catch((issue: Error) => { if (!controller.signal.aborted) setError(issue.message); });
    return () => controller.abort();
  }, [path, repo._id, requested, attempt]);

  useEffect(() => {
    if (!overviewUrl) return;
    const controller = new AbortController();
    void api<OverviewData>(overviewUrl, { signal: controller.signal }).then(setOverview).catch(() => {});
    return () => controller.abort();
  }, [overviewUrl]);

  function select(id: string) {
    setParams({ repo: repo._id, conversation: id });
    setHistoryOpen(false);
  }

  async function create(event: FormEvent) {
    event.preventDefault();
    setError('');
    setBusy(true);
    try {
      const created = await api<Conversation>(path, jsonOptions({ title: title.trim() || 'Untitled conversation' }));
      setConversations((previous) => [created, ...(previous ?? [])]);
      setTitle('');
      select(created._id);
    } catch (issue) {
      setError((issue as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function more() {
    if (offset === null) return;
    try {
      const page = await api<Page<Conversation>>(`${path}?offset=${offset}`);
      setConversations((previous) => [...new Map([...(previous ?? []), ...page.items].map((item) => [item._id, item])).values()]);
      setOffset(page.next_offset);
    } catch (issue) {
      setError((issue as Error).message);
    }
  }

  const stats = overview?.statistics;
  const route = stats?.endpoints[0];
  const dependency = stats?.dependencies[0];
  const suggestions = [
    ...(stats?.indexed_files ? [`How is ${repo.name} organized?`] : []),
    ...(route ? [`How is ${route.method} ${route.path} implemented in ${route.file}?`] : []),
    ...(dependency ? [`Where is ${dependency} declared or used?`] : []),
  ];
  const peek = params.get('peek') === '1' && params.get('snapshot') === active?.snapshot_id && !!params.get('file');
  const selection = readSelection(params);
  function openCitation(event: MouseEvent<HTMLAnchorElement>, href: string) {
    if (!matchMedia('(min-width: 1200px)').matches || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    const next = new URL(href, window.location.origin).searchParams;
    next.set('peek', '1');
    setParams(next);
  }

  return <div className="chat-layout" data-evidence={peek}>
    <aside className="surface conversation-rail" aria-label="Conversation history">
      <div className="conversation-heading"><h2>Conversations</h2>
        <button type="button" className="button secondary history-toggle" aria-expanded={historyOpen}
          aria-controls="conversation-options" onClick={() => setHistoryOpen(!historyOpen)}>
          {historyOpen ? 'Hide history' : 'Show history'}
        </button></div>
      <div id="conversation-options" className="conversation-options" data-open={historyOpen || !active}>
      {conversations && <ul>{conversations.map((item) => <li key={item._id}>
        <button className="tree-entry" type="button" aria-label={`Open conversation ${item.title}`} aria-pressed={active?._id === item._id}
          onClick={() => select(item._id)}><MessageSquare size={15} aria-hidden="true" /><span>{item.title}</span></button>
      </li>)}</ul>}
      {offset !== null && <button className="text-link" type="button" onClick={() => void more()}>More conversations</button>}
      <form className="chat-composer" onSubmit={(event) => void create(event)}>
        <label htmlFor="conversation-title">Conversation title</label>
        <input id="conversation-title" value={title} maxLength={100} onChange={(event) => setTitle(event.target.value)} />
        <button className="button secondary" type="submit" disabled={busy}><Plus size={16} aria-hidden="true" /> New conversation</button>
      </form>
      {error && <ErrorNotice retry={() => { setError(''); setAttempt((value) => value + 1); }}>{error}</ErrorNotice>}
      </div>
    </aside>
    {active ? <Thread key={active._id} conversation={active} suggestions={suggestions} repoName={repo.name} onCitation={openCitation} />
      : <section className="surface empty-state">{conversations
        ? <><Braces size={27} aria-hidden="true" /><h2>Start a conversation</h2><p>Ask about architecture, endpoints, or how a function works. Each answer can lead back to its source.</p></>
        : error ? <p>Conversation history is unavailable.</p> : <Loading label="Loading conversations…" />}</section>}
    {peek && active && <aside className="evidence-rail" aria-label="Cited source preview">
      <div className="panel-heading"><div><h2>Source evidence</h2><p>Pinned conversation snapshot</p></div>
        <button type="button" className="icon-button" aria-label="Close source preview" onClick={() => setParams((current) => {
          const next = new URLSearchParams(current); next.delete('peek'); return next;
        })}><X size={17} aria-hidden="true" /></button></div>
      <SourcePane base={`/repositories/${repo._id}/snapshots/${active.snapshot_id}`} selection={selection} compact />
      <Link className="button secondary" to={`/explorer?${params}`}><FileCode size={16} aria-hidden="true" /> Open in Explorer <ChevronRight size={15} aria-hidden="true" /></Link>
    </aside>}
  </div>;
}

function Thread({ conversation, suggestions, repoName, onCitation }: {
  conversation: Conversation; suggestions: string[]; repoName: string;
  onCitation: (event: MouseEvent<HTMLAnchorElement>, href: string) => void;
}) {
  const [turns, setTurns] = useState<Turn[]>();
  const [offset, setOffset] = useState<number | null>(null);
  const [question, setQuestion] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [attempt, setAttempt] = useState(0);
  const composer = useRef<HTMLTextAreaElement>(null);
  const log = useRef<HTMLOListElement>(null);
  const path = `/conversations/${conversation._id}/messages`;

  useEffect(() => {
    const controller = new AbortController();
    let timer: number | undefined;
    async function load() {
      try {
        const page = await api<Page<Turn>>(path, { signal: controller.signal });
        if (controller.signal.aborted) return;
        setTurns((previous) => {
          const fresh = new Map(page.items.map((turn) => [turn.turn_id, turn]));
          return previous ? [...previous.map((turn) => fresh.get(turn.turn_id) ?? turn),
            ...page.items.filter((turn) => !previous.some((item) => item.turn_id === turn.turn_id))] : page.items;
        });
        setOffset(page.next_offset);
        if (page.items.some((turn) => turn.state === 'pending')) timer = window.setTimeout(() => void load(), 1800);
      } catch (issue) {
        if (!controller.signal.aborted) setError((issue as Error).message);
      }
    }
    void load();
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [path, attempt]);

  async function send(text: string, id: string) {
    if (busy) return;
    setBusy(true);
    setError('');
    const replace = (turn: Turn) => setTurns((previous) =>
      previous?.some((item) => item.turn_id === id)
        ? previous.map((item) => item.turn_id === id ? turn : item) : [...(previous ?? []), turn]);
    replace({ turn_id: id, question: text, state: 'pending' });
    requestAnimationFrame(() => { if (log.current) log.current.scrollTop = log.current.scrollHeight; });
    try {
      replace(await api<Turn>(path, jsonOptions({ turn_id: id, question: text })));
    } catch (issue) {
      replace({ turn_id: id, question: text, state: 'failed', error: { message: (issue as Error).message } });
    } finally {
      setBusy(false);
    }
  }

  async function older() {
    if (offset === null) return;
    try {
      const page = await api<Page<Turn>>(`${path}?offset=${offset}`);
      setTurns((previous) => [...page.items.filter((turn) => !previous?.some((item) => item.turn_id === turn.turn_id)), ...(previous ?? [])]);
      setOffset(page.next_offset);
    } catch (issue) {
      setError((issue as Error).message);
    }
  }

  const canSend = !busy && !!turns && !turns.some((turn) => turn.state === 'pending') && !!question.trim();
  function sendDraft() {
    if (!canSend) return;
    void send(question.trim(), crypto.randomUUID());
    setQuestion('');
  }
  return <section className="surface thread min-w-0" aria-label="Conversation messages">
    <header className="thread-header"><div><h2>{conversation.title}</h2><p>{repoName}</p></div>
      <span className="revision" title={conversation.snapshot_id}><GitCommitHorizontal size={15} aria-hidden="true" /><code>{conversation.snapshot_id.slice(0, 8)}</code></span></header>
    {error && <ErrorNotice retry={() => { setError(''); setAttempt((value) => value + 1); }}>{error}</ErrorNotice>}
    {!turns && !error && <Loading label="Loading messages…" />}
    {offset !== null && <button className="text-link" type="button" onClick={() => void older()}>Older messages</button>}
    {turns?.length === 0 && <div className="chat-empty"><Braces size={28} aria-hidden="true" /><h3>What would you like to explore?</h3>
      <div className="chat-suggestions">{suggestions.map((text) =>
        <button type="button" key={text} onClick={() => { setQuestion(text); composer.current?.focus(); }}><Code2 size={16} aria-hidden="true" />{text}</button>)}</div></div>}
    <ol className="thread-log" ref={log}>{turns?.map((turn) => <li key={turn.turn_id} className="chat-turn">
      <div className="chat-question"><strong>You</strong><p>{turn.question}</p></div>
      {turn.state === 'pending' && <p className="generation-state" role="status"><span aria-hidden="true" />Finding and validating evidence…</p>}
      {turn.state === 'failed' && <div><ErrorNotice>{turn.error?.message || 'The question could not be completed.'}</ErrorNotice>
        <button type="button" className="button secondary" disabled={busy} onClick={() => void send(turn.question, turn.turn_id)}>Retry question</button></div>}
      {turn.answer && <Assistant answer={turn.answer} conversation={conversation._id} onCitation={onCitation} />}
    </li>)}</ol>
    <form className="chat-composer thread-composer" onSubmit={(event) => { event.preventDefault(); sendDraft(); }}>
      <label htmlFor="chat-question" className="sr-only">Ask about the repository</label>
      <textarea ref={composer} id="chat-question" aria-describedby="composer-shortcut" maxLength={1200} value={question} rows={3}
        placeholder="Ask about an endpoint, module, or implementation detail…"
        onKeyDown={(event) => { if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) { event.preventDefault(); sendDraft(); } }}
        onChange={(event) => setQuestion(event.target.value)} />
      <div className="composer-footer"><small id="composer-shortcut">Ctrl / ⌘ + Enter to send</small>
        <button className="action" type="submit" disabled={!canSend}><ArrowUp size={17} aria-hidden="true" /> Send question</button></div>
    </form>
  </section>;
}

function Assistant({ answer, conversation, onCitation }: {
  answer: Answer; conversation: string; onCitation: (event: MouseEvent<HTMLAnchorElement>, href: string) => void;
}) {
  const copy = [...answer.claims.map((claim) => claim.text), answer.uncertainty,
    ...answer.citations.map((citation) => `${citation.path}:${citation.start_line}–${citation.end_line}`)]
    .filter(Boolean).join('\n\n');
  return <div className="chat-answer">
    <div className="assistant-heading"><span className="assistant-icon"><Braces size={16} aria-hidden="true" /></span><strong>RepoLens</strong>
      <CopyButton value={copy} label="Copy answer" compact /></div>
    {answer.status !== 'answered' && <p className="answer-state">{answer.status === 'partial' ? 'Partial answer' : 'Insufficient evidence'}</p>}
    {answer.claims.map((claim, index) => <div key={index} className="chat-claim">
      <Markdown skipHtml components={{
        img: () => null,
        a: ({ children }) => <span>{children}</span>,
        pre: ({ children }) => {
          const code = isValidElement<{ children?: ReactNode; className?: string }>(children) ? children.props : {};
          return <div className="code-frame"><div className="code-toolbar">
            <span>{code.className?.replace(/^language-/, '') || 'Code'}</span>
            <CopyButton value={String(code.children ?? '')} label="Copy code snippet" compact />
          </div><pre>{children}</pre></div>;
        },
        code: ({ className, children }) => {
          const language = /^language-([\w-]+)$/.exec(className ?? '')?.[1];
          const code = String(children);
          return language && hljs.getLanguage(language)
            ? <code className="hljs" dangerouslySetInnerHTML={{ __html: hljs.highlight(code, { language }).value }} />
            : <code>{children}</code>;
        },
      }}>{claim.text}</Markdown>
      <div className="chat-citations">{claim.citation_ids.map((id) => {
        const citation = answer.citations.find((item) => item.id === id);
        if (!citation || !citation.href.startsWith('/explorer?')) return null;
        const href = `${citation.href}&conversation=${encodeURIComponent(conversation)}`;
        return <Link key={id} to={href} title={`${citation.path} · lines ${citation.start_line}–${citation.end_line}`}
          onClick={(event) => onCitation(event, href)}>
          <FileCode size={14} aria-hidden="true" />
          {citation.path}:{citation.start_line}{citation.end_line !== citation.start_line ? `–${citation.end_line}` : ''}
        </Link>;
      })}</div>
    </div>)}
    {answer.uncertainty && <p className="muted">{answer.uncertainty}</p>}
  </div>;
}
