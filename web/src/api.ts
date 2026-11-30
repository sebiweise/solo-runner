// The JSON the dispatcher serves under api/. Mirrors solo_runner/webui/state.py
// and checks.py: change both together. Times are Unix seconds.

export type SlotState = "registering" | "waiting" | "running";

export interface Slot {
  index: number;
  repo: string;
  runner: string;
  state: SlotState;
  started_at: number;
  job_started_at: number | null;
  job: string;
  queued_at: string;
}

export interface HistoryEntry extends Slot {
  finished_at: number;
  /** idle, stopped, error, finished, or the job's result (succeeded, failed, canceled, ...) */
  outcome: string;
}

export interface Repo {
  name: string;
  queued: number;
  active: number;
  labels: string[];
  max_concurrent: number | null;
  settings_from: string | null;
  jobs_started: number;
  jobs_finished: number;
  runners_idle: number;
  runner_errors: number;
  error: { at: number; message: string } | null;
}

export interface MismatchedJob {
  repo: string;
  run: string;
  job: string;
  labels: string[];
  reason: string;
}

export interface Disk {
  label: string;
  path: string;
  total: number;
  free: number;
}

export interface Status {
  version: string;
  mode: "poll" | "scaleset";
  now: number;
  started_at: number;
  name_prefix: string;
  labels: string[];
  poll_interval: number;
  idle_timeout: number;
  slots: { max: number; busy: number; free: number; items: Slot[] };
  queued_total: number;
  last_full_scan_at: number | null;
  last_round_at: number;
  heartbeat: { at: number; ok: boolean; error: string } | null;
  totals: {
    runners_started: number;
    jobs_started: number;
    jobs_finished: number;
    runners_idle: number;
    runner_errors: number;
  };
  github: {
    auth: "token" | "app";
    rate_limit: { limit?: number; remaining?: number; reset?: number } | null;
    token_expiration: string | null;
    requests: Record<string, number>;
    errors: Record<string, number>;
  };
  repos: Repo[];
  skipped_public: string[];
  mismatched: MismatchedJob[];
  host: {
    hostname: string;
    cpus: number | null;
    load: number[] | null;
    memory: {
      total?: number | null;
      available?: number | null;
      container_limit?: number | null;
      container_used?: number | null;
    };
    disks: Disk[];
  };
}

export type Level = "error" | "warning" | "info" | "ok";

export interface Check {
  id: string;
  level: Level;
  title: string;
  detail: string;
  hint: string;
}

export interface Setting {
  name: string;
  value: string | number | boolean;
  source: "env" | "default";
}

export interface ConfigView {
  settings: Setting[];
  runner_labels: string[];
  repo_settings: { pattern: string; labels: string[] | null; max_concurrent: number | null }[];
}

export interface LogLine {
  seq: number;
  time: number;
  source: "dispatcher" | "runner";
  text: string;
  fields: Record<string, string>;
}

export interface LogPage {
  lines: LogLine[];
  last_seq: number;
}

/** Relative URLs, so the UI works under any path a reverse proxy puts it. */
export async function getJSON<T>(path: string, signal?: AbortSignal): Promise<T> {
  const response = await fetch(`api/${path}`, { signal, headers: { Accept: "application/json" } });
  if (!response.ok) {
    throw new Error(`api/${path}: HTTP ${response.status}`);
  }
  return (await response.json()) as T;
}
