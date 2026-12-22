import { describe, expect, it } from "vitest";
import { fmtMetric, metricName, readable, visitText } from "./metrics";

describe("metric names", () => {
  it("never shows a code", () => {
    expect(readable("C4_F9_SomeNewMetricMin")).toBe("Some new metric (min)");
    expect(readable("F2_night_Use2Gaps_x")).toBe("Night use2 gaps x");
    expect(metricName("C9_F1_CrisisLineHits", { metric_labels: { C9_F1_CrisisLineHits: "Crisis-line sites" } })).toBe("Crisis-line sites");
    expect(metricName("C9_F12_NewThing", { metric_labels: {} })).toBe("New thing");
  });
  it("shows a time of day as a clock time, other values as numbers", () => {
    expect(fmtMetric("C6_F8_FirstActivityMin", 641)).toBe("10:41");
    expect(fmtMetric("C4_F1_OnsetDelayFrom2200Min", 321)).toBe(fmtMetric("x", 321));
    expect(fmtMetric("C6_F8_FirstActivityMin", null)).toBe(fmtMetric("x", null));
  });
  it("describes visits, not packets", () => {
    expect(visitText({ visits: 2, starts: ["23:40", "23:58"], minutes: 3 })).toBe("2 visits (23:40, 23:58), about 3 min");
    expect(visitText({ visits: 1, starts: ["09:00"], minutes: 1 })).toBe("1 visit (09:00), about 1 min");
    expect(visitText(null)).toBe("no visits");
  });
});
