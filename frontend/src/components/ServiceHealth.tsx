import { Activity, RefreshCw } from 'lucide-react';
import { useEffect, useState } from 'react';
import { readHealth } from '../lib/api';
import type { Readiness } from '../lib/api';

type Health = { phase: 'checking' | 'offline' } | { phase: 'online'; data: Readiness };

export function ServiceHealth() {
  const [health, setHealth] = useState<Health>({ phase: 'checking' });
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(6000)]);
    void readHealth(signal)
      .then((data) => {
        if (!controller.signal.aborted) setHealth({ phase: 'online', data });
      })
      .catch(() => {
        if (!controller.signal.aborted) setHealth({ phase: 'offline' });
      });
    return () => controller.abort();
  }, [attempt]);

  return (
    <section className="service-panel" aria-labelledby="services-title">
      <div className="flex items-center justify-between gap-3">
        <h2 id="services-title" className="flex items-center gap-2 font-semibold">
          <Activity size={17} aria-hidden="true" /> Service status
        </h2>
        <button
          type="button"
          className="icon-button"
          aria-label="Refresh service status"
          disabled={health.phase === 'checking'}
          onClick={() => {
            setHealth({ phase: 'checking' });
            setAttempt((previous) => previous + 1);
          }}
        >
          <RefreshCw size={16} aria-hidden="true" />
        </button>
      </div>
      <div aria-live="polite">
        {health.phase === 'checking' && <p className="muted">Checking API health…</p>}
        {health.phase === 'offline' && <p className="muted">Could not reach the RepoLens API.</p>}
        {health.phase === 'online' && (
          <dl className="status-list">
            <div><dt>API</dt><dd>{health.data.status === 'ready' ? 'Ready' : 'Online · dependencies unavailable'}</dd></div>
            <div><dt>MongoDB</dt><dd>{health.data.mongodb}</dd></div>
            <div><dt>Groq credentials</dt><dd>{health.data.groq}</dd></div>
          </dl>
        )}
      </div>
    </section>
  );
}
