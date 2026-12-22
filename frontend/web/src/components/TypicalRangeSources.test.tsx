import { render, screen } from "@testing-library/react";
import type { Observed, ObservedTrack } from "../api";
import { shortCitation, TypicalRangeSources } from "./TypicalRangeSources";

const norms = {
  sources: { m14: { citation: "Maslowsky J, Ozer EJ (2014)", url: "https://example.org/m14", population: "US Add Health, ages 13-32", method: "self-report" } },
  entries: [
    { id: "m14_dur", source: "m14", track: "quiet_hours", stat: "mean_sd_by_age", unit: "h", label: "sleep duration by age",
      location: "Table 2", proxy_note: "The quiet window is only an upper bound for the time asleep." },
    { id: "ctx", source: "m14", track: null, stat: "median", unit: "SRI", label: "Sleep Regularity Index", location: "", proxy_note: "" },
  ],
  age_bands: ["15-18", "19-24"], age_band: "15-18",
};
const tracks = [{ key: "quiet_hours", label: "Quiet window (hours)" }] as ObservedTrack[];

describe("TypicalRangeSources", () => {
  beforeEach(() => { vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify(norms)))); });
  afterEach(() => { vi.unstubAllGlobals(); });

  it("explains usual vs typical, names the range in use and lists the published norms with their sources", async () => {
    const reference = { source: "pooled", label: "typical (other people's usual weeks)", n_people: 2, n_days: 28, people: ["Maria", "Carl"] } as Observed["reference"];
    render(<TypicalRangeSources reference={reference} tracks={tracks} scripted />);
    expect(screen.getByText("Usual")).toBeTruthy();
    expect(screen.getByText("Typical")).toBeTruthy();
    expect(screen.getByText(/typical \(other people's usual weeks\): 2 people, 28 days\./)).toBeTruthy();
    const links = await screen.findAllByRole("link", { name: "Maslowsky et al. 2014" });   // short, one line per entry
    expect(links.map((l) => l.getAttribute("href"))).toEqual(["https://example.org/m14", "https://example.org/m14"]);
    expect(links[0].getAttribute("title")).toBe("Maslowsky J, Ozer EJ (2014)");             // the full citation on hover
    expect(screen.getByText("Quiet window (hours)")).toBeTruthy();               // the track's own name
    expect(screen.getByText("Context only")).toBeTruthy();
    expect(screen.getByText(/sleep duration by age · range/)).toBeTruthy();
    expect(screen.getByText(/Sleep Regularity Index · context only/)).toBeTruthy();
    expect(screen.queryByText(/upper bound/)).toBeNull();                        // no long notes per source
    expect(screen.queryByText(/US Add Health/)).toBeNull();
    expect(screen.getByText(/age band 15–18 years/)).toBeTruthy();
  });

  it("tells a persona's source from a real person's", async () => {
    const pooled = { source: "pooled", label: "typical (other people's usual weeks)", n_people: 12, n_days: 168, people: [] } as Observed["reference"];
    const text = () => document.querySelector("section")!.textContent!;
    // a scripted persona: the other personas
    const persona = render(<TypicalRangeSources reference={pooled} tracks={tracks} scripted />);
    await screen.findByText(/age band 15–18 years/);
    expect(text()).toContain("baseline weeks of the study's scripted test persons");
    expect(text()).toContain("The portal can use them instead of the comparison group (age band 15–18 years).");
    persona.unmount();
    // a real person with enough others: real people only
    const real = render(<TypicalRangeSources reference={pooled} tracks={tracks} />);
    expect(text()).toContain("12 people, 168 days. These are other real people whose days count as typical");
    expect(text()).toContain("scripted test persons are not among them.");
    expect(text()).not.toContain("By default");
    real.unmount();
    // a real person at the start: the norms, and how far the group is
    const norm = { source: "external", label: "typical 15–18 y (published norms, proxies)", age_band: "15-18", tracks: {},
      group: { people: 3, needed: 10, days: 7 } } as Observed["reference"];
    render(<TypicalRangeSources reference={norm} tracks={tracks} />);
    expect(text()).toContain("Published norms for ages 15–18.");
    expect(text()).toContain("until there are 10 other real people to compare with, each with at least 7 days");
    expect(text()).toContain("Now: 3.");
    expect(text()).toContain("The portal uses them for a real person until there are enough other people to compare with");
  });

  it("says so when there is no typical range yet", () => {
    render(<TypicalRangeSources reference={null} tracks={tracks} />);
    expect(screen.getByText(/No typical range yet/)).toBeTruthy();
  });

  it("shortens a citation to first author and year", () => {
    expect(shortCitation("Maslowsky J, Ozer EJ. Developmental trends in sleep duration. J Adolesc Health. 2014;54(6):691-697.")).toBe("Maslowsky et al. 2014");
    expect(shortCitation("Külling-Knecht C, Waller G, Willemse I, et al. JAMES. Zürich: ZHAW; 2024")).toBe("Külling-Knecht et al. 2024");
    expect(shortCitation("Galland BC. Normal values. Sleep. 2018;41(4)")).toBe("Galland 2018");
  });
});
