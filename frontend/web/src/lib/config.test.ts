import { describe, expect, it } from "vitest";
import type { Config, Timeline } from "../api";
import { configFor, countsWhen } from "./config";

const mf = (lo: number, mid: number, hi: number, invert = false) => ({ type: "tri", lo, mid, hi, invert });
const spec = { x: { w: 1, mf: mf(0, 1, 1) } };
const obs = (scored: boolean) => ({ level: "partial", observes: "", cannot: "", caveats: [], scored });
const base = { core: ["C2"], criteria: { C1: spec, C4: spec, C6: {} },
  observability: { C1: obs(true), C4: obs(true), C6: obs(false) } } as unknown as Config;

describe("configFor", () => {
  it("takes the criteria, the core criteria and what is scored from the person's timeline", () => {
    const tl = { criteria: { C1: spec, C4: spec, C6: spec }, gate: { params: { core: ["C1", "C2"] } } } as unknown as Timeline;
    const cfg = configFor(base, tl);
    expect(cfg.criteria.C6).toBe(spec);
    expect(cfg.core).toEqual(["C1", "C2"]);
    expect(cfg.observability!.C6.scored).toBe(true);
    expect(base.observability!.C6.scored).toBe(false);      // the original is not changed
  });
  it("is the thesis's configuration before a person is loaded, and has no table for a person's own login", () => {
    expect(configFor(base, null)).toBe(base);
    const person = { ...base, observability: undefined } as Config;
    expect(configFor(person, { criteria: base.criteria, gate: { params: { core: ["C2"] } } } as unknown as Timeline).observability).toBeUndefined();
  });
});

describe("countsWhen", () => {
  it("reads the side that counts from the band's open end and invert", () => {
    expect(countsWhen(mf(72, 165, 1e9))).toBe("high");
    expect(countsWhen(mf(-1e9, 4, 5))).toBe("low");
    expect(countsWhen(mf(20, 80, 80))).toBe("high");        // the thesis's closed bands
    expect(countsWhen(mf(20, 80, 80, true))).toBe("low");
    expect(countsWhen(undefined)).toBe("high");
  });
});
