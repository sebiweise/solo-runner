// Made-up API answers for `npm run dev`, so the frontend can be built without
// a running solo-runner. Shapes follow src/api.ts.
import type { ServerResponse } from "node:http";
import type { Plugin } from "vite";
import type { Check, ConfigView, HistoryEntry, LogLine, Status } from "../src/api";

const start = Date.now() / 1000 - 3 * 3600 - 17 * 60;
const now = () => Date.now() / 1000;

function status(): Status {
  const t = now();
  return {
    version: "0.4.0-dev",
    mode: "poll",
    isolation: "container",
    now: t,
    started_at: start,
    name_prefix: "solo-runner",
    labels: ["self-hosted", "linux", "x64", "solo"],
    poll_interval: 30,
    idle_timeout: 300,
    slots: {
      max: 3,
      busy: 2,
      free: 1,
      items: [
        {
          index: 0,
          repo: "me/api",
          runner: "solo-runner-api-1764500000-0",
          state: "running",
          started_at: t - 412,
          job_started_at: t - 398,
          job: "build (ubuntu)",
          queued_at: new Date((t - 430) * 1000).toISOString().replace(/\.\d+Z$/, "Z"),
        },
        {
          index: 1,
          repo: "me/website",
          runner: "solo-runner-website-1764500300-1",
          state: "waiting",
          started_at: t - 41,
          job_started_at: null,
          job: "",
          queued_at: "",
        },
      ],
    },
    queued_total: 3,
    draining: false,
    last_full_scan_at: t - 12,
    last_round_at: t - 12,
    heartbeat: { at: t - 40, ok: true, error: "" },
    totals: { runners_started: 41, jobs_started: 38, jobs_finished: 37, runners_idle: 3, runner_errors: 1 },
    github: {
      auth: "token",
      rate_limit: { limit: 5000, remaining: 4682, reset: t + 1900 },
      token_expiration: "2026-12-09 00:00:00 UTC",
      requests: { "200": 512, "304": 4210, "502": 3 },
      errors: { "502": 3 },
    },
    repos: [
      repo("me/api", 2, 1, 21),
      repo("me/website", 1, 1, 9),
      { ...repo("me/infra", 0, 0, 7), max_concurrent: 1, settings_from: "me/infra", labels: ["self-hosted", "linux", "x64", "solo", "bigdisk"] },
      {
        ...repo("me/flaky", 0, 0, 0),
        runner_errors: 1,
        error: { at: t - 70, message: "GET /repos/me/flaky/actions/runs?status=queued: HTTP 502" },
      },
    ],
    skipped_public: ["me/dotfiles", "me/blog"],
    mismatched: [
      { repo: "me/api", run: "GPU tests", job: "cuda", labels: ["self-hosted", "gpu"], reason: "this host lacks gpu" },
    ],
    host: {
      hostname: "homelab-01",
      cpus: 8,
      load: [1.42, 1.1, 0.87],
      memory: { total: 32 * 2 ** 30, available: 19.5 * 2 ** 30 },
      disks: [
        { label: "Work directory", path: "/srv/solo-runner/work", total: 480 * 2 ** 30, free: 51 * 2 ** 30 },
        { label: "Tool cache", path: "/opt/hostedtoolcache", total: 120 * 2 ** 30, free: 88 * 2 ** 30 },
      ],
    },
  };
}

function repo(name: string, queued: number, active: number, jobs: number) {
  return {
    name,
    queued,
    active,
    labels: ["self-hosted", "linux", "x64", "solo"],
    max_concurrent: null,
    settings_from: null,
    jobs_started: jobs,
    jobs_finished: jobs,
    runners_idle: name === "me/website" ? 2 : 0,
    runner_errors: 0,
    error: null,
  };
}

function history(): HistoryEntry[] {
  const outcomes = ["succeeded", "succeeded", "failed", "succeeded", "idle", "succeeded", "canceled", "error"];
  const repos = ["me/api", "me/website", "me/infra", "me/api"];
  return outcomes.map((outcome, i) => {
    const finished = now() - 300 - i * 1700;
    const ran = outcome === "idle" || outcome === "error" ? null : finished - 120 - i * 40;
    const started = (ran ?? finished - 300) - 8;
    return {
      index: i % 3,
      repo: repos[i % repos.length],
      runner: `solo-runner-${repos[i % repos.length].split("/")[1]}-${Math.floor(started)}-${i % 3}`,
      state: "running",
      started_at: started,
      job_started_at: ran,
      job: ran ? ["build", "test (3.12)", "deploy", "lint"][i % 4] : "",
      queued_at: new Date((started - 20 - i * 5) * 1000).toISOString().replace(/\.\d+Z$/, "Z"),
      finished_at: finished,
      outcome,
    };
  });
}

