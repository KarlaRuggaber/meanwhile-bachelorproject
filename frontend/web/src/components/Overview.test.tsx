import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { Day, RiskFlag, Timeline, WearableNight } from "../api";
import { DataLabel } from "./DataLabel";
import { explainQuestion, Overview, quietColumns, referencePeople, sleepBounds } from "./Overview";
import { Timeline as TimelineView } from "./Timeline";

// ECharts needs a real layout; the tests check the page structure, not the charts.
// The options are kept by chart label, so a test can call a tooltip formatter.
type ChartOption = { tooltip?: { formatter?: (p: unknown) => string } };
const chartOptions = vi.hoisted(() => new Map<string, ChartOption>());
vi.mock("./Chart", () => ({
  Chart: ({ ariaLabel, option }: { ariaLabel: string; option: ChartOption }) => {
    chartOptions.set(ariaLabel, option);
    return <div role="img" aria-label={ariaLabel} />;
  },
}));

beforeEach(() => chartOptions.clear());     // a test reads only the charts it rendered itself

const obsDay = (date: string, phase: string, quiet_start: number, online_hours: number): Day => ({
  date, weekday: "Mon", phase, complete: true, n_partitions: 288, packets_kept: 1,
  first_packet: null, last_packet: null, computed_at: "", ground_truth: null, metrics: {}, hourly: null,
  L: { C1: null, C2: null, C3: null, C4: null, C5: null, C6: null, C7: null, C8: null, C9: null }, parts: {},
  observed: {
    quiet_start, quiet_end: 420, quiet_hours: (420 - quiet_start) / 60, online_hours, night_minutes: 5,
    chat_sessions: 3, sites: 20, active_hourly: Array.from({ length: 24 }, (_, h) => (h >= 8 && h < 22 ? 30 : 0)),
    has_data: true, deviation: {},
  },
});

const flag = (over: Partial<RiskFlag>): RiskFlag => ({
  id: "later_nights", title: "Later nights", track: "quiet_start", direction: 1, days: ["2026-11-10"], count: 4,
  window: 7, unit: "nights", phrase: "went quiet later than usual", text: "", sensitive: false, basis: "own", ...over,
});

const makeTl = (flags: RiskFlag[], extra: Partial<Timeline> = {}): Timeline => ({
  profile: {
    id: "ben", name: "Ben", source: "s", all_devices: false, devices: [{ ip: "10.0.0.2", label: "phone" }],
    baseline_first: null, baseline_last: null, persona: "s", view_key: "x", reference: null, reference_mode: "baseline",
    has_plan: true, phase_labels: { baseline: "Baseline", current: "Clinical" },
  },
  persona: { id: "s", source: "s", scripted: true, name: "Ben", condition: "", profile: null, baseline_profile: null, summary: "", expected: {}, episode: null },
  status: "ready",
  days: [obsDay("2026-11-09", "baseline", -60, 5), obsDay("2026-11-10", "current", 90, 7)],
  gate: { params: { theta: 0.6, N: 6, M: 14, core: [], min_present: 5 }, phases: {} as Timeline["gate"]["phases"], rolling: { present: {}, episode: [], note: "" } },
  baseline_stats: {},
  observed: {
    tracks: [
      { key: "quiet_start", label: "Went quiet", unit: "time", sensitive: false, risk: [1] },
      { key: "online_hours", label: "Time in use", unit: "h", sensitive: false, risk: [1, -1] },
    ],
    usual: { online_hours: { mean: 5, sd: 1, n: 14 }, quiet_start: { mean: -60, sd: 30, n: 14 } },
    reference: null,
    flags,
    params: { active_packets: 50, deviation_z: 1.5, flag_days: 3, flag_window: 7, sensitive_window: 7, night_from_hour: 0, night_to_hour: 6 },
  },
  ...extra,
});

const noop = () => undefined;

