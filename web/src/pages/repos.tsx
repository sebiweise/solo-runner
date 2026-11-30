import type { Status } from "../api";
import { Badge, Empty, Labels, Panel } from "../components/ui";

export function ReposPage(props: { status: Status | null }) {
  const status = props.status;
  if (!status) return <Empty>Loading…</Empty>;
  return (
    <div class="page">
      <Panel title="Served repos" aside={`${status.repos.length} repos`}>
        {status.repos.length === 0 ? (
          <Empty>No repo is served. See Health for why.</Empty>
        ) : (
          <div class="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Repo</th>
                  <th>Runner labels</th>
                  <th class="num">Waiting</th>
                  <th class="num">Running</th>
                  <th class="num" title="Jobs whose runner exited after running them">
                    Jobs
                  </th>
                  <th class="num" title="Runners removed after IDLE_TIMEOUT without a job">
                    Idle
                  </th>
                  <th class="num">Errors</th>
                  <th>Limit</th>
                  <th>Status</th>
                </tr>
              </thead>
              <tbody>
                {status.repos.map((repo) => (
                  <tr key={repo.name}>
                    <td>
                      <strong>{repo.name}</strong>
                      {repo.settings_from ? (
                        <div class="muted small">config file: {repo.settings_from}</div>
                      ) : null}
                    </td>
                    <td>
                      <Labels labels={repo.labels} />
                    </td>
                    <td class="num mono">{repo.queued || <span class="muted">0</span>}</td>
                    <td class="num mono">{repo.active || <span class="muted">0</span>}</td>
                    <td class="num mono">{repo.jobs_finished}</td>
                    <td class="num mono">{repo.runners_idle}</td>
                    <td class="num mono">
                      {repo.runner_errors ? <Badge tone="bad">{repo.runner_errors}</Badge> : <span class="muted">0</span>}
                    </td>
                    <td class="mono">{repo.max_concurrent ?? <span class="muted">–</span>}</td>
                    <td>
                      {repo.error ? (
                        <Badge tone="bad" title={repo.error.message}>
                          no answer
                        </Badge>
                      ) : (
                        <Badge tone="good">ok</Badge>
                      )}
                      {repo.error ? <div class="muted small wrap">{repo.error.message}</div> : null}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Panel>

      <Panel title="Queued jobs not taken" aside="their labels do not fit this host">
        {status.mismatched.length === 0 ? (
          <Empty>None. Every queued job that asks for a self-hosted runner fits.</Empty>
        ) : (
          <div class="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Repo</th>
                  <th>Workflow / job</th>
                  <th>runs-on</th>
                  <th>Why</th>
                </tr>
              </thead>
              <tbody>
                {status.mismatched.map((job) => (
                  <tr key={`${job.repo}/${job.run}/${job.job}`}>
                    <td>{job.repo}</td>
                    <td>
                      {job.run} / {job.job}
                    </td>
                    <td>
                      <Labels labels={job.labels} />
                    </td>
                    <td class="wrap">{job.reason}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Panel>

      {status.skipped_public.length > 0 ? (
        <Panel title="Skipped public repos" aside="ALLOW_PUBLIC_REPOS=false">
          <p class="muted">
            A pull request from a fork could run code on this host, so these are not served (README, Security).
          </p>
          <Labels labels={status.skipped_public} />
        </Panel>
      ) : null}
    </div>
  );
}
