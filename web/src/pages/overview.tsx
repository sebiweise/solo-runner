import { Fragment } from "preact";
import type { Check, Slot, Status } from "../api";
import { Badge, Dot, Empty, LEVEL_TONE, Meter, Panel, Stat } from "../components/ui";
import { ago, bytes, duration, parseGitHubTime, type Tone } from "../format";

const STATE_LABEL: Record<Slot["state"], string> = {
  registering: "registering",
  waiting: "waiting for job",
  running: "running",
};
const STATE_TONE: Record<Slot["state"], Tone> = { registering: "neutral", waiting: "warn", running: "good" };

function SlotRow(props: { slot: Slot; now: number; idleTimeout: number }) {
  const { slot, now } = props;
  const since = slot.job_started_at ?? slot.started_at;
  const queued = parseGitHubTime(slot.queued_at);
  return (
    <li class="slot">
      <span class="slot-index">#{slot.index}</span>
      <div class="slot-main">
        <div class="slot-title">
          <strong>{slot.repo}</strong>
          {slot.job ? <span class="muted"> · {slot.job}</span> : null}
        </div>
        <div class="slot-meta mono">{slot.runner || "registering runner…"}</div>
      </div>
      <Badge tone={STATE_TONE[slot.state]}>
        <Dot tone={STATE_TONE[slot.state]} pulse={slot.state === "running"} /> {STATE_LABEL[slot.state]}
      </Badge>
      <div class="slot-time mono" title={queued ? `queued ${duration(since - queued)} before the runner started` : ""}>
        {duration(now - since)}
        {slot.state === "waiting" ? (
          <span class="muted"> / {duration(props.idleTimeout)}</span>
        ) : null}
      </div>
    </li>
  );
}

function Slots(props: { status: Status; now: number }) {
  const { slots, idle_timeout } = props.status;
  const free = Array.from({ length: slots.free }, (_, index) => index);
  return (
    <Panel title="Slots" aside={`${slots.busy} of ${slots.max} in use`}>
      <ul class="slots">
        {slots.items.map((slot) => (
          <SlotRow key={slot.index} slot={slot} now={props.now} idleTimeout={idle_timeout} />
        ))}
        {free.map((index) => (
          <li key={`free-${index}`} class="slot free">
            <span class="slot-index">–</span>
            <div class="slot-main muted">free</div>
          </li>
        ))}
      </ul>
    </Panel>
  );
}

function Problems(props: { checks: Check[] | null }) {
  if (props.checks === null) return null;
  const problems = props.checks.filter((check) => check.level === "error" || check.level === "warning");
  return (
    <Panel
      title="Problems"
      aside={
        <a href="#/health" class="link">
          All checks →
        </a>
      }
    >
      {problems.length === 0 ? (
        <Empty>
          <Dot tone="good" /> Nothing to fix.
        </Empty>
      ) : (
        <ul class="checks compact">
          {problems.slice(0, 5).map((check) => (
            <li key={check.id} class={`check tone-${LEVEL_TONE[check.level]}`}>
              <Dot tone={LEVEL_TONE[check.level]} />
              <div>
                <div class="check-title">{check.title}</div>
                {check.detail ? <div class="check-detail">{check.detail}</div> : null}
              </div>
            </li>
          ))}
          {problems.length > 5 ? <li class="muted">and {problems.length - 5} more</li> : null}
        </ul>
      )}
    </Panel>
  );
}

function Queue(props: { status: Status }) {
  const waiting = props.status.repos.filter((repo) => repo.queued > 0);
  return (
    <Panel title="Waiting jobs" aside={props.status.mode === "scaleset" ? "assigned, no runner yet" : "last scan"}>
      {waiting.length === 0 ? (
        <Empty>No matching job is waiting.</Empty>
      ) : (
        <ul class="bars">
          {waiting
            .sort((a, b) => b.queued - a.queued)
            .map((repo) => (
              <li key={repo.name}>
                <span class="bars-name">{repo.name}</span>
                <span class="bars-value mono">{repo.queued}</span>
              </li>
            ))}
        </ul>
      )}
      {props.status.mismatched.length > 0 ? (
        <p class="note tone-warn">
          {props.status.mismatched.length} queued job(s) not taken because of their labels.{" "}
          <a href="#/repos" class="link">
            Details
          </a>
        </p>
      ) : null}
    </Panel>
  );
}

