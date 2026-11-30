import type { Check, ConfigView } from "../api";
import { Badge, Dot, Empty, ErrorNote, LEVEL_TONE, Labels, Panel } from "../components/ui";
import { usePoll } from "../hooks";

function CheckList(props: { checks: Check[] }) {
  return (
    <ul class="checks">
      {props.checks.map((check) => (
        <li key={check.id} class={`check tone-${LEVEL_TONE[check.level]}`}>
          <Dot tone={LEVEL_TONE[check.level]} />
          <div>
            <div class="check-title">
              {check.title} <span class="check-level">{check.level}</span>
            </div>
            {check.detail ? <div class="check-detail">{check.detail}</div> : null}
            {check.hint ? <div class="check-hint">{check.hint}</div> : null}
          </div>
        </li>
      ))}
    </ul>
  );
}

function value(raw: string | number | boolean) {
  if (raw === "" || raw === null) return <span class="muted">–</span>;
  return <code>{String(raw)}</code>;
}

export function HealthPage(props: { checks: Check[] | null; error: string | null }) {
  const config = usePoll<ConfigView>("config", 60000);
  return (
    <div class="page">
      <ErrorNote error={props.error} />
      <Panel title="Checks" aside="refreshed every 15 s">
        {props.checks === null ? <Empty>Loading…</Empty> : <CheckList checks={props.checks} />}
        <p class="muted small">
          Invalid settings stop solo-runner before this page can start; those errors are in <code>docker logs</code>.
        </p>
      </Panel>

      <Panel title="Settings" aside="secrets are never shown">
        {config.data === null ? (
          <Empty>Loading…</Empty>
        ) : (
          <>
            <div class="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Variable</th>
                    <th>Value</th>
                    <th>Source</th>
                  </tr>
                </thead>
                <tbody>
                  {config.data.settings.map((setting) => (
                    <tr key={setting.name}>
                      <td class="mono">{setting.name}</td>
                      <td class="wrap">{value(setting.value)}</td>
                      <td>
                        {setting.source === "env" ? <Badge tone="good">.env</Badge> : <span class="muted">default</span>}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <p class="muted small">
              Runner labels: <Labels labels={config.data.runner_labels} />
            </p>
          </>
        )}
      </Panel>

      {config.data && config.data.repo_settings.length > 0 ? (
        <Panel title="Settings per repo" aside="CONFIG_FILE, first match wins">
          <div class="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Pattern</th>
                  <th>Labels</th>
                  <th>max_concurrent</th>
                </tr>
              </thead>
              <tbody>
                {config.data.repo_settings.map((entry) => (
                  <tr key={entry.pattern}>
                    <td class="mono">{entry.pattern}</td>
                    <td>{entry.labels ? <Labels labels={entry.labels} /> : <span class="muted">LABELS</span>}</td>
                    <td class="mono">{entry.max_concurrent ?? <span class="muted">–</span>}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Panel>
      ) : null}
    </div>
  );
}
