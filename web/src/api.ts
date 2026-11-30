// The JSON the dispatcher serves under api/. The types are generated from
// solo_runner/webui/schema.py into api.gen.ts; change them there.
export type * from "./api.gen";

/** Relative URLs, so the UI works under any path a reverse proxy puts it. */
export async function getJSON<T>(path: string, signal?: AbortSignal): Promise<T> {
  const response = await fetch(`api/${path}`, { signal, headers: { Accept: "application/json" } });
  if (!response.ok) {
    throw new Error(`api/${path}: HTTP ${response.status}`);
  }
  return (await response.json()) as T;
}
