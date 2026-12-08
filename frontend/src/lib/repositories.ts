export type Repository = {
  _id: string;
  name: string;
  active_snapshot_id: string | null;
  latest_job_id?: string;
  latest_stage?: Job['stage'] | null;
  created_at: string;
  kind: 'github' | 'zip';
  url?: string | null;
};

export type Job = {
  _id: string;
  repo_id: string;
  snapshot_id: string;
  stage: 'queued' | 'fetching' | 'parsing' | 'embedding' | 'indexing' | 'ready' | 'failed' | 'interrupted';
  sequence: number;
  completed: number;
  total: number | null;
  chunks: number;
  skipped: Record<string, number>;
  source: { kind: 'github' | 'zip' };
  provenance?: OverviewData['provenance'];
  error?: { code: string; message: string };
};

export type OverviewData = {
  provenance: { revision: string; resolved_ref: string | null; kind: 'github' | 'zip'; url?: string };
  statistics: {
    discovered_files: number;
    indexed_files: number;
    indexed_lines: number;
    languages: Record<string, number>;
    functions: number;
    classes: number;
    methods: number;
    endpoint_count: number;
    endpoints: { method: string; path: string; file: string; line: number }[];
    dependency_count: number;
    dependencies: string[];
    chunks: number;
    skipped: Record<string, number>;
    redactions: number;
    duration_ms: number;
  };
};

export type TreeEntry = { path: string; name: string; kind: 'file' | 'directory'; file_id: string | null };
export type SourceFile = {
  _id: string; path: string; source: string; language: string; line_count: number; redactions: number;
  symbols?: { name: string; kind: string; start_line: number; end_line: number }[];
};
export type Page<T> = { items: T[]; next_offset: number | null };

export async function api<T>(path: string, options?: RequestInit): Promise<T> {
  const response = await fetch('/api/v1' + path, options);
  const payload = await response.json().catch(() => null);
  if (!response.ok) {
    throw new Error(payload?.error?.message ?? `RepoLens API request failed (${response.status}).`);
  }
  return payload as T;
}

export function snapshotPath(repo: Repository): string | null {
  return repo.active_snapshot_id
    ? `/repositories/${repo._id}/snapshots/${repo.active_snapshot_id}`
    : null;
}

export function terminal(job: Job): boolean {
  return ['ready', 'failed', 'interrupted'].includes(job.stage);
}

export function explorerLink(repo: string, snapshot: string, location: Record<string, string> = {}) {
  return `/explorer?${new URLSearchParams({ repo, snapshot, ...location })}`;
}