describe("Overview, person view", () => {
  it("shows the week table, no data label (own tab), no flags and no charts until asked", () => {
    render(<Overview tl={makeTl([flag({})])} person selectedDay={null} onSelectDay={noop} />);
    expect(screen.queryByText("What this page is based on")).toBeNull();
    expect(screen.queryByText(/Hello/)).toBeNull();
    expect(screen.queryByText("What stands out")).toBeNull();
    expect(screen.queryByText("Later nights")).toBeNull();
    const table = screen.getByRole("table");
    expect(within(table).getByText("7 h")).toBeTruthy();          // time in use on the last day
    expect(within(table).getByText("01:30")).toBeTruthy();        // went quiet after midnight
    expect(within(table).getByText(/usual weeks/)).toBeTruthy();
    expect(screen.queryByText("Devices quiet at night")).toBeNull();
    expect(screen.queryByRole("group", { name: "Time range" })).toBeNull();
  });
  it("has the data label on its own 'About the data' tab", () => {
    render(<DataLabel tl={makeTl([])} />);
    expect(screen.getByText("What this page is based on")).toBeTruthy();
    expect(screen.getByText("Collected")).toBeTruthy();
    expect(screen.getByText("Not collected")).toBeTruthy();
    expect(screen.getByText("Search terms")).toBeTruthy();
    expect(screen.getByText(/Your care team also sees/)).toBeTruthy();
  });
  it("shows the charts behind a button, with the toolbar hidden by default", () => {
    render(<Overview tl={makeTl([])} person selectedDay={null} onSelectDay={noop} />);
    fireEvent.click(screen.getByRole("button", { name: "Show charts" }));
    expect(screen.getByText("Devices quiet at night")).toBeTruthy();
    expect(screen.queryByText(/Quiet window at night/)).toBeNull();
    expect(screen.queryByRole("group", { name: "Time range" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /Chart options/ }));
    expect(screen.getByRole("group", { name: "Time range" })).toBeTruthy();
  });
});

describe("Overview, clinician view", () => {
  it("renders risk, alert and change flags with their labels", () => {
    const flags = [
      flag({}),
      flag({ id: "sensitive_sites", title: "Crisis or self-harm sites", track: "sensitive_days", sensitive: true, text: "Visits above the usual level." }),
      flag({ id: "earlier_nights", title: "Earlier nights", kind: "change", icon: "change", phrase: "went quiet earlier than usual" }),
      flag({ id: "irregular_nights", title: "Irregular nights", track: "quiet_start_sd7", icon: "irregular", phrase: "had more irregular nights" }),
    ];
    const { container } = render(<Overview tl={makeTl(flags)} person={false} selectedDay={null} onSelectDay={noop} />);
    expect(screen.getByText("What stands out")).toBeTruthy();
    expect(container.querySelectorAll(".flag-alert")).toHaveLength(1);
    expect(container.querySelector(".flag-alert")?.textContent).toContain("Crisis or self-harm sites");
    expect(container.querySelector(".flag-change")?.textContent).toContain("better");
    expect(screen.getByText("Better than usual")).toBeTruthy();
    expect([...container.querySelectorAll(".flag-title")].some((e) => e.textContent === "Irregular nights")).toBe(true);
    expect(screen.getByRole("group", { name: "Time range" })).toBeTruthy();
  });
  it("orders the comparisons by the care-plan purpose", () => {
    const tl = makeTl([], { care: { purpose: "assessment", routine: null, away_periods: [], clinical: null, updated: {} } });
    tl.observed!.reference = { source: "external", label: "typical 15–18 y, actigraphy", tracks: { quiet_start: { p16: -90, p50: -30, p84: 30 } } };
    render(<Overview tl={tl} person={false} selectedDay={null} onSelectDay={noop} />);
    const titles = screen.getAllByRole("heading", { level: 3 }).map((h) => h.textContent);
    expect(titles.indexOf("Compared with the typical range")).toBeLessThan(titles.indexOf("Compared with Ben's usual weeks"));
  });
  it("says whether the typical range is other people's weeks or published norms", () => {
    const quiet = { p16: 6.2, p50: 7.6, p84: 9, proxy_note: "Self-reported usual sleep." };
    const ref = flag({ id: "ref_shorter_quiet", title: "Shorter quiet window at night than typical", track: "quiet_hours", basis: "reference" });
    const show = (reference: NonNullable<Timeline["observed"]>["reference"]) => {
      const tl = makeTl([ref]);
      tl.observed!.tracks.push({ key: "quiet_hours", label: "Quiet window", unit: "h", sensitive: false, risk: [-1] });
      tl.observed!.reference = reference;
      return render(<Overview tl={tl} person={false} selectedDay={null} onSelectDay={noop} />);
    };
    // a real person at the start: norms, what they cover and when other people replace them
    const norms = show({ source: "external", label: "typical 15–18 y (published norms, proxies)", age_band: "15-18",
      tracks: { quiet_hours: quiet, online_hours: quiet }, group: { people: 3, needed: 10, days: 7 } });
    const note = norms.container.querySelector(".flag-note")!.textContent!;
    expect(note).toContain("Typical range: published norms for ages 15–18, only for time in use and quiet window.");
    expect(note).toContain("once there are 10 people to compare with (now 3)");
    expect(norms.container.textContent).toContain("typical range (published norms for the age group, middle two thirds)");
    expect(norms.container.textContent).not.toContain("other people's usual weeks");
    expect(screen.getByText("vs. typical range").getAttribute("title")).toContain("published norms for the age group");
    norms.unmount();
    // a persona: other people's weeks, as before
    const pooled = show({ source: "pooled", label: "typical (other people's usual weeks)", n_people: 2, n_days: 28, people: ["Maria", "Carl"],
      tracks: { quiet_hours: { p16: 6.2, p50: 7.6, p84: 9 } } });
    expect(pooled.container.querySelector(".flag-note")!.textContent)
      .toBe("Typical range: typical (other people's usual weeks). Owls and larks are not flagged: only several days outside the typical range count.");
    expect(pooled.container.textContent).toContain("typical range (other people's usual weeks, middle two thirds)");
    expect(pooled.container.textContent).not.toContain("published norms");
  });
});

