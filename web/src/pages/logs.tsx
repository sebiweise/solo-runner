import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "preact/hooks";
import type { LogLine } from "../api";
import { Badge, Dot } from "../components/ui";
import { clock, logTone, type Tone } from "../format";
import { useLogStream, type StreamState } from "../hooks";

type Source = "all" | "dispatcher" | "runner";

const STREAM_TONE: Record<StreamState, Tone> = { live: "good", connecting: "neutral", paused: "warn", offline: "bad" };

function download(lines: LogLine[]) {
  const text = lines
    .map((line) => {
      const fields = Object.entries(line.fields)
        .map(([key, value]) => ` ${key}=${value}`)
        .join("");
      return `${new Date(line.time * 1000).toISOString()} [${line.source}] ${line.text}${fields}`;
    })
    .join("\n");
  const url = URL.createObjectURL(new Blob([text + "\n"], { type: "text/plain" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = `solo-runner-${new Date().toISOString().replace(/[:.]/g, "-")}.log`;
  link.click();
  URL.revokeObjectURL(url);
}

export function LogsPage() {
  const [paused, setPaused] = useState(false);
  const [follow, setFollow] = useState(true);
  const [wrap, setWrap] = useState(true);
  const [query, setQuery] = useState("");
  const [source, setSource] = useState<Source>("all");
  const [slot, setSlot] = useState("all");
  const { lines, state, clear } = useLogStream(paused);
  const box = useRef<HTMLDivElement>(null);

  const slots = useMemo(
    () => [...new Set(lines.map((line) => line.fields.slot).filter((value): value is string => !!value))].sort(
        (a, b) => Number(a) - Number(b),
      ),
    [lines],
  );
  const shown = useMemo(() => {
    const needle = query.trim().toLowerCase();
    return lines.filter(
      (line) =>
        (source === "all" || line.source === source) &&
        (slot === "all" || line.fields.slot === slot) &&
        (!needle || line.text.toLowerCase().includes(needle)),
    );
  }, [lines, query, source, slot]);

  // Stay at the bottom while following; stop following when the user scrolls up.
  useLayoutEffect(() => {
    if (follow && box.current) box.current.scrollTop = box.current.scrollHeight;
  }, [shown, follow]);
  useEffect(() => {
    const element = box.current;
    if (!element) return;
    const onScroll = () => {
      const atBottom = element.scrollHeight - element.scrollTop - element.clientHeight < 24;
      setFollow(atBottom);
    };
    element.addEventListener("scroll", onScroll, { passive: true });
    return () => element.removeEventListener("scroll", onScroll);
  }, []);

  return (
    <div class="page logs-page">
      <div class="toolbar">
        <input
          type="search"
          placeholder="Filter lines…"
          value={query}
          onInput={(event) => setQuery(event.currentTarget.value)}
          aria-label="Filter lines"
        />
        <select value={source} onChange={(event) => setSource(event.currentTarget.value as Source)} aria-label="Source">
          <option value="all">All sources</option>
          <option value="dispatcher">Dispatcher</option>
          <option value="runner">Runner output</option>
        </select>
        <select value={slot} onChange={(event) => setSlot(event.currentTarget.value)} aria-label="Slot">
          <option value="all">All slots</option>
          {slots.map((value) => (
            <option key={value} value={value}>
              Slot {value}
            </option>
          ))}
        </select>
        <label class="toggle">
          <input type="checkbox" checked={wrap} onChange={(event) => setWrap(event.currentTarget.checked)} /> Wrap
        </label>
        <span class="spacer" />
        <Badge tone={STREAM_TONE[state]}>
          <Dot tone={STREAM_TONE[state]} pulse={state === "live"} /> {state}
        </Badge>
        <button type="button" onClick={() => setPaused(!paused)}>
          {paused ? "Resume" : "Pause"}
        </button>
        <button type="button" onClick={clear}>
          Clear
        </button>
        <button type="button" onClick={() => download(shown)} disabled={shown.length === 0}>
          Download
        </button>
      </div>
      <div ref={box} class={`logbox${wrap ? " wrap" : ""}`} role="log" aria-live="off">
        {shown.length === 0 ? (
          <p class="empty">{lines.length === 0 ? "No log lines yet." : "No line matches the filter."}</p>
        ) : (
          shown.map((line) => (
            <div key={line.seq} class={`logline src-${line.source} tone-${logTone(line.text)}`}>
              <span class="log-time">{clock(line.time)}</span>
              <span class="log-slot">{line.fields.slot !== undefined ? `#${line.fields.slot}` : ""}</span>
              <span class="log-text">
                {line.text}
                {Object.entries(line.fields)
                  .filter(([key]) => key !== "slot")
                  .map(([key, value]) => (
                    <span key={key} class="log-field">
                      {" "}
                      {key}={value}
                    </span>
                  ))}
              </span>
            </div>
          ))
        )}
      </div>
      {!follow ? (
        <button
          type="button"
          class="jump"
          onClick={() => {
            setFollow(true);
          }}
        >
          ↓ Jump to newest
        </button>
      ) : null}
      <p class="muted small">
        Only lines since the container started, at most WEBUI_LOG_LINES. Older lines: <code>docker logs</code>.
      </p>
    </div>
  );
}
