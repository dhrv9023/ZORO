import { describe, expect, it } from "vitest";

import { formatBytes, formatDuration, formatPercent } from "./format";

describe("format", () => {
  it("formats bytes", () => {
    expect(formatBytes(0)).toBe("0 B");
    expect(formatBytes(512)).toBe("512 B");
    expect(formatBytes(1536)).toBe("1.5 KB");
    expect(formatBytes(16 * 1024 ** 3)).toBe("16.0 GB");
  });

  it("formats durations", () => {
    expect(formatDuration(59)).toBe("0m");
    expect(formatDuration(3_660)).toBe("1h 1m");
    expect(formatDuration(90_000)).toBe("1d 1h");
  });

  it("clamps percentages", () => {
    expect(formatPercent(42.6)).toBe("43%");
    expect(formatPercent(120)).toBe("100%");
    expect(formatPercent(-3)).toBe("0%");
  });
});
