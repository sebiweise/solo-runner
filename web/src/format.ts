// Formatting helpers. Pure functions: tested in format.test.ts.

/** "45s", "4m 12s", "2h 05m", "3d 4h". */
export function duration(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m ${String(s % 60).padStart(2, "0")}s`;
  const h = Math.floor(m / 60);
  if (h < 24) return `${h}h ${String(m % 60).padStart(2, "0")}m`;
  const d = Math.floor(h / 24);
  return `${d}d ${h % 24}h`;
}

/** "just now", "12s ago", "4m ago", "in 3m". */
export function ago(then: number | null | undefined, now: number): string {
  if (then == null) return "never";
  const diff = now - then;
  if (Math.abs(diff) < 3) return "just now";
  if (diff < 0) return `in ${duration(-diff).split(" ")[0]}`;
  return `${duration(diff).split(" ")[0]} ago`;
}

/** "1.5 GiB", "512 MiB". */
export function bytes(value: number | null | undefined): string {
  if (value == null) return "–";
  const units = ["B", "KiB", "MiB", "GiB", "TiB"];
  let n = value;
  let unit = 0;
  while (n >= 1024 && unit < units.length - 1) {
    n /= 1024;
    unit += 1;
  }
  return `${n >= 10 || unit === 0 ? Math.round(n) : n.toFixed(1)} ${units[unit]}`;
}

/** Local "HH:MM:SS" for today, else "Nov 29, HH:MM". */
export function clock(seconds: number, now: number = Date.now() / 1000): string {
  const date = new Date(seconds * 1000);
  const time = date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  if (new Date(now * 1000).toDateString() === date.toDateString()) return time;
  const day = date.toLocaleDateString([], { month: "short", day: "numeric" });
  return `${day}, ${date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`;
}

/** Unix seconds of GitHub's created_at ("2026-11-30T10:00:00Z"), or null. */
export function parseGitHubTime(value: string | null | undefined): number | null {
  if (!value) return null;
  const ms = Date.parse(value);
  return Number.isNaN(ms) ? null : ms / 1000;
}

export type Tone = "good" | "bad" | "warn" | "neutral";

/** How a finished runner's outcome is shown. */
export function outcomeTone(outcome: string): Tone {
  switch (outcome) {
    case "succeeded":
      return "good";
    case "failed":
    case "error":
      return "bad";
    case "canceled":
    case "cancelled":
    case "stopped":
    case "idle":
      return "warn";
    default:
      return "neutral";
  }
}

const OUTCOME_LABELS: Record<string, string> = {
  idle: "no job (idle)",
  error: "runner error",
  stopped: "stopped",
  finished: "finished",
};

export function outcomeLabel(outcome: string): string {
  return OUTCOME_LABELS[outcome] ?? outcome;
}

/** Lines that look like trouble, for highlighting in the log view. */
export function logTone(text: string): Tone {
  if (/\b(error|failed|cannot|could not|exiting|refused|expired)\b/i.test(text)) return "bad";
  if (/\b(warn(ing)?|skipped|not taken|retrying|no answer|stale|idle|no job)\b/i.test(text)) return "warn";
  if (/\b(completed with result: Succeeded|started runner|Running job)\b/.test(text)) return "good";
  return "neutral";
}
