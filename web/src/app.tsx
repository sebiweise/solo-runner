import { useEffect, useState } from "preact/hooks";
import type { Check, Status } from "./api";
import { Dot, ErrorNote } from "./components/ui";
import { ago, duration } from "./format";
import { useNow, usePoll } from "./hooks";
import { HealthPage } from "./pages/health";
import { HistoryPage } from "./pages/history";
import { LogsPage } from "./pages/logs";
import { OverviewPage } from "./pages/overview";
import { ReposPage } from "./pages/repos";

const PAGES = [
  { id: "overview", label: "Overview" },
  { id: "repos", label: "Repos" },
  { id: "history", label: "History" },
  { id: "logs", label: "Logs" },
  { id: "health", label: "Health" },
] as const;

type PageId = (typeof PAGES)[number]["id"];

// Hash routes (#/logs): no server-side routing needed, and they work under
// any sub-path a reverse proxy puts the UI.
function readPage(): PageId {
  const id = window.location.hash.replace(/^#\/?/, "");
  return PAGES.some((page) => page.id === id) ? (id as PageId) : "overview";
}

function useHashPage(): PageId {
  const [page, setPage] = useState<PageId>(readPage);
  useEffect(() => {
    const onChange = () => setPage(readPage());
    window.addEventListener("hashchange", onChange);
    return () => window.removeEventListener("hashchange", onChange);
  }, []);
  return page;
}

export function App() {
  const page = useHashPage();
  const status = usePoll<Status>("status", 5000);
  const checks = usePoll<Check[]>("checks", 15000);
  const now = useNow();

  useEffect(() => {
    const label = PAGES.find((entry) => entry.id === page)?.label;
    document.title = `${label} · solo-runner`;
  }, [page]);

  const problems = (checks.data ?? []).filter((check) => check.level === "error" || check.level === "warning");
  const worst = problems.some((check) => check.level === "error")
    ? "bad"
    : problems.length > 0
      ? "warn"
      : "good";
  const s = status.data;
  const offline = status.error !== null;

  return (
    <div class="shell">
      <header class="topbar">
        <a class="brand" href="#/">
          <img src="./favicon.svg" alt="" width="22" height="22" />
          <span>solo-runner</span>
          {s ? <span class="version">{s.version}</span> : null}
        </a>
        <nav class="tabs" aria-label="Pages">
          {PAGES.map((entry) => (
            <a
              key={entry.id}
              href={`#/${entry.id}`}
              class={entry.id === page ? "tab active" : "tab"}
              aria-current={entry.id === page ? "page" : undefined}
            >
              {entry.label}
              {entry.id === "health" && problems.length > 0 ? (
                <span class={`count tone-${worst}`}>{problems.length}</span>
              ) : null}
            </a>
          ))}
        </nav>
        <div class="topbar-status" title={offline ? status.error ?? "" : "Connected"}>
          <Dot tone={offline ? "bad" : worst} pulse={!offline && s !== null && s.slots.busy > 0} />
          <span>
            {offline
              ? "offline"
              : s
                ? `${s.draining ? (s.slots.busy > 0 ? "draining · " : "drained · ") : ""}${s.slots.busy}/${s.slots.max} busy · up ${duration(now - s.started_at)}`
                : "connecting…"}
          </span>
        </div>
      </header>

      <main class="content">
        <ErrorNote error={status.error} />
        {page === "overview" && <OverviewPage status={s} checks={checks.data} now={now} />}
        {page === "repos" && <ReposPage status={s} />}
        {page === "history" && <HistoryPage now={now} />}
        {page === "logs" && <LogsPage />}
        {page === "health" && <HealthPage checks={checks.data} error={checks.error} />}
      </main>

      <footer class="footer">
        {s ? (
          <>
            <span>
              {s.mode === "scaleset" ? "scale set mode" : "poll mode"} ·{" "}
              {s.isolation === "container" ? "a container per job" : "jobs in this container"} · {s.host.hostname}
            </span>
            <span>
              last full scan {ago(s.last_full_scan_at, now)} · updated {ago(status.updatedAt, now)}
            </span>
          </>
        ) : null}
      </footer>
    </div>
  );
}
