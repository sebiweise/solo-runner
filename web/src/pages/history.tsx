import type { HistoryEntry } from "../api";
import { Badge, Empty, ErrorNote, Panel } from "../components/ui";
import { clock, duration, outcomeLabel, outcomeTone, parseGitHubTime } from "../format";
import { usePoll } from "../hooks";

export function HistoryPage(props: { now: number }) {
  const history = usePoll<HistoryEntry[]>("history", 10000);
  const entries = history.data;
  return (
    <div class="page">
      <ErrorNote error={history.error} />
      <Panel title="Finished runners" aside="since the container started, last 100">
        {entries === null ? (
          <Empty>Loading…</Empty>
        ) : entries.length === 0 ? (
          <Empty>No runner has finished yet.</Empty>
        ) : (
          <div class="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Finished</th>
                  <th>Repo</th>
                  <th>Job</th>
                  <th>Outcome</th>
                  <th class="num" title="From the job being queued to the runner being started">
                    Waited
                  </th>
                  <th class="num">Ran</th>
                  <th>Runner</th>
                </tr>
              </thead>
              <tbody>
                {entries.map((entry) => {
                  const queued = parseGitHubTime(entry.queued_at);
                  return (
                    <tr key={`${entry.runner}-${entry.finished_at}`}>
                      <td class="mono nowrap">{clock(entry.finished_at, props.now)}</td>
                      <td>{entry.repo}</td>
                      <td>{entry.job || <span class="muted">–</span>}</td>
                      <td>
                        <Badge tone={outcomeTone(entry.outcome)}>{outcomeLabel(entry.outcome)}</Badge>
                      </td>
                      <td class="num mono">{queued ? duration(entry.started_at - queued) : "–"}</td>
                      <td class="num mono">
                        {entry.job_started_at ? duration(entry.finished_at - entry.job_started_at) : "–"}
                      </td>
                      <td class="mono small muted">{entry.runner || "–"}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </Panel>
    </div>
  );
}
