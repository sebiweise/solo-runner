import { useCallback, useEffect, useRef, useState } from "preact/hooks";
import { getJSON, type LogLine, type LogPage } from "./api";

export interface Polled<T> {
  data: T | null;
  error: string | null;
  /** Unix seconds of the last successful answer. */
  updatedAt: number | null;
  refresh: () => void;
}

/** GET api/<path> now and every `intervalMs`; paused while the tab is hidden. */
export function usePoll<T>(path: string, intervalMs: number): Polled<T> {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [updatedAt, setUpdatedAt] = useState<number | null>(null);
  const [tick, setTick] = useState(0);
  const refresh = useCallback(() => setTick((n) => n + 1), []);

  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    let controller: AbortController | undefined;
    let stopped = false;

    const load = async () => {
      if (document.hidden) {
        timer = setTimeout(load, intervalMs);
        return;
      }
      // A tab that becomes visible loads at once, maybe while a request is
      // still under way. Only the newest one goes on and sets the next timer;
      // otherwise each of them would keep polling.
      controller?.abort();
      const own = new AbortController();
      controller = own;
      try {
        const answer = await getJSON<T>(path, own.signal);
        if (own.signal.aborted) return;
        setData(answer);
        setError(null);
        setUpdatedAt(Date.now() / 1000);
      } catch (err) {
        if (stopped || own.signal.aborted) return;
        setError(err instanceof Error ? err.message : String(err));
      }
      if (!stopped) timer = setTimeout(load, intervalMs);
    };
    const onVisible = () => {
      if (!document.hidden) {
        clearTimeout(timer);
        void load();
      }
    };

    void load();
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      stopped = true;
      clearTimeout(timer);
      controller?.abort();
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [path, intervalMs, tick]);

  return { data, error, updatedAt, refresh };
}

/** Seconds since the epoch, updated every `intervalMs` (for running timers). */
export function useNow(intervalMs = 1000): number {
  const [now, setNow] = useState(Date.now() / 1000);
  useEffect(() => {
    const id = setInterval(() => setNow(Date.now() / 1000), intervalMs);
    return () => clearInterval(id);
  }, [intervalMs]);
  return now;
}

/** Milliseconds until a log stream that the server refused is opened again. */
const STREAM_RETRY = 5000;

export type StreamState = "connecting" | "live" | "paused" | "offline";

/**
 * The log buffer, then new lines as they come (server-sent events). The
 * browser reconnects on its own and sends Last-Event-ID, so no line is lost.
 */
export function useLogStream(paused: boolean, keep = 5000) {
  const [lines, setLines] = useState<LogLine[]>([]);
  const [state, setState] = useState<StreamState>("connecting");
  const lastSeq = useRef(0);
  const pending = useRef<LogLine[]>([]);

  useEffect(() => {
    if (paused) {
      setState("paused");
      return;
    }
    let source: EventSource | undefined;
    let flush: ReturnType<typeof setInterval> | undefined;
    let retry: ReturnType<typeof setTimeout> | undefined;
    let closed = false;

    const start = async () => {
      setState("connecting");
      if (lastSeq.current === 0) {
        try {
          const page = await getJSON<LogPage>("logs");
          if (closed) return;
          setLines(page.lines.slice(-keep));
          lastSeq.current = page.lines.at(-1)?.seq ?? page.last_seq;
        } catch {
          // The stream below reports the failure.
        }
      }
      if (closed) return;
      const open = () => {
        const stream = new EventSource(`api/logs/stream?after=${lastSeq.current}`);
        source = stream;
        stream.onopen = () => setState("live");
        stream.onerror = () => {
          setState("offline");
          // The browser reconnects after a lost connection, but gives up for
          // good when the answer is an error: a reverse proxy's 502 while
          // solo-runner restarts, or 503 for too many streams.
          if (stream.readyState === EventSource.CLOSED) retry = setTimeout(open, STREAM_RETRY);
        };
        stream.onmessage = (event: MessageEvent<string>) => {
          const line = JSON.parse(event.data) as LogLine;
          lastSeq.current = line.seq;
          pending.current.push(line);
        };
      };
      open();
      // Batch updates: a busy runner prints hundreds of lines a second.
      flush = setInterval(() => {
        if (pending.current.length === 0) return;
        const batch = pending.current;
        pending.current = [];
        setLines((current) => [...current, ...batch].slice(-keep));
      }, 250);
    };

    void start();
    return () => {
      closed = true;
      source?.close();
      clearTimeout(retry);
      clearInterval(flush);
    };
  }, [paused, keep]);

  const clear = useCallback(() => setLines([]), []);
  return { lines, state, clear };
}