const checks: Check[] = [
  {
    id: "token",
    level: "warning",
    title: "Token expires soon",
    detail: "Expires 2026-12-09 00:00:00 UTC (in 8 days).",
    hint: "Create a new token with the same permissions and restart solo-runner with it.",
  },
  {
    id: "repo_error:me/flaky",
    level: "warning",
    title: "me/flaky does not answer",
    detail: "GET /repos/me/flaky/actions/runs?status=queued: HTTP 502",
    hint: "",
  },
  {
    id: "mismatched",
    level: "warning",
    title: "1 queued jobs not taken because of their labels",
    detail: "me/api: 'GPU tests / cuda' asks for self-hosted,gpu, this host lacks gpu",
    hint: "Change the job's runs-on, or LABELS / the repo's labels in the config file.",
  },
  { id: "public_skipped", level: "info", title: "2 public repos skipped", detail: "me/blog, me/dotfiles", hint: "" },
  {
    id: "docker",
    level: "info",
    title: "No Docker for jobs",
    detail: "/var/run/docker.sock is not mounted; jobs cannot use docker, services: or container:.",
    hint: "See README, 'Jobs that use Docker', if jobs need it.",
  },
  {
    id: "webui",
    level: "info",
    title: "This web UI has no login",
    detail: "Every job can read it on localhost, including the logs of other repos.",
    hint: "Publish the port on 127.0.0.1 only and put a reverse proxy with authentication in front.",
  },
  { id: "rate_limit", level: "ok", title: "GitHub API rate limit", detail: "4682 of 5000 requests left.", hint: "" },
  { id: "repos", level: "ok", title: "4 repos served", detail: "", hint: "" },
  { id: "heartbeat", level: "ok", title: "Heartbeat", detail: "", hint: "" },
];

const config: ConfigView = {
  settings: [
    { name: "GITHUB_TOKEN", value: "set (hidden)", source: "env" },
    { name: "REPOS", value: "auto", source: "default" },
    { name: "LABELS", value: "solo", source: "env" },
    { name: "MAX_CONCURRENT", value: 3, source: "env" },
    { name: "POLL_INTERVAL", value: 30, source: "default" },
    { name: "IDLE_TIMEOUT", value: 300, source: "default" },
    { name: "HEARTBEAT_URL", value: "set (hidden)", source: "env" },
    { name: "WEBUI_PORT", value: 8080, source: "env" },
    { name: "MODE", value: "poll", source: "default" },
  ],
  runner_labels: ["self-hosted", "linux", "x64", "solo"],
  repo_settings: [{ pattern: "me/infra", labels: ["solo", "bigdisk"], max_concurrent: 1 }],
};

const SAMPLES: [LogLine["source"], string, Record<string, string>][] = [
  ["dispatcher", "me/api: next job 'CI / test (3.12)' (queued 2026-11-30T10:00:00Z, 1 more waiting)", {}],
  ["dispatcher", "me/api: started runner solo-runner-api-1764500000-2", { slot: "2" }],
  ["runner", "√ Connected to GitHub", { slot: "2" }],
  ["runner", "2026-11-30 10:00:05Z: Listening for Jobs", { slot: "2" }],
  ["runner", "2026-11-30 10:00:07Z: Running job: test (3.12)", { slot: "2" }],
  ["runner", "2026-11-30 10:02:41Z: Job test (3.12) completed with result: Succeeded", { slot: "2" }],
  ["dispatcher", "me/api: runner solo-runner-api-1764500000-2 finished", { slot: "2" }],
  ["dispatcher", "me/flaky: GET /repos/me/flaky/actions/runs?status=queued: HTTP 502", {}],
  ["dispatcher", "me/website: no job after 300s, stopping runner solo-runner-website-1764500300-1", { slot: "1" }],
];

let seq = 0;
const lines: LogLine[] = [];
function addLine(): LogLine {
  const [source, text, fields] = SAMPLES[seq % SAMPLES.length];
  seq += 1;
  const line = { seq, time: now(), source, text, fields };
  lines.push(line);
  if (lines.length > 2000) lines.shift();
  return line;
}
for (let i = 0; i < 60; i++) addLine();

function json(res: ServerResponse, data: unknown) {
  res.setHeader("Content-Type", "application/json");
  res.end(JSON.stringify(data));
}

export function mockApi(): Plugin {
  return {
    name: "solo-runner-mock-api",
    configureServer(server) {
      server.middlewares.use((req, res, next) => {
        const url = new URL(req.url ?? "/", "http://localhost");
        switch (url.pathname) {
          case "/api/status":
            return json(res, status());
          case "/api/history":
            return json(res, history());
          case "/api/checks":
            return json(res, checks);
          case "/api/config":
            return json(res, config);
          case "/api/logs":
            return json(res, { lines, last_seq: seq });
          case "/api/logs/stream": {
            res.setHeader("Content-Type", "text/event-stream");
            res.setHeader("Cache-Control", "no-store");
            res.write("retry: 3000\n\n");
            const timer = setInterval(() => {
              const line = addLine();
              res.write(`id: ${line.seq}\ndata: ${JSON.stringify(line)}\n\n`);
            }, 1500);
            req.on("close", () => clearInterval(timer));
            return;
          }
          default:
            return next();
        }
      });
    },
  };
}
