import type { ComponentChildren } from "preact";
import type { Level } from "../api";
import type { Tone } from "../format";

export function Panel(props: {
  title: string;
  aside?: ComponentChildren;
  children: ComponentChildren;
  class?: string;
}) {
  return (
    <section class={`panel ${props.class ?? ""}`}>
      <header class="panel-head">
        <h2>{props.title}</h2>
        {props.aside ? <div class="panel-aside">{props.aside}</div> : null}
      </header>
      <div class="panel-body">{props.children}</div>
    </section>
  );
}

export function Badge(props: { tone?: Tone; children: ComponentChildren; title?: string }) {
  return (
    <span class={`badge tone-${props.tone ?? "neutral"}`} title={props.title}>
      {props.children}
    </span>
  );
}

export function Dot(props: { tone: Tone; pulse?: boolean }) {
  return <span class={`dot tone-${props.tone}${props.pulse ? " pulse" : ""}`} aria-hidden="true" />;
}

export function Stat(props: { label: string; value: ComponentChildren; sub?: ComponentChildren; tone?: Tone }) {
  return (
    <div class={`stat tone-${props.tone ?? "neutral"}`}>
      <div class="stat-label">{props.label}</div>
      <div class="stat-value">{props.value}</div>
      {props.sub ? <div class="stat-sub">{props.sub}</div> : null}
    </div>
  );
}

/** A horizontal bar; `value` between 0 and 1. SVG, so no inline style is needed (CSP). */
export function Meter(props: { value: number; tone?: Tone; label: string }) {
  const width = Math.max(0, Math.min(1, props.value)) * 100;
  return (
    <svg class={`meter tone-${props.tone ?? "neutral"}`} viewBox="0 0 100 6" preserveAspectRatio="none" role="img">
      <title>{props.label}</title>
      <rect class="meter-track" x="0" y="0" width="100" height="6" rx="3" />
      <rect class="meter-fill" x="0" y="0" width={width} height="6" rx="3" />
    </svg>
  );
}

export function Empty(props: { children: ComponentChildren }) {
  return <p class="empty">{props.children}</p>;
}

export function Labels(props: { labels: string[] }) {
  return (
    <span class="labels">
      {props.labels.map((label) => (
        <code key={label} class="label">
          {label}
        </code>
      ))}
    </span>
  );
}

export const LEVEL_TONE: Record<Level, Tone> = { error: "bad", warning: "warn", info: "neutral", ok: "good" };

export function ErrorNote(props: { error: string | null }) {
  if (!props.error) return null;
  return (
    <div class="error-note" role="alert">
      Cannot reach solo-runner: {props.error}. Retrying…
    </div>
  );
}
