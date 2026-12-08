export type Readiness = {
  status: 'ready' | 'unavailable';
  mongodb: 'connected' | 'unconfigured' | 'unreachable';
  groq: 'configured' | 'unconfigured';
};

export async function readHealth(signal: AbortSignal): Promise<Readiness> {
  const live = await fetch('/api/v1/health/live', { signal });
  if (!live.ok || (await live.json()).status !== 'alive') {
    throw new Error('API liveness check failed');
  }
  const ready = await fetch('/api/v1/health/ready', { signal });
  if (ready.status !== 200 && ready.status !== 503) {
    throw new Error('API readiness check failed');
  }
  const result: Readiness = await ready.json();
  if (!['ready', 'unavailable'].includes(result.status)
    || !['connected', 'unconfigured', 'unreachable'].includes(result.mongodb)
    || !['configured', 'unconfigured'].includes(result.groq)) {
    throw new Error('Unexpected readiness response');
  }
  return result;
}