describe("Overview: the sites behind the crisis flag (clinicians)", () => {
  afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); });

  it("names the most visited sites and marks one as not relevant after a confirmation", async () => {
    const calls: { url: string; init?: RequestInit }[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url, init });
      return new Response(JSON.stringify({ sites: [{ host: "sleep.example.org", by: "doc", at: "2026-12-04T10:00:00+00:00" }] }));
    }));
    const confirm = vi.spyOn(window, "confirm").mockReturnValueOnce(false).mockReturnValueOnce(true);
    const changed = vi.fn();
    const crisis = flag({ id: "sensitive_sites", title: "Crisis or self-harm sites", track: "sensitive_days", sensitive: true,
      text: "Visits above the usual level.", sites: [{ host: "www.sleep.example.org", visits: 3, mark: "sleep.example.org", markable: true },
        { host: "143.ch", visits: 1, mark: "143.ch", markable: false }] });
    render(<Overview tl={makeTl([crisis])} person={false} selectedDay={null} onSelectDay={noop} onSitesChanged={changed} />);
    expect(screen.getByText(/Most visited/)).toBeTruthy();
    expect(screen.getByText("www.sleep.example.org").parentElement!.textContent).toContain("(3 visits)");
    expect(screen.getByText(/Most visited/).parentElement!.textContent).toContain("(3 visits) not relevant, 143.ch (1 visit) (crisis list)");
    const buttons = screen.getAllByRole("button", { name: "not relevant" });
    expect(buttons).toHaveLength(1);                           // a crisis-list site cannot be marked
    const [first] = buttons;
    fireEvent.click(first);                                    // cancelled: nothing sent
    expect(calls).toHaveLength(0);
    fireEvent.click(first);
    await waitFor(() => expect(changed).toHaveBeenCalled());
    expect(confirm.mock.calls[1][0]).toContain("for every person");
    expect(confirm.mock.calls[1][0]).toContain("This covers sleep.example.org and every site under it");
    expect(calls[0].url).toBe("/api/sites/not-relevant");
    expect(JSON.parse(String(calls[0].init!.body))).toEqual({ host: "sleep.example.org" });
  });

  it("shows no sites where the flag has none (parents)", () => {
    const crisis = flag({ id: "sensitive_sites", title: "Crisis or self-harm sites", track: "sensitive_days", sensitive: true });
    render(<Overview tl={makeTl([crisis])} person={false} selectedDay={null} onSelectDay={noop} />);
    expect(screen.queryByText(/Most visited/)).toBeNull();
  });
});

