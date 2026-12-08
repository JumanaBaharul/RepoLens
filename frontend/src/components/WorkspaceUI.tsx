import { Check, CircleAlert, Copy } from 'lucide-react';
import { useState } from 'react';
import type { ReactNode } from 'react';
import type { Job } from '../lib/repositories';

export const stageLabels: Record<Job['stage'], string> = {
  queued: 'Queued', fetching: 'Fetching source', parsing: 'Parsing files', embedding: 'Embedding',
  indexing: 'Checking indexes', ready: 'Ready', failed: 'Failed', interrupted: 'Interrupted',
};

export function Status({ stage }: { stage?: Job['stage'] | null }) {
  return <span className="status-chip" data-status={stage ?? 'unknown'}>
    <span className="status-dot" aria-hidden="true" />{stage ? stageLabels[stage] : 'Awaiting index'}
  </span>;
}

export function ErrorNotice({ children, retry }: { children: ReactNode; retry?: () => void }) {
  return <div className="notice notice-error" role="alert">
    <CircleAlert size={17} aria-hidden="true" />
    <div>{children}{retry && <button type="button" className="text-link" onClick={retry}>Retry</button>}</div>
  </div>;
}

export function Loading({ label }: { label: string }) {
  return <div className="loading-block" role="status">
    <span>{label}</span><div className="skeleton" aria-hidden="true" /><div className="skeleton short" aria-hidden="true" />
  </div>;
}

export function CopyButton({ value, label, compact = false }: { value: string; label: string; compact?: boolean }) {
  const [result, setResult] = useState<'idle' | 'copied' | 'error'>('idle');
  return <span className="copy-control">
    <button type="button" className={compact ? 'icon-button' : 'button secondary'}
      aria-label={label} title={label} onClick={() => {
        void Promise.resolve().then(() => navigator.clipboard.writeText(value))
          .then(() => setResult('copied')).catch(() => setResult('error'));
      }}>
      {result === 'copied' ? <Check size={15} aria-hidden="true" /> : <Copy size={15} aria-hidden="true" />}
      {!compact && (result === 'copied' ? 'Copied' : label)}
    </button>
    <span role="status" className={result === 'error' ? 'copy-error' : 'sr-only'}>
      {result === 'copied' ? 'Copied to clipboard' : result === 'error' ? 'Clipboard unavailable' : ''}
    </span>
  </span>;
}
