import { useEffect, useState } from 'react';
import { api } from './repositories';

export function useResource<T>(path: string | null) {
  const [attempt, setAttempt] = useState(0);
  const [result, setResult] = useState<{ path: string; attempt: number; data?: T; error?: string }>();
  useEffect(() => {
    if (!path) return;
    const controller = new AbortController();
    void api<T>(path, { signal: controller.signal }).then((data) => {
      if (!controller.signal.aborted) setResult({ path, attempt, data });
    }).catch((error: Error) => {
      if (!controller.signal.aborted) setResult({ path, attempt, error: error.message });
    });
    return () => controller.abort();
  }, [path, attempt]);
  const current = result?.path === path && result.attempt === attempt ? result : undefined;
  return { ...current, loading: Boolean(path) && !current, retry: () => setAttempt((value) => value + 1) };
}
