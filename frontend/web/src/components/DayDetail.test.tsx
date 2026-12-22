import { describe, expect, it } from "vitest";
import { dropIsolatedNight, hourlyInUse, inUseExplanation, orgsInUse } from "./DayDetail";

describe("in use per device", () => {
  it("counts the same slots as the overview, for packets or organisations", () => {
    const packets = Array<number>(288).fill(300);           // background syncing in every slot
    const orgs = Array<number>(288).fill(2);
    for (let b = 7 * 12; b < 8 * 12; b++) orgs[b] = 15;     // real use 07:00-08:00
    expect(hourlyInUse(packets, 50, 5).reduce((a, b) => a + b, 0)).toBe(24 * 60);
    const byOrgs = hourlyInUse(orgs, 8, 5);
    expect(byOrgs[7]).toBe(60);
    expect(byOrgs.reduce((a, b) => a + b, 0)).toBe(60);
  });

  it("says which rule is used and why it falls back", () => {
    expect(inUseExplanation("orgs", 50, 8, "ok")).toContain("at least 8 different organisations");
    expect(inUseExplanation("orgs", 50, 8, "ok")).toContain("are not counted");
    expect(inUseExplanation("packets", 50, undefined, "off")).toContain("at least 50 packets");
    expect(inUseExplanation("packets", 50, 8, "outdated")).toContain("not been recomputed yet");
  });

  it("counts calls to bare addresses when the profile switches it on", () => {
    const orgs = Array<number>(288).fill(1);
    const hostless = Array<number>(288).fill(0);
    hostless[276] = 1500;                                    // a call at 23:00
    expect(orgsInUse(orgs, 8, hostless).reduce((a, b) => a + b, 0)).toBe(0);
    expect(orgsInUse(orgs, 8, hostless, 1000)[276]).toBe(1);
    expect(inUseExplanation("orgs", 50, 8, "ok", 1000)).toContain("count from 1000 such packets");
  });

  it("names devices with their own cutoff", () => {
    const text = inUseExplanation("orgs", 50, 6, "ok", undefined, { alex_laptop: 11 });
    expect(text).toContain("own cutoff");
    expect(text).toContain("11");
  });

  it("drops a laptop's lone slots at night, as the overview (laptop night rule)", () => {
    const at = (...hhmm: string[]) => {
      const s = Array<number>(288).fill(0);
      hhmm.forEach((t) => { s[(Number(t.slice(0, 2)) * 60 + Number(t.slice(3))) / 5] = 1; });
      return s;
    };
    const kept = (s: number[]) => s.flatMap((v, i) => (v ? [i] : []));
    expect(kept(dropIsolatedNight(at("01:00", "02:05", "02:10", "14:00"), 5))).toEqual([25, 26, 168]);
    expect(kept(dropIsolatedNight(at("05:55", "06:00"), 5))).toEqual([71, 72]);   // neighbour after 06:00 counts
    expect(kept(dropIsolatedNight(at("00:00"), 5))).toEqual([]);                  // no look into the day before
    const text = inUseExplanation("orgs", 50, 7, "ok", undefined, { alex_laptop: 7 }, ["alex_laptop"]);
    expect(text).toContain("For the laptop, a single 5 minutes between 00:00 and 06:00");
    const person = inUseExplanation("orgs", 50, 7, "ok", undefined, undefined, ["Device 2"]);
    expect(person).toContain("For Device 2,");
    expect(person).toContain("a device left on at night");     // not every listed device is a laptop
    expect(person).not.toContain("laptop");
    const desktop = inUseExplanation("orgs", 50, 7, "ok", undefined, undefined, ["family_desktop"]);
    expect(desktop).toContain("For family_desktop,");
    expect(desktop).not.toContain("laptop");
  });
});
