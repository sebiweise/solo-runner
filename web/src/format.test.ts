import { describe, expect, it } from "vitest";
import { ago, bytes, duration, logTone, outcomeTone, parseGitHubTime } from "./format";

describe("duration", () => {
  it("picks the two largest units", () => {
    expect(duration(0)).toBe("0s");
    expect(duration(45.9)).toBe("45s");
    expect(duration(252)).toBe("4m 12s");
    expect(duration(2 * 3600 + 5 * 60)).toBe("2h 05m");
    expect(duration(3 * 86400 + 4 * 3600)).toBe("3d 4h");
    expect(duration(-5)).toBe("0s");
  });
});

describe("ago", () => {
  it("is relative to now", () => {
    expect(ago(null, 100)).toBe("never");
    expect(ago(99, 100)).toBe("just now");
    expect(ago(40, 100)).toBe("1m ago");
    expect(ago(100 + 180, 100)).toBe("in 3m");
  });
});

describe("bytes", () => {
  it("uses binary units", () => {
    expect(bytes(undefined)).toBe("–");
    expect(bytes(512)).toBe("512 B");
    expect(bytes(1536)).toBe("1.5 KiB");
    expect(bytes(20 * 1024 ** 3)).toBe("20 GiB");
  });
});

describe("parseGitHubTime", () => {
  it("reads created_at", () => {
    expect(parseGitHubTime("2026-11-30T10:00:00Z")).toBe(Date.UTC(2026, 10, 30, 10) / 1000);
    expect(parseGitHubTime("")).toBeNull();
    expect(parseGitHubTime("t")).toBeNull();
  });
});

describe("tones", () => {
  it("colours outcomes and log lines", () => {
    expect(outcomeTone("succeeded")).toBe("good");
    expect(outcomeTone("failed")).toBe("bad");
    expect(outcomeTone("idle")).toBe("warn");
    expect(outcomeTone("finished")).toBe("neutral");
    expect(logTone("me/a: could not remove runner x")).toBe("bad");
    expect(logTone("me/b: queued job 'CI / gpu' not taken")).toBe("warn");
    expect(logTone("2026-11-30 10:00:00Z: Running job: build")).toBe("good");
    expect(logTone("serving 3 repos")).toBe("neutral");
  });
});
