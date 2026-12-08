import { useCallback, useEffect, useState } from 'react';
import { useSearchParams } from 'react-router';
import { api, terminal } from '../lib/repositories';
import type { Job, Page, Repository } from '../lib/repositories';

let session: Promise<unknown> | undefined;

function openSession() {
  session ??= api('/sessions', { method: 'POST' }).catch((error: unknown) => {
    session = undefined;
    throw error;
  });
  return session;
}

export function useRepositories() {
  const [params, setParams] = useSearchParams();
  const [repositories, setRepositories] = useState<Repository[]>([]);
  const [jobRecord, setJob] = useState<Job>();
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  const [nextOffset, setNextOffset] = useState<number | null>(null);
  const requested = params.get('repo');
  const selected = requested ? repositories.find((item) => item._id === requested) : repositories[0];
  const job = jobRecord?._id === selected?.latest_job_id ? jobRecord : undefined;

  const load = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      await openSession();
      const page = await api<Page<Repository>>('/repositories');
      setRepositories(page.items);
      setNextOffset(page.next_offset);
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { void load(); }, [load]);

  useEffect(() => {
    if (!requested || selected || loading || !/^[a-f0-9]{32}$/.test(requested)) return;
    const controller = new AbortController();
    void api<Repository>(`/repositories/${requested}`, { signal: controller.signal }).then((repo) => {
      if (!controller.signal.aborted) setRepositories((items) => [...items, repo]);
    }).catch((issue: Error) => {
      if (!controller.signal.aborted) setError(issue.message);
    });
    return () => controller.abort();
  }, [requested, selected, loading]);

  const select = (repoId: string) => {
    setParams((current) => {
      const next = new URLSearchParams(current);
      next.set('repo', repoId);
      for (const key of ['conversation', 'snapshot', 'file', 'start', 'end']) next.delete(key);
      return next;
    });
  };

  const jobId = selected?.latest_job_id;
  useEffect(() => {
    if (!jobId) return;
    let live = true;
    let complete = false;
    let latestSequence = -1;
    let polling: number | undefined;
    const controller = new AbortController();
    const accept = (next: Job) => {
      if (!live || next.sequence < latestSequence) return;
      latestSequence = next.sequence;
      setJob(next);
      setRepositories((items) => {
        const repo = items.find((item) => item._id === next.repo_id);
        if (!repo || repo.latest_stage === next.stage) return items;
        return items.map((item) => item === repo ? { ...item, latest_stage: next.stage } : item);
      });
      if (terminal(next) && !complete) {
        complete = true;
        if (next.stage === 'ready') {
          void api<Repository>(`/repositories/${next.repo_id}`, { signal: controller.signal })
            .then((repo) => {
              if (live) setRepositories((items) => items.map((item) => item._id === repo._id ? repo : item));
            }).catch(() => { if (live) setError('The repository could not be refreshed.'); });
        }
      }
    };
    const socket = new WebSocket(`${location.protocol === 'https:' ? 'wss:' : 'ws:'}//${location.host}/api/v1/jobs/${jobId}/events`);
    const poll = async () => {
      try {
        accept(await api<Job>(`/jobs/${jobId}`, { signal: controller.signal }));
      } catch {
        // A transient failure is retried on the next poll.
      } finally {
        if (live && !complete) polling = window.setTimeout(() => { void poll(); }, 2000);
      }
    };
    const startPolling = () => {
      if (live && !complete && polling === undefined) {
        polling = window.setTimeout(() => { void poll(); }, 0);
      }
    };
    socket.onmessage = (event) => accept(JSON.parse(event.data) as Job);
    socket.onclose = startPolling;
    socket.onerror = startPolling;
    const watchdog = window.setTimeout(() => {
      if (latestSequence < 0) startPolling();
    }, 4000);
    return () => {
      live = false;
      controller.abort();
      socket.close();
      window.clearTimeout(watchdog);
      window.clearTimeout(polling);
    };
  }, [jobId]);

  async function submit(path: string, body?: FormData | string) {
    await openSession();
    const next = await api<Job>(path, {
      method: 'POST', body,
      headers: typeof body === 'string' ? { 'Content-Type': 'application/json' } : undefined,
    });
    const repo = await api<Repository>(`/repositories/${next.repo_id}`);
    setRepositories((items) => [repo, ...items.filter((item) => item._id !== repo._id)]);
    setJob(next);
    return repo;
  }

  async function loadMore() {
    if (nextOffset === null) return;
    try {
      const page = await api<Page<Repository>>(`/repositories?offset=${nextOffset}`);
      setRepositories((items) => [...items, ...page.items.filter((item) => !items.some((other) => other._id === item._id))]);
      setNextOffset(page.next_offset);
    } catch (failure) {
      setError((failure as Error).message);
    }
  }

  return { repositories, selected, select, job, error, loading, load, submit, loadMore, nextOffset };
}

export type RepositoryState = ReturnType<typeof useRepositories>;