describe("Overview: a day opens its chart, better days, usual vs typical", () => {
  it("opens the chart of a flag when one of its days is clicked, and selects the day", () => {
    const picked: string[] = [];
    const flags = [flag({}), flag({ id: "more_use", title: "More time in use", track: "online_hours", days: ["2026-11-10"] })];
    render(<Overview tl={makeTl(flags)} person={false} selectedDay={null} onSelectDay={(d) => picked.push(d)} />);
    expect(screen.queryByRole("img", { name: "Devices quiet at night, per night" })).toBeNull();
    const [laterNights, moreUse] = screen.getAllByRole("button", { name: "10/11" });
    fireEvent.click(laterNights);
    expect(picked).toEqual(["2026-11-10"]);
    expect(screen.getByRole("button", { name: "Hide quiet window chart" })).toBeTruthy();          // opened
    fireEvent.click(moreUse);
    expect(screen.getByRole("button", { name: "Hide Time in use chart" })).toBeTruthy();
  });

  it("lists better days for clinicians under Better than usual; a measure opens its chart", () => {
    const tl = makeTl([]);
    tl.observed!.better_days = [{ date: "2026-11-10", items: [{ track: "online_hours", text: "more chat sessions" }, { track: "quiet_start", text: "earlier night" }] }];
    render(<Overview tl={tl} person={false} selectedDay={null} onSelectDay={noop} />);
    expect(screen.getByText("Better than usual")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Mon 10/11" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "earlier night" }));
    expect(screen.getByRole("button", { name: "Hide quiet window chart" })).toBeTruthy();
  });

  it("shows the person their better days, and a day opens the charts at its measure", () => {
    const tl = makeTl([]);
    tl.observed!.better_days = [{ date: "2026-11-10", items: [{ track: "quiet_start", text: "earlier night" }] }];
    render(<Overview tl={tl} person selectedDay={null} onSelectDay={noop} />);
    expect(screen.getByRole("heading", { name: "Days that went better than usual" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Hide quiet window chart" })).toBeNull();            // charts closed
    fireEvent.click(screen.getByRole("button", { name: "Mon 10/11" }));
    expect(screen.getByRole("button", { name: "Hide quiet window chart" })).toBeTruthy();
  });

  it("has no better-days card for the person without better days", () => {
    render(<Overview tl={makeTl([])} person selectedDay={null} onSelectDay={noop} />);
    expect(screen.queryByText("Days that went better than usual")).toBeNull();
  });

  it("explains usual and typical next to the legend; the person only gets usual", () => {
    const tl = makeTl([]);
    tl.observed!.reference = { source: "pooled", label: "typical (other people's usual weeks)", tracks: { quiet_start: { p16: -90, p50: -30, p84: 30 } } };
    const { container, unmount } = render(<Overview tl={tl} person={false} selectedDay={null} onSelectDay={noop} />);
    const help = container.querySelector(".range-help-text")!.textContent!;
    expect(help).toContain("Ben's own range") ; expect(help).toContain("other people's usual weeks (16th to 84th percentile)");
    expect(screen.getAllByText(/usual range \(Ben's own usual weeks, mean ± 1 SD\)/).length).toBeGreaterThan(0);
    expect(within(container.querySelector(".range-help")!).getByRole("link", { name: "More in About the data" })).toBeTruthy();
    unmount();
    const { container: c2 } = render(<Overview tl={makeTl([])} person selectedDay={null} onSelectDay={noop} />);
    fireEvent.click(screen.getByRole("button", { name: "Show charts" }));
    const personHelp = c2.querySelector(".range-help-text")!.textContent!;
    expect(personHelp).toContain("your own usual weeks");
    expect(personHelp).not.toContain("Typical");
  });
});

describe("Overview charts: click to expand, red for clearly different", () => {
  const withDiff = () => {
    const tl = makeTl([]);
    tl.days[1].observed!.deviation = { online_hours: -2, quiet_start: 1.7 };
    tl.observed!.tracks.push({ key: "quiet_hours", label: "Quiet window", unit: "h", sensitive: false, risk: [] });
    return tl;
  };
  it("keeps the day-by-day rows closed with a red count, and opens them on click", () => {
    const { container } = render(<Overview tl={withDiff()} person={false} selectedDay={null} onSelectDay={noop} />);
    expect(screen.queryByRole("img", { name: "Daily values: online_hours" })).toBeNull();
    const counts = [...container.querySelectorAll(".diff-count-alert")].map((e) => e.textContent);
    expect(counts).toContain(" 1 night clearly different");      // quiet window, later than usual
    expect(counts).toContain(" 1 day clearly different");        // time in use, lower than usual
    fireEvent.click(screen.getByRole("button", { name: "Open all" }));
    expect(screen.getByRole("img", { name: "Daily values: online_hours" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Hide Time in use chart" }));
    expect(screen.queryByRole("img", { name: "Daily values: online_hours" })).toBeNull();
    expect(screen.queryByRole("img", { name: /Devices quiet at night/ })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Show quiet window chart" }));
    expect(screen.getByRole("img", { name: /Devices quiet at night/ })).toBeTruthy();
  });
  it("says Open all or Close all for the rows as they are, also after opening or closing them one by one", () => {
    const tl = withDiff();
    tl.observed!.tracks.push({ key: "night_minutes", label: "Use at night", unit: "min", sensitive: false, risk: [] });
    const { container } = render(<Overview tl={tl} person={false} selectedDay={null} onSelectDay={noop} />);
    const rowToggles = () => [...container.querySelectorAll<HTMLButtonElement>(".track-row .collapsible-toggle")];
    expect(rowToggles()).toHaveLength(2);
    fireEvent.click(screen.getByRole("button", { name: "Open all" }));
    rowToggles().forEach((b) => fireEvent.click(b));                    // all closed again, by hand
    expect(screen.queryByRole("button", { name: "Close all" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Open all" }));   // one click opens them
    expect(screen.getByRole("img", { name: "Daily values: online_hours" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Close all" }));
    rowToggles().forEach((b) => fireEvent.click(b));                    // all opened by hand
    expect(screen.getByRole("button", { name: "Close all" })).toBeTruthy();
    expect(rowToggles().every((b) => b.classList.contains("chip-on"))).toBe(true);
  });
  it("shows day and night as a day × hour grid, one row per day, with the legend instead of an explanation", () => {
    render(<Overview tl={makeTl([])} person={false} selectedDay="2026-11-10" onSelectDay={noop} />);
    expect(screen.getByRole("img", { name: "Minutes in use per hour, one row per day" })).toBeTruthy();
    const opt = chartOptions.get("Minutes in use per hour, one row per day") as unknown as {
      series: { data: number[][] }[]; yAxis: { data: string[] }; tooltip: { formatter: (p: unknown) => string };
    };
    expect(opt.series[0].data).toHaveLength(48);                       // 2 days × 24 hours
    expect(opt.yAxis.data).toEqual(["2026-11-09", "2026-11-10"]);
    expect(opt.tooltip.formatter({ data: [9, 1, 30] })).toContain("09:00–10:00: 30 min in use");
    expect(screen.getByText(/fewer minutes in use/)).toBeTruthy();
    expect(screen.getByText(/night 22–06/)).toBeTruthy();
    expect(screen.queryByText(/One row per day/)).toBeNull();
  });
  it("lets a day of the day × hour grid be picked with the keyboard: one button per day", () => {
    const onSelectDay = vi.fn();
    const tl = makeTl([]);
    tl.days[1] = { ...tl.days[1], complete: false };
    render(<Overview tl={tl} person={false} selectedDay="2026-11-10" onSelectDay={onSelectDay} />);
    const first = screen.getByRole("button", { name: /^Mon 09\/11: 5 h in use$/ });
    expect(first.getAttribute("aria-pressed")).toBe("false");
    const today = screen.getByRole("button", { name: /^Mon 10\/11: .* in use, still being recorded$/ });
    expect(today.getAttribute("aria-pressed")).toBe("true");
    expect(today.textContent).toContain("so far");
    fireEvent.click(first);
    expect(onSelectDay).toHaveBeenCalledWith("2026-11-09");
  });
  it("gives the person no red: a dark dot and a neutral count", () => {
    const { container } = render(<Overview tl={withDiff()} person selectedDay={null} onSelectDay={noop} />);
    fireEvent.click(screen.getByRole("button", { name: "Show charts" }));
    expect(container.querySelector(".diff-count-alert")).toBeNull();
    expect(container.querySelector(".diff-count")?.textContent).toContain("clearly different");
    expect(container.querySelector(".kdot-alert")).toBeNull();
  });
  it("shows the usual range next to the night values in the quiet chart's tooltip", () => {
    render(<Overview tl={makeTl([])} person selectedDay={null} onSelectDay={noop} />);
    fireEvent.click(screen.getByRole("button", { name: "Show charts" }));
    fireEvent.click(screen.getByRole("button", { name: "Show quiet window chart" }));
    const tip = chartOptions.get("Devices quiet at night, per night")?.tooltip?.formatter?.({ data: [1] }) ?? "";
    const text = tip.replace(/<br\/>/g, "\n").replace(/<[^>]+>/g, "");
    expect(text).toContain("went quiet 01:30 (usual 22:30 – 23:30)");   // usual quiet_start: mean 23:00, sd 30 min
    expect(text).toMatch(/back online 07:00$/m);                         // no usual range for quiet_end: nothing added
  });
  it("gives clinicians the usual and typical range, each marked outside, before the percentile line", () => {
    const tl = makeTl([]);
    tl.observed!.reference = { source: "pooled", n_days: 10, n_people: 3, people: [], tracks: {
      quiet_start: { p16: -30, p50: 0, p84: 30 } } } as unknown as NonNullable<Timeline["observed"]>["reference"];
    Object.assign(tl.days[1].observed!, { deviation: { quiet_start: 3 }, deviation_ref: { quiet_start: 2 },
      percentile_ref: { quiet_start: 95 } });
    render(<Overview tl={tl} person={false} selectedDay={null} onSelectDay={noop} />);
    fireEvent.click(screen.getByRole("button", { name: "Show quiet window chart" }));
    const tip = chartOptions.get("Devices quiet at night, per night")?.tooltip?.formatter?.({ data: [1] }) ?? "";
    const text = tip.replace(/<br\/>/g, "\n").replace(/<[^>]+>/g, "");
    expect(text).toContain("went quiet 01:30 (usual 22:30 – 23:30, outside; typical 23:30 – 00:30, outside)\n"
      + "later than 95 % of reference nights");
  });
});

describe("Timeline, clinician view", () => {
  it("marks every clearly different day red, higher or lower, with one legend key", () => {
    const tl = makeTl([]);
    tl.days[1].observed!.deviation = { online_hours: -2 };
    const { container } = render(<TimelineView tl={tl} person={false} notes={[]} onNotes={noop} selectedDay={null} onSelectDay={noop} />);
    expect(container.querySelectorAll(".tl-dot-diff")).toHaveLength(1);
    expect(container.querySelector(".tl-diff .pill-risk")?.textContent).toContain("Less time in use");
    expect(container.querySelectorAll(".tl-dot-key")).toHaveLength(1);
  });
});

describe("Timeline, person view", () => {
  it("shows one line per day with the three facts and a labelled strip", () => {
    const { container } = render(<TimelineView tl={makeTl([flag({})])} person notes={[]} onNotes={noop} selectedDay={null} onSelectDay={noop} />);
    expect(container.querySelectorAll(".tlp-day")).toHaveLength(2);
    expect(screen.getByText(/empty = no use/)).toBeTruthy();
    expect(container.querySelectorAll(".hour")).toHaveLength(48);
    expect(screen.queryByText("Later nights")).toBeNull();
    expect(screen.queryByText(/Add note/)).toBeNull();
  });
});

describe("referencePeople", () => {
  it("names the reference people only when the user may see all of them", () => {
    expect(referencePeople(["Anna", "Ben"], 2)).toBe("Anna and Ben");
    expect(referencePeople(["Anna"], 3)).toBe("3 other people");
    expect(referencePeople([], 1)).toBe("1 other person");
    expect(referencePeople(["Anna"])).toBe("Anna");          // v2 records without a count
  });
});

describe("explainQuestion", () => {
  it("asks the crisis flag for visits, times and sites, not values against a range", () => {
    const crisis = flag({ id: "sensitive_sites", title: "Crisis or self-harm sites", sensitive: true });
    const q = explainQuestion(crisis, "Crisis or self-harm sites");
    expect(q).toContain("how many visits and at what times, which sites");
    expect(q).not.toContain("values");
    expect(explainQuestion(flag({}), "Later nights")).toContain("which days and values led to it, against which range");
  });
});


describe("Overview: the Fitbit in the quiet-window chart (process/FitbitQuietChart.md)", () => {
  afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); });

  const night = (date: string, over: Partial<WearableNight> = {}): WearableNight => ({
    date, start_min: -20, end_min: 430, awake: [[120, 132]], minutes_asleep: 410, minutes_awake: 25, awake_count: 3,
    pending: false, ...over,
  });
  // a real person (no persona), so the chart asks for the Fitbit
  const realTl = (days: Day[]) => {
    const tl = makeTl([], { days });
    tl.profile = { ...tl.profile, id: "robin", persona: null };
    return tl;
  };
  const stubFitbit = (status: object | number, nights: WearableNight[]) => {
    const urls: string[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      urls.push(url);
      if (url.includes("/wearables/nights")) return new Response(JSON.stringify({ source: "Fitbit", nights }));
      if (url.endsWith("/wearables")) {
        return typeof status === "number" ? new Response("{}", { status }) : new Response(JSON.stringify(status));
      }
      return new Response("{}");
    }));
    return urls;
  };
  const openQuiet = () => fireEvent.click(screen.getByRole("button", { name: "Show quiet window chart" }));
  const quietChart = () => chartOptions.get("Devices quiet at night, per night") as ChartOption & {
    xAxis: { data: string[] };
  };

  it("adds a column for a date in the range with only a Fitbit night, and none outside the range", () => {
    const days = [obsDay("2026-11-09", "baseline", -60, 5), obsDay("2026-11-11", "current", 90, 7)];
    const cols = quietColumns(days, [night("2026-11-08"), night("2026-11-10"), night("2026-11-11"), night("2026-11-12")]);
    expect(cols.map((c) => c.date)).toEqual(["2026-11-09", "2026-11-10", "2026-11-11"]);
    expect(cols[1].day).toBeNull();
    expect(cols[1].phase).toBe("baseline");                              // the phase of the column before
    expect(cols[1].weekday).toBe("Tue");
    expect(cols[2].fit?.date).toBe("2026-11-11");
    expect(quietColumns(days, null).map((c) => c.fit)).toEqual([null, null]);
  });

  it("draws the person's shared Fitbit, with its own tooltip on a night without network data", async () => {
    const urls = stubFitbit({ connected: true, last_sync: "2026-11-12T07:20:00Z" }, [night("2026-11-10")]);
    render(<Overview tl={realTl([obsDay("2026-11-09", "baseline", -60, 5), obsDay("2026-11-11", "current", 90, 7)])}
      person={false} selectedDay={null} onSelectDay={noop} />);
    openQuiet();
    expect(await screen.findByText("asleep (Fitbit)")).toBeTruthy();
    expect(urls).toContain("/api/profiles/robin/wearables/nights?first=2026-11-09&last=2026-11-11");
    expect(screen.getByText(/The dashed outline is the sleep the Fitbit/)).toBeTruthy();
    const opt = quietChart();
    expect(opt.xAxis.data).toHaveLength(3);
    const tip = opt.tooltip!.formatter!({ data: [1] });
    expect(tip).toContain("no network data for this night");
    expect(tip).toContain("asleep (Fitbit)</b> 23:40 → 07:10, 6 h 50 asleep");
    expect(tip).toContain("awake 25 min, 3 times");
    expect(tip).not.toContain("lying awake");                           // no awake part at the edges here
    expect(tip).not.toContain("after the last use");                    // review of PR 84, question 4
  });

  it("says asleep from when the Fitbit says the person fell asleep, not from the start of the sleep period", () => {
    // 15 min lying awake at the start, 10 at the end (the outline still spans the whole period, awake parts lighter)
    const n = night("2026-11-10", { awake: [[-20, -5], [120, 132], [420, 430]] });
    expect(sleepBounds(n)).toEqual([-5, 420]);
    expect(sleepBounds(night("2026-11-10"))).toEqual([-20, 430]);
    expect(sleepBounds(night("2026-11-10", { awake: [[-20, 430]] }))).toEqual([-20, 430]);     // all awake: unchanged
  });

  it("shows the lying awake in the tooltip", async () => {
    stubFitbit({ connected: true, last_sync: "2026-11-12T07:20:00Z" }, [night("2026-11-10", { awake: [[-20, -5], [420, 430]] })]);
    render(<Overview tl={realTl([obsDay("2026-11-09", "baseline", -60, 5), obsDay("2026-11-11", "current", 90, 7)])}
      person={false} selectedDay={null} onSelectDay={noop} />);
    openQuiet();
    await screen.findByText("asleep (Fitbit)");
    const tip = quietChart().tooltip!.formatter!({ data: [1] });
    expect(tip).toContain("asleep (Fitbit)</b> 23:55 → 07:00");
    expect(tip).toContain("lying awake 15 min before falling asleep, 10 min after waking up");
  });

  it("asks for no nights the viewer may not see, and has no Fitbit on an error", async () => {
    const urls = stubFitbit({ connected: true }, [night("2026-11-10")]);      // connected, but not shared with this login
    const { unmount } = render(<Overview tl={realTl([obsDay("2026-11-09", "baseline", -60, 5), obsDay("2026-11-11", "current", 90, 7)])}
      person={false} selectedDay={null} onSelectDay={noop} />);
    openQuiet();
    await waitFor(() => expect(urls.some((u) => u.endsWith("/wearables"))).toBe(true));
    expect(urls.some((u) => u.includes("/wearables/nights"))).toBe(false);
    expect(screen.queryByText("asleep (Fitbit)")).toBeNull();
    expect(quietChart().xAxis.data).toHaveLength(2);
    unmount();
    stubFitbit(500, []);
    render(<Overview tl={realTl([obsDay("2026-11-09", "baseline", -60, 5)])} person={false} selectedDay={null} onSelectDay={noop} />);
    openQuiet();
    await new Promise((r) => setTimeout(r, 0));
    expect(screen.queryByText("asleep (Fitbit)")).toBeNull();
  });

  it("marks a night the gateway recorded only in part", () => {
    const partial = { ...obsDay("2026-11-10", "current", 90, 7), night_recorded: "partial" as const };
    render(<Overview tl={makeTl([], { days: [obsDay("2026-11-09", "baseline", -60, 5), partial] })} person={false}
      selectedDay={null} onSelectDay={noop} />);
    openQuiet();
    expect(screen.getByText("night only partly recorded")).toBeTruthy();
    expect(quietChart().tooltip!.formatter!({ data: [1] })).toContain("didn't record the whole night: the quiet window can be too long");
    expect(quietChart().tooltip!.formatter!({ data: [0] })).not.toContain("didn't record");
  });
});