function Host(props: { status: Status }) {
  const { host } = props.status;
  const memory = host.memory;
  const memTotal = memory.container_limit ?? memory.total ?? null;
  const memUsed =
    memory.container_limit != null
      ? memory.container_used ?? null
      : memory.total != null && memory.available != null
        ? memory.total - memory.available
        : null;
  return (
    <Panel title="Host" aside={host.hostname}>
      <dl class="facts">
        {host.load ? (
          <>
            <dt>Load</dt>
            <dd class="mono">
              {host.load.map((value) => value.toFixed(2)).join("  ")}
              {host.cpus ? <span class="muted"> · {host.cpus} CPUs</span> : null}
            </dd>
          </>
        ) : null}
        {memTotal != null && memUsed != null ? (
          <>
            <dt>Memory{memory.container_limit != null ? " (container)" : ""}</dt>
            <dd>
              <Meter value={memUsed / memTotal} tone={memUsed / memTotal > 0.9 ? "bad" : "neutral"} label="memory" />
              <span class="mono">
                {bytes(memUsed)} / {bytes(memTotal)}
              </span>
            </dd>
          </>
        ) : null}
        {host.disks.map((disk) => {
          const used = 1 - disk.free / disk.total;
          return (
            <Fragment key={disk.path}>
              <dt title={disk.path}>{disk.label}</dt>
              <dd>
                <Meter value={used} tone={used > 0.95 ? "bad" : used > 0.9 ? "warn" : "neutral"} label={disk.path} />
                <span class="mono">{bytes(disk.free)} free</span>
              </dd>
            </Fragment>
          );
        })}
      </dl>
    </Panel>
  );
}

export function OverviewPage(props: { status: Status | null; checks: Check[] | null; now: number }) {
  const { status, now } = props;
  if (!status) return <Empty>Loading…</Empty>;
  const rate = status.github.rate_limit;
  const rateShare = rate?.remaining != null && rate.limit ? rate.remaining / rate.limit : null;
  const busyShare = status.slots.max ? status.slots.busy / status.slots.max : 0;
  const scanAge = status.last_full_scan_at ? now - status.last_full_scan_at : null;

  return (
    <div class="page">
      <div class="stats">
        <Stat
          label="Slots in use"
          value={
            <>
              {status.slots.busy}
              <span class="muted">/{status.slots.max}</span>
            </>
          }
          sub={<Meter value={busyShare} tone={busyShare >= 1 ? "warn" : "good"} label="slots in use" />}
        />
        <Stat
          label="Waiting jobs"
          value={status.queued_total}
          tone={status.queued_total > 0 ? "warn" : "neutral"}
          sub={`${status.repos.length} repos served`}
        />
        <Stat
          label="Jobs since start"
          value={status.totals.jobs_finished}
          sub={
            <>
              {status.totals.runners_idle} idle · {status.totals.runner_errors} errors
            </>
          }
          tone={status.totals.runner_errors > 0 ? "bad" : "neutral"}
        />
        <Stat
          label="API rate limit"
          value={rate?.remaining != null ? rate.remaining.toLocaleString() : "–"}
          sub={rate?.reset ? `resets ${ago(rate.reset, now)}` : status.github.auth === "app" ? "GitHub App" : "token"}
          tone={rateShare != null && rateShare < 0.1 ? "bad" : "neutral"}
        />
        <Stat
          label="Last full scan"
          value={scanAge != null ? ago(status.last_full_scan_at, now) : "–"}
          sub={`every ${status.poll_interval}s`}
          tone={scanAge != null && scanAge > status.poll_interval * 4 + 60 ? "warn" : "neutral"}
        />
      </div>
      <div class="grid">
        <Slots status={status} now={now} />
        <Problems checks={props.checks} />
        <Queue status={status} />
        <Host status={status} />
      </div>
    </div>
  );
}
