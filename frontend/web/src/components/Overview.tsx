import { useEffect, useMemo, useState, type CSSProperties, type ReactNode } from "react";
import { api, type BetterDay, type Day, type FlagSite, type Observed, type RiskFlag, type SeenMarks, type Timeline, type WearableNight } from "../api";
import { axisName, baselineMarkArea, mergeMarkAreas, typicalBand, usualBand } from "../lib/chart";
import { fmtDay, fmtNum } from "../lib/format";
import { visitText } from "../lib/metrics";
import {
  carePurpose, clearlyDifferent, flagIcon, flagKind, flagSentence, fmtClock, fmtHours, fmtTrack, hourColor,
  inRange, percentileText, trackAxis, trackIcon, typicalBasis, typicalRange, typicalWording, usualRange, type RangeKey, type Typical,
} from "../lib/observed";
import { C } from "../theme";
import { Chart } from "./Chart";
import { Collapsible } from "./Collapsible";
import { Icon, ICON_MEANING } from "./Icon";
import { WeekTable } from "./WeekTable";
import "./overview.css";

type Props = {
  tl: Timeline;
  person: boolean;                 // the person's own view: "you", no flags, no sensitive sites
  selectedDay: string | null;
  onSelectDay: (d: string) => void;
  seen?: SeenMarks;                                         // clinicians and parents
  onSeen?: (flagId: string, lastDay: string | null) => void;
  onAsk?: (question: string, focus: string) => void;
  /** After a clinician marked a site as not relevant: reload the timeline (the flag may change or go). */
  onSitesChanged?: () => void;
};

/** A flag's or better day's chart to open and scroll to; `at` changes with every click, so the same one works again. */
type Focus = { track: string; at: number };
type OnFocus = (track: string, day: string) => void;

const RANGES: [RangeKey, string][] = [["7", "Last 7 days"], ["14", "Last 14 days"], ["30", "Last 30 days"], ["all", "All"]];

/** Track rows of "Day by day" (the quiet window has its own chart). */
const ROW_KEYS = ["online_hours", "night_minutes", "quiet_start_sd7", "chat_sessions", "call_minutes", "sites", "sensitive_days"];

/** Theme colours the stylesheet reads (one source of truth: theme.ts). */
const CSS_VARS = {
  "--t1-alert": C.alert, "--t1-alert-soft": C.alertSoft, "--t1-change": C.change,
  "--t1-usual": C.usualBand, "--t1-typical": C.typicalLine, "--t1-baseline": C.baselineShade,
  "--t1-area": C.intensity[0], "--t1-bar": C.intensity[0], "--t1-dot": C.ink, "--t1-night-dot": C.intensity[7],
} as CSSProperties;

/** Layer 1: what the network observed, in real units, against the usual and the typical range. */
export function Overview(props: Props) {
  const { tl, person, selectedDay, onSelectDay } = props;
  const [showCharts, setShowCharts] = useState(false);
  const [focus, setFocus] = useState<Focus | null>(null);
  if (!tl.observed) return null;
  // a day of a flag or a better day: select it, open the chart that shows why, and scroll to it
  const focusOn: OnFocus = (track, day) => { onSelectDay(day); setShowCharts(true); setFocus({ track, at: Date.now() }); };

  if (person) {
    return (
      <div className="ov" style={CSS_VARS}>
        <WeekTable tl={tl} person selectedDay={selectedDay} onSelectDay={onSelectDay} selectable={showCharts} />
        <BetterDays tl={tl} selectedDay={selectedDay} onPick={focusOn} />
        <section className="card">
          <div className="row-between">
            <div>
              <h2>Charts</h2>
              <p className="sub">The same days as charts: use over the day and when your devices were quiet at night.</p>
            </div>
            <button className="btn btn-icon" aria-expanded={showCharts} onClick={() => setShowCharts((s) => !s)}
              aria-label={showCharts ? "Hide charts" : "Show charts"} title={showCharts ? "Hide charts" : "Show charts"}>
              <Icon name={showCharts ? "hide" : "show"} size={22} />
            </button>
          </div>
          {showCharts && <Charts tl={tl} person selectedDay={selectedDay} onSelectDay={onSelectDay} focus={focus} />}
        </section>
      </div>
    );
  }

  return (
    <div className="ov" style={CSS_VARS}>
      <Flags {...props} onFocus={focusOn} />
      <section className="card">
        <Charts tl={tl} person={false} selectedDay={selectedDay} onSelectDay={onSelectDay} focus={focus} />
      </section>
    </div>
  );
}

/** The question behind a flag's "explain" link. The crisis flag asks for visits, times and sites, not "values against
 *  a range": its values are raw counts of the model that mean nothing to a clinician (expert call 03.12.). */
export function explainQuestion(f: RiskFlag, title: string): string {
  if (f.sensitive) {
    return `Explain the flag "${title}": on which days, how many visits and at what times, which sites, and what else ` +
      "could explain it (routine, away periods, notes)?";
  }
  return `Explain the flag "${title}" (${f.basis === "reference" ? "compared with the typical range" : "compared with the usual weeks"}): ` +
    "which days and values led to it, against which range, and what else could explain it (routine, away periods, notes)?";
}

/** Clinicians and parents: flag tiles with icons, grouped by comparison, ordered by the care-plan purpose. */
function Flags({ tl, selectedDay, onSelectDay, seen, onSeen, onAsk, onFocus, onSitesChanged }: Props & { onFocus?: OnFocus }) {
  const obs = tl.observed!;
  const name = tl.persona.name;
  const labels = tl.profile.phase_labels;
  const purpose = carePurpose(tl.care);
  const currentDays = tl.days.filter((d) => d.phase === "current" && d.complete).length;
  const lastDay = (f: RiskFlag) => [...f.days].sort().at(-1) ?? "";
  // seen until a new day joins the flag
  const isSeen = (f: RiskFlag) => !!seen?.[f.id] && seen[f.id].last_day >= lastDay(f);
  const sortFlags = (fs: RiskFlag[]) => [...fs].sort((a, b) =>
    Number(isSeen(a)) - Number(isSeen(b)) || Number(flagKind(b) === "alert") - Number(flagKind(a) === "alert"));

  const renderFlag = (f: RiskFlag) => {
    const kind = flagKind(f);
    const title = typicalWording(f.title);
    return (
      <li key={f.id} className={`flag flag-${kind} ${f.basis === "reference" ? "flag-reference" : ""} ${isSeen(f) ? "flag-seen" : ""}`}>
        <span className="flag-icon"><Icon name={flagIcon(f)} label={ICON_MEANING[flagIcon(f)]} /></span>
        <div className="flag-body">
          <div className="flag-title">
            {title}
            {kind === "change" && <span className="pill pill-change">better</span>}
            {f.basis === "reference" && <span className="pill pill-neutral"
              title={`Compared with the typical range: ${typicalBasis(obs)} (16th to 84th percentile), not ${name}'s own.`}>vs. typical range</span>}
          </div>
          <div className="flag-text">{typicalWording(flagSentence(f, name))}</div>
          {f.sites && f.sites.length > 0 && <FlagSites sites={f.sites} onChanged={onSitesChanged} />}
          <div className="flag-days">
            {f.days.map((d) => (
              <button key={d} className={`chip ${d === selectedDay ? "chip-on" : ""}`}
                onClick={() => (onFocus ? onFocus(f.track, d) : onSelectDay(d))} title="Show this day in the chart">{fmtDay(d)}</button>
            ))}
            {onAsk && <button className="link small explain-link" onClick={() => onAsk(explainQuestion(f, title), `flag ${f.id}`)}>
              <Icon name="explain" size={14} /> explain</button>}
          </div>
          {onSeen && (
            <div className="flag-actions">
              {isSeen(f)
                ? <span className="muted small">Seen by {seen![f.id].by} on {fmtDay(seen![f.id].at.slice(0, 10))} ,{" "}
                    <button className="link small" onClick={() => onSeen(f.id, null)}>undo</button></span>
                : <button className="btn small" onClick={() => onSeen(f.id, lastDay(f))}>Mark as seen</button>}
              {seen?.[f.id] && !isSeen(f) && <span className="muted small">new days since it was marked as seen</span>}
            </div>
          )}
        </div>
      </li>
    );
  };

  const own = obs.flags.filter((f) => f.basis !== "reference" && flagKind(f) !== "change");
  const ref = obs.flags.filter((f) => f.basis === "reference" && flagKind(f) !== "change");
  const change = obs.flags.filter((f) => flagKind(f) === "change");
  const group = obs.reference?.group;
  const refNote = obs.reference && (obs.reference.source === "external"
    ? <>Typical range: published norms{obs.reference.age_band ? ` for ages ${obs.reference.age_band.replace("-", "–")}` : ""}, only
        for {normTracks(obs)}. A norm stands in for what the network sees, see the note on each chart.
        {group ? ` Other people's usual weeks replace the norms once there are ${group.needed} people to compare with (now ${group.people}).` : ""}
        {" "}Only several days outside the typical range count.</>
    : obs.reference.label
    ? <>Typical range: {obs.reference.label}.
        Owls and larks are not flagged: only several days outside the typical range count.</>
    : <>Typical range: {obs.reference.n_days} usual days of {referencePeople(obs.reference.people, obs.reference.n_people)} (their everyday weeks, without {name}).
        A small reference that mixes lifestyles: a difference can reflect a lifestyle (student vs. office job) rather than health.
        Works from the first week, before {name}'s own baseline exists.</>);

  const groups: Record<"own" | "ref" | "change", ReactNode> = {
    own: <FlagGroup key="own" title={`Compared with ${name}'s usual weeks`} flags={own}
      empty={currentDays === 0 ? `The comparison starts after the ${labels.baseline.toLowerCase()} (the first 14 days).` : null}
      calm={`Nothing stands out: the recent days are within ${name}'s usual range.`} render={renderFlag} sort={sortFlags} />,
    ref: obs.reference ? <FlagGroup key="ref" title="Compared with the typical range" note={refNote} flags={ref} empty={null}
      calm="Nothing stands out: the recent days are within the typical range." render={renderFlag} sort={sortFlags} /> : null,
    change: change.length || (obs.better_days ?? []).length ? (
      <div key="change" className="flag-group">
        <h3 className="flag-group-title">Better than usual</h3>
        <p className="muted small flag-note">Improvements over several days, and single days on which something was clearly
          better than {name}'s usual weeks. Not a risk: worth looking at together with {name}.</p>
        {change.length > 0 && <ul className="flags">{sortFlags(change).map(renderFlag)}</ul>}
        <BetterDayList tl={tl} selectedDay={selectedDay} onPick={onFocus ?? ((_, d) => onSelectDay(d))} />
      </div>) : null,
  };
  const order: ("own" | "ref" | "change")[] = purpose === "assessment" ? ["ref", "own", "change"]
    : purpose === "treatment" ? ["own", "change", "ref"] : ["own", "ref", "change"];

  return (
    <section className="card">
      <div className="card-head">
        <h2>What stands out</h2>
        <p className="sub">A risk is shown when at least {obs.params.flag_days} of the last {obs.params.flag_window} days differ clearly
          (more than {obs.params.deviation_z} SD) in that direction, from {name}'s usual weeks or from the typical range;
          crisis or self-harm sites as soon as they rise above the usual level (the only alert, <Icon name="alert" label="alert" size={14} />).</p>
        {purpose && <p className="sub"><b>Care-plan purpose: {purpose}.</b> {purpose === "assessment"
          ? "The comparison with the typical range comes first."
          : "Change over time comes first, improvements included."}</p>}
      </div>
      {order.map((k) => groups[k])}
    </section>
  );
}

/** Crisis or self-harm flag, professionals: the most visited sites behind it, each with "Not relevant" (expert call
 *  03.12.: the lists and the classifier count too much as a help site, e.g. a sleep-help page). Marking one stops it
 *  counting as a crisis or help site for everyone; Settings lists the marked sites with "Undo". */
function FlagSites({ sites, onChanged }: { sites: FlagSite[]; onChanged?: () => void }) {
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const mark = async (s: FlagSite) => {
    if (!window.confirm(`Mark ${s.mark} as not relevant?\n\nThis covers ${s.mark} and every site under it. They will no longer ` +
      "count as a crisis or help site, for every person. You can undo this under Settings → Sites marked as not relevant.")) return;
    setBusy(s.host); setError(null);
    try {
      await api.markNotRelevant(s.mark);
      onChanged?.();
    } catch (e) {
      setError(String((e as Error).message));
    } finally {
      setBusy(null);
    }
  };
  return (
    <div className="flag-sites small">
      <span className="muted">Most visited: </span>
      {sites.map((s, i) => (
        <span key={s.host} className="flag-site">{i > 0 && ", "}
          <b>{s.host}</b> ({s.visits === 1 ? "1 visit" : `${s.visits} visits`}){" "}
          {s.markable
            ? <button className="link small" disabled={busy !== null} onClick={() => mark(s)}
                title={`Not a crisis or help site: stop counting ${s.mark} and the sites under it, for everyone`}>
                {busy === s.host ? "marking…" : "not relevant"}</button>
            : <span className="muted" title="Sites on the fixed crisis list always count">(crisis list)</span>}
        </span>
      ))}
      {error && <span className="error small"> {error}</span>}
    </div>
  );
}

/** Better days, newest first: the day (opens the chart of its first measure) and what was better (each opens its chart). */
function BetterDayList({ tl, selectedDay, onPick }: { tl: Timeline; selectedDay: string | null; onPick: OnFocus }) {
  const better: BetterDay[] = [...(tl.observed?.better_days ?? [])].reverse();
  if (better.length === 0) return null;
  const weekday = new Map(tl.days.map((d) => [d.date, d.weekday]));
  return (
    <ul className="better-days">
      {better.map((b) => (
        <li key={b.date}>
          <button className={`chip ${b.date === selectedDay ? "chip-on" : ""}`} onClick={() => onPick(b.items[0].track, b.date)}
            title="Show this day in the chart">{weekday.get(b.date)} {fmtDay(b.date)}</button>
          <span className="better-items">
            {b.items.map((it, i) => (
              <span key={it.track}>{i > 0 && ", "}
                <button className="link small" onClick={() => onPick(it.track, b.date)}>{it.text}</button></span>
            ))}
          </span>
        </li>
      ))}
    </ul>
  );
}

/** The person's own view: the days that went better than their usual weeks (expert call 03.12.). */
function BetterDays({ tl, selectedDay, onPick }: { tl: Timeline; selectedDay: string | null; onPick: OnFocus }) {
  if (!(tl.observed?.better_days ?? []).length) return null;
  return (
    <section className="card">
      <h2>Days that went better than usual</h2>
      <p className="sub">Days on which something was clearly better than in your usual weeks. Not a judgement: something
        to look at, maybe together.</p>
      <BetterDayList tl={tl} selectedDay={selectedDay} onPick={onPick} />
    </section>
  );
}

/** "#/<person>/<day>/<criterion>/about": the About the data tab of the same person and day. */
function aboutHref(): string {
  const parts = window.location.hash.replace(/^#\/?/, "").split("/");
  while (parts.length < 4) parts.push("");
  parts[3] = "about";
  return "#/" + parts.join("/");
}

/** "?" after the range legend: what "usual" and "typical" mean (expert call 03.12.: what is the population benchmark?). */
function RangeHelp({ person, name, hasRef, basis }: { person: boolean; name: string; hasRef: boolean; basis: string }) {
  return (
    <details className="range-help" onClick={(e) => e.stopPropagation()}>
      <summary aria-label="What do usual and typical mean?" title="What do usual and typical mean?">?</summary>
      <span className="range-help-text">
        {person
          ? <><b>Usual</b>: the range of your own usual weeks, so you can see when a day was different for you.</>
          : <><b>Usual</b>: {name}'s own range, from their usual weeks (the baseline); it shows a change in {name}.{" "}
              {hasRef && <><b>Typical</b>: the range of {basis} (16th to 84th percentile); it shows how {name} compares
                with others.{" "}</>}
              <a href={aboutHref()}>More in About the data</a></>}
      </span>
    </details>
  );
}

function FlagGroup({ title, note, flags, empty, calm, render, sort }: {
  title: string; note?: ReactNode; flags: RiskFlag[]; empty: string | null; calm: string;
  render: (f: RiskFlag) => ReactNode; sort: (fs: RiskFlag[]) => RiskFlag[];
}) {
  return (
    <div className="flag-group">
      <h3 className="flag-group-title">{title}</h3>
      {note && <p className="muted small flag-note">{note}</p>}
      {empty ? <p className="muted">{empty}</p>
        : flags.length === 0 ? <p className="calm">{calm}</p>
          : <ul className="flags">{sort(flags).map(render)}</ul>}
    </div>
  );
}

/** The three quiet-window values: a night is marked when any of them is clearly different. */
const QUIET_KEYS = ["quiet_start", "quiet_end", "quiet_hours"];

/** Day and night, devices quiet at night, day by day. The person sees them behind "Show charts".
 * Only the day × hour grid is open at first; the other charts open on click. */
function Charts({ tl, person, selectedDay, onSelectDay, focus }: {
  tl: Timeline; person: boolean; selectedDay: string | null; onSelectDay: (d: string) => void; focus?: Focus | null;
}) {
  const obs = tl.observed!;
  const [range, setRange] = useState<RangeKey>("all");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [toolbar, setToolbar] = useState(!person);
  const [openRows, setOpenRows] = useState<ReadonlySet<string>>(new Set());   // the day-by-day rows that are open
  const days = useMemo(() => inRange(tl.days, range, from, to), [tl, range, from, to]);
  const wearable = useWearableNights(tl, days);
  const wearNights = wearable?.nights ?? null;
  const quietCols = useMemo(() => quietColumns(days, wearNights), [days, wearNights]);
  const hasFitbit = quietCols.some((c) => c.fit);
  const deviceName = wearable?.device ?? "Fitbit";
  const hasPartial = days.some((d) => d.night_recorded === "partial");

  const purpose = carePurpose(tl.care);
  const whose = person ? "your" : `${tl.persona.name}'s`;
  // the person sees no flags (A3) and no red (rule 2)
  const flags = person ? [] : obs.flags;
  const flagsByTrack = new Map<string, RiskFlag[]>();
  for (const f of flags) flagsByTrack.set(f.track, [...(flagsByTrack.get(f.track) ?? []), f]);
  // calls are only seen for real people's phones and laptops: no row while nobody of them ever called
  const anyCall = tl.days.some((d) => (d.observed?.call_minutes ?? 0) > 0);
  const rows = obs.tracks.filter((t) => ROW_KEYS.includes(t.key) && (t.key !== "call_minutes" || anyCall))
    .sort((a, b) => ROW_KEYS.indexOf(a.key) - ROW_KEYS.indexOf(b.key));
  const allOpen = rows.length > 0 && rows.every((t) => openRows.has(t.key));
  const setRowOpen = (key: string, open: boolean) => setOpenRows((s) => {
    const next = new Set(s);
    if (open) next.add(key); else next.delete(key);
    return next;
  });
  const [quietOpen, setQuietOpen] = useState(false);
  const anchor = (key: string) => `chart-${tl.profile.id}-${key}`;
  // a day picked in "What stands out" or among the better days: open the chart of its measure and scroll to it
  useEffect(() => {
    if (!focus) return;
    const key = QUIET_KEYS.includes(focus.track) ? "quiet" : rows.some((t) => t.key === focus.track) ? focus.track : null;
    if (!key) return;
    if (key === "quiet") setQuietOpen(true); else setRowOpen(key, true);
    const t = window.setTimeout(() => document.getElementById(anchor(key))?.scrollIntoView?.({ behavior: "smooth", block: "start" }), 60);
    return () => window.clearTimeout(t);
  }, [focus?.at]); // eslint-disable-line react-hooks/exhaustive-deps
  const group = `obs-${tl.profile.id}`;
  const quietDifferent = new Set(person ? [] : days.filter((d) => clearlyDifferent(obs, d, QUIET_KEYS)).map((d) => d.date));
  const hasRef = !!obs.reference && !person;
  const hasBaseline = days.some((d) => d.phase === "baseline");
  const uStart = usualRange(obs, "quiet_start");
  const uEnd = usualRange(obs, "quiet_end");

  // the legends are <div>s, not <p>s: the "?" is a <details>, which may not sit in a paragraph
  const rangeKeys = (typicalFirst: boolean) => {
    const usual = <span key="u"><i className="key-usual" /> usual range ({whose} own usual weeks, mean ± 1 SD)</span>;
    const typical = hasRef ? <span key="t"><i className="key-typical" /> typical range ({typicalBasis(obs)}, middle two thirds)</span> : null;
    const help = <RangeHelp key="h" person={person} name={tl.persona.name} hasRef={hasRef} basis={typicalBasis(obs)} />;
    return typicalFirst ? [typical, usual, help] : [usual, typical, help];
  };
  const baselineKey = hasBaseline ? <span><i className="key-shade" /> Baseline (usual weeks)</span> : null;
  const differentKey = person
    ? <span><i className="kdot" /> clearly different from your usual range</span>
    : <span><i className="kdot kdot-alert" /> clearly different from {whose} usual range{hasRef ? " or the typical range" : ""}, higher or lower
        {rows.some((t) => t.sensitive) ? "; crisis or self-harm sites above their usual level" : ""}</span>;
  const count = (n: number, what: string, how = "clearly different") => n > 0 && (
    <span className={`small diff-count ${person ? "" : "diff-count-alert"}`}>
      <i className={`kdot ${person ? "" : "kdot-alert"}`} /> {n} {n === 1 ? what : `${what}s`} {how}
    </span>
  );

  return (
    <>
      {person && (
        <button className="link small chart-options" aria-expanded={toolbar} onClick={() => setToolbar((t) => !t)}>
          {toolbar ? "Hide chart options" : "Chart options (which days)"}
        </button>
      )}
      {toolbar && (
        <div className="toolbar">
          <div className="seg" role="group" aria-label="Time range">
            {RANGES.map(([k, l]) => (
              <button key={k} className={range === k ? "active" : ""} onClick={() => setRange(k)}>{l}</button>
            ))}
          </div>
          <div className="dates">
            <input type="date" aria-label="From" value={from} onChange={(e) => { setFrom(e.target.value); setRange("custom"); }} />
            <span>–</span>
            <input type="date" aria-label="To" value={to} onChange={(e) => { setTo(e.target.value); setRange("custom"); }} />
          </div>
        </div>
      )}

      <Collapsible defaultOpen label="day and night grid" className="chart-section"
        head={<h3 className="chart-title"><Icon name="clock" /> Day and night</h3>}>
        <p className="sub band-key strip-key">
          <span title="Neutral scale, lightness only">
            fewer minutes in use <span className="strip-ramp" aria-hidden="true">{C.intensity.map((c) => <i key={c} style={{ background: c }} />)}</span> more
          </span>
          <span><i className="key-empty-hour" /> no use (asleep, away or devices off look the same)</span>
          <span><i className="key-night-cols" /> night 22–06 (outside the lines)</span>
          {baselineKey}
          <span><i className="key-nodata" /> no data</span>
        </p>
        <DayHourGrid days={days} selectedDay={selectedDay} onSelectDay={onSelectDay} />
      </Collapsible>

      <Collapsible id={anchor("quiet")} open={quietOpen} onOpenChange={setQuietOpen} label="quiet window chart" className="chart-section"
        head={<>
          <h3 className="chart-title"><Icon name="moon" /> Devices quiet at night</h3>
          {uStart && uEnd && <span className="muted small">usually {fmtClock(uStart.mid)} → {fmtClock(uEnd.mid)}</span>}
          {count(quietDifferent.size, "night")}
        </>}>
        <p className="sub">{person ? "" : "The longest stretch without use overlapping 00:00–06:00; a short check at night does not end it. "}
          Asleep, away or switched off look the same from the network: this is not sleep. And the reverse: someone can sleep
          badly or lie awake without touching a device.{hasFitbit && <> The dashed outline is the sleep {person ? "your" : "the"} {deviceName}
          measured: its estimate, not a sleep lab's.</>}</p>
        <div className="sub band-key">
          <span><i className="key-bar" /> quiet: went quiet → back online</span>
          {rangeKeys(purpose === "assessment")}
          {baselineKey}
          <span><i className="kdot kdot-night" /> use during the quiet window</span>
          {days.some((d) => lastUseLater(d.observed)) && (
            <span title="Short uses after midnight do not end the quiet window. The quiet window is then closer to going to bed, and this line often closer to falling asleep. It can also be a short check after waking up in the night: the network cannot tell the two apart.">
              <i className="key-last-use" /> last use before the long quiet</span>
          )}
          {!person && <span><i className="key-bar key-bar-diff" /> clearly different from the usual{hasRef ? " or typical" : ""} range</span>}
          {hasFitbit && <span title={`From the ${deviceName}, in Swiss time.`
            + " The lighter parts inside are times awake of 5 minutes or more, also lying awake before falling asleep and after waking up."}>
            <i className="key-fitbit" /> asleep ({deviceName})</span>}
          {hasPartial && <span title="The gateway didn't record the whole night (18:00 to 14:00), so the quiet window can be too long.">
            <i className="key-bar key-bar-partial" /> night only partly recorded</span>}
        </div>
        <QuietWindows tl={tl} cols={quietCols} device={deviceName} person={person} different={quietDifferent} selectedDay={selectedDay} onSelectDay={onSelectDay} />
      </Collapsible>

      <div className="day-by-day-head">
        <h3 className="chart-title">Day by day</h3>
        <button className="chip" onClick={() => setOpenRows(allOpen ? new Set() : new Set(rows.map((t) => t.key)))}>
          {allOpen ? "Close all" : "Open all"}
        </button>
      </div>
      <div className="sub band-key">
        {rangeKeys(purpose === "assessment")}
        {baselineKey}
        {differentKey}
      </div>
      <p className="chart-drag-hint phone-only">Showing the last 7 days. Drag a chart sideways for earlier days; all open rows move together.</p>
      <div className="track-rows">
        {rows.map((t) => {
          const u = usualRange(obs, t.key);
          const ty = person ? null : typicalRange(obs, t.key);
          const usualTxt = u && <span key="u" className="muted small">usual {fmtTrack(t.key, u.lo)} – {fmtTrack(t.key, u.hi)}</span>;
          const typTxt = ty && <span key="t" className="muted small typical-txt" title={typicalTitle(ty)}>typical {fmtTrack(t.key, ty.lo)} – {fmtTrack(t.key, ty.hi)}{ty.proxyNote || ty.citation ? " ⓘ" : ""}</span>;
          const nDiff = days.filter((d) => t.sensitive ? (d.observed?.sensitive ?? []).length > 0 : clearlyDifferent(obs, d, t.key, !person)).length;
          return (
            <Collapsible key={t.key} id={anchor(t.key)} open={openRows.has(t.key)} onOpenChange={(o) => setRowOpen(t.key, o)} label={`${t.label} chart`} className="track-row"
              head={<>
                <span className="track-name"><Icon name={trackIcon(t.key)} /> {t.label}</span>
                {purpose === "assessment" ? [typTxt, usualTxt] : [usualTxt, typTxt]}
                {(flagsByTrack.get(t.key) ?? []).map((f) => (
                  <span key={f.id} className={`pill ${flagKind(f) === "alert" ? "pill-alert" : flagKind(f) === "change" ? "pill-change" : "pill-neutral"}`}>
                    <Icon name={flagIcon(f)} size={14} /> {typicalWording(f.title)}
                  </span>
                ))}
                {count(nDiff, "day", t.sensitive ? "above the usual level" : undefined)}
              </>}>
              <TrackChart tl={tl} days={days} track={t.key} person={person} group={group} selectedDay={selectedDay} onSelectDay={onSelectDay} />
            </Collapsible>
          );
        })}
      </div>
    </>
  );
}

/** Hover text of a typical range: its source, citation and proxy caveat (D2). */
function typicalTitle(t: Typical): string {
  return [
    `Typical range: ${t.label}`,
    t.percentiles ? "P16–P84 (central 68 %)" : "mean ± 1 SD (pooled reference)",
    t.citation ? `Source: ${t.citation}` : "",
    t.proxyNote ? `Note: ${t.proxyNote}` : "",
  ].filter(Boolean).join("\n");
}

/** The measures the published norms give a range for, in words: "quiet window and time in use". */
function normTracks(obs: Observed): string {
  const names = obs.tracks.filter((t) => obs.reference?.tracks?.[t.key]).map((t) => t.label.toLowerCase());
  return names.length ? names.join(" and ") : "some measures";
}

/** Names of the reference people when this user may see all of them, else only how many there are. */
export function referencePeople(people: string[] | undefined, n?: number): string {
  const names = people ?? [];
  const total = n ?? names.length;
  if (names.length && names.length === total) return names.join(" and ");
  return `${total} other ${total === 1 ? "person" : "people"}`;
}

function selectedIndex(days: Day[], d: string | null) {
  return days.findIndex((x) => x.date === d);
}

const AXIS_LABEL = { color: C.text2, fontSize: 10 };
const HOURS = Array.from({ length: 24 }, (_, h) => h);
const hh = (h: number) => String(h).padStart(2, "0");

/** Day × hour grid (actogram style, the design of the former Details chart "When the devices were online"):
 * one row per day, oldest at the top, one cell per hour, darker = more minutes in use; lines at 06 and 22 mark the night,
 * a thin line above each Monday the weeks.
 * The day labels are buttons beside the chart (one 20 px row each), so a day can be picked with the keyboard too. */
export function DayHourGrid({ days, selectedDay, onSelectDay }: {
  days: Day[]; selectedDay: string | null; onSelectDay: (d: string) => void;
}) {
  const option = useMemo(() => {
    const sel = selectedIndex(days, selectedDay);
    const weekStart = new Set(days.map((d, y) => (y > 0 && new Date(`${d.date}T12:00:00`).getDay() === 1 ? y : -1)).filter((y) => y > 0));
    // [hour, row, minutes in use]; a day without data has its cells outlined only (minutes -1)
    const data = days.flatMap((d, y) => {
      const a = d.observed?.has_data ? d.observed.active_hourly : null;
      return HOURS.map((h) => [h, y, a ? a[h] : -1]);
    });
    return {
      animation: false,
      grid: { left: DH_LABEL_W, right: 12, top: DH_TOP, bottom: 44 },
      tooltip: {
        formatter: (p: { data: number[] }) => {
          const [h, y, m] = p.data;
          const d = days[y];
          const o = d.observed;
          const head = `<b>${d.weekday} ${fmtDay(d.date)}</b>${d.phase === "baseline" ? ", baseline" : ""}${d.complete ? "" : ", still being recorded"}`;
          if (m < 0 || !o) return `${head}<br/>no data`;
          return `${head}<br/>${hh(h)}:00–${hh(h + 1)}:00: ${m} min in use<br/>in use that day: ${fmtHours(o.online_hours)}${d.complete ? "" : " so far"}`;
        },
      },
      xAxis: {
        type: "category", data: HOURS.map(hh),
        ...axisName("clock time", "hour of day"), nameRotate: 0, nameGap: 26,
        axisLabel: AXIS_LABEL, axisTick: { show: false }, axisLine: { show: false },
      },
      // the day labels are the buttons beside the chart
      yAxis: { type: "category", inverse: true, data: days.map((d) => d.date), axisLabel: { show: false }, axisTick: { show: false }, axisLine: { show: false } },
      series: [{
        type: "custom", data, encode: { x: 0, y: 1, tooltip: [2] },
        renderItem: (_: unknown, api: { value: (i: number) => number; coord: (v: number[]) => number[]; size: (v: number[]) => number[] }) => {
          const [cx, cy] = api.coord([api.value(0), api.value(1)]);
          const [w, h] = api.size([1, 1]);
          const hour = api.value(0);
          const m = api.value(2);
          const isSel = api.value(1) === sel;
          const cell = {
            type: "rect",
            shape: { x: cx - w / 2 + 1, y: cy - h / 2 + 1, width: w - 2, height: h - 2, r: 3 },
            style: m < 0
              ? { fill: "rgba(0,0,0,0)", stroke: isSel ? C.text : C.muted, lineWidth: 1, lineDash: isSel ? null : [1, 2] }
              : { fill: hourColor(m, C.intensity), stroke: isSel ? C.text : null, lineWidth: isSel ? 1 : 0 },
          };
          const x0 = cx - w / 2, y0 = cy - h / 2;
          const lines: object[] = [];
          // night: before the line at 06 and after the line at 22 (one line through all rows)
          if (hour === 6 || hour === 22) lines.push({ type: "line", shape: { x1: x0, y1: y0, x2: x0, y2: y0 + h }, style: { stroke: C.ink, lineWidth: 1.5 }, silent: true });
          // a new week: a thin line above each Monday (the rows keep the 20 px of the day buttons)
          if (weekStart.has(api.value(1))) lines.push({ type: "line", shape: { x1: x0, y1: y0, x2: x0 + w, y2: y0 }, style: { stroke: C.muted, lineWidth: 1 }, silent: true });
          return lines.length ? { type: "group", children: [cell, ...lines] } : cell;
        },
      }],
    };
  }, [days, selectedDay]);
  if (!days.length) return null;
  return (
    <div className="dh-chart">
      <div className="dh-days" style={{ top: DH_TOP, width: DH_LABEL_W - 4 }}>
        {days.map((d) => {
          const o = d.observed;
          const name = `${d.weekday} ${fmtDay(d.date)}`;
          const on = d.date === selectedDay;
          return (
            <button key={d.date} type="button" className={`dh-day${on ? " dh-day-on" : ""}`} aria-pressed={on}
              aria-label={`${name}: ${o?.has_data ? `${fmtHours(o.online_hours)} in use` : "no data"}${d.complete ? "" : ", still being recorded"}`}
              onClick={() => onSelectDay(d.date)}>
              {!d.complete && <span className="dh-sofar">so far</span>}
              <span className={d.phase === "baseline" ? "dh-base" : ""}>{d.weekday.slice(0, 2)} {fmtDay(d.date)}</span>
            </button>
          );
        })}
      </div>
      <Chart option={option} height={DH_TOP + 44 + days.length * DH_ROW} ariaLabel="Minutes in use per hour, one row per day"
        onClick={(p) => { const y = (p.data as number[])?.[1]; if (days[y]) onSelectDay(days[y].date); }} />
    </div>
  );
}
const DH_LABEL_W = 110;   // the day buttons' column
const DH_TOP = 8;
const DH_ROW = 20;        // one day; the buttons have the same height, so they line up with the rows

/** Percentile line for tooltips (clinicians): "later than 85 % of reference nights". */
function pctLine(d: Day, key: string): string {
  const t = percentileText(key, d.observed?.percentile_ref?.[key]);
  return t ? `<br/><span style="color:${C.text2}">${t}</span>` : "";
}

/** The last use before the long quiet, when it is later than going quiet (short uses after midnight were merged
 *  into the quiet window); absent for parents. */
function lastUseLater(o: Day["observed"] | undefined): o is NonNullable<Day["observed"]> & { last_use: number } {
  return !!o && o.last_use !== null && o.last_use !== undefined && o.quiet_start !== null && o.last_use > o.quiet_start;
}

/** One column of the quiet-window chart: a day of the person, or a date in the shown range with only a Fitbit night
 *  (no network data; review of PR 84). The phase of such a date is the one of the column before it. */
export interface QuietCol { date: string; weekday: string; phase: string; day: Day | null; fit: WearableNight | null }

export function quietColumns(days: Day[], fit: WearableNight[] | null): QuietCol[] {
  if (!days.length) return [];
  const byDate = new Map((fit ?? []).map((n) => [n.date, n]));
  const first = days[0].date, last = days[days.length - 1].date;
  const have = new Set(days.map((d) => d.date));
  const cols: QuietCol[] = days.map((d) => ({ date: d.date, weekday: d.weekday, phase: d.phase, day: d, fit: byDate.get(d.date) ?? null }));
  for (const n of fit ?? []) {
    if (have.has(n.date) || n.date < first || n.date > last) continue;
    const weekday = new Date(`${n.date}T12:00:00`).toLocaleDateString("en-GB", { weekday: "short" });
    cols.push({ date: n.date, weekday, phase: "unknown", day: null, fit: n });
  }
  cols.sort((a, b) => (a.date < b.date ? -1 : a.date > b.date ? 1 : 0));
  cols.forEach((c, i) => { if (!c.day && i > 0) c.phase = cols[i - 1].phase; });
  return cols;
}

/** The wearable's nights of the shown dates and its name ("Fitbit"), when the profile has a connected wearable and
 *  this login may see its sleep (the status then has its details); null otherwise, also on any error: the chart
 *  simply has no wearable then. */
function useWearableNights(tl: Timeline, days: Day[]): { nights: WearableNight[]; device: string } | null {
  const pid = tl.profile.id;
  const scripted = !!tl.profile.persona;
  const first = days[0]?.date ?? "", last = days[days.length - 1]?.date ?? "";
  const [nights, setNights] = useState<{ nights: WearableNight[]; device: string } | null>(null);
  useEffect(() => {
    let live = true;
    setNights(null);
    if (scripted || !first) return () => { live = false; };
    api.wearable(pid)
      .then((st) => (st.connected && "last_sync" in st ? api.wearableNights(pid, first, last) : null))
      .then((r) => { if (live) setNights(r ? { nights: r.nights, device: r.device || "Fitbit" } : null); })
      .catch(() => { if (live) setNights(null); });
    return () => { live = false; };
  }, [pid, scripted, first, last]);
  return nights;
}

/** [fell asleep, woke up]: the sleep period without lying awake at its start and end (the awake parts that touch
 *  its edges), as assistant._sleep_bounds does for the assistant (PR 87). */
export function sleepBounds(n: WearableNight): [number, number] {
  let start = n.start_min, end = n.end_min;
  for (const [a, b] of [...n.awake].sort((x, y) => x[0] - y[0])) if (a <= start + 0.5 && b > start) start = b;
  for (const [a, b] of [...n.awake].sort((x, y) => y[1] - x[1])) if (b >= end - 0.5 && a < end) end = a;
  return end > start ? [start, end] : [n.start_min, n.end_min];
}

/** The tooltip lines of a wearable night ("asleep (Fitbit) …", from falling asleep to waking up). */
function fitbitLines(n: WearableNight, device: string): string {
  const [fell, woke] = sleepBounds(n);
  const asleep = n.minutes_asleep !== null ? `, ${fmtHours(n.minutes_asleep / 60)} asleep` : "";
  const before = Math.round(fell - n.start_min), after = Math.round(n.end_min - woke);
  const lying = [before > 0 ? `${before} min before falling asleep` : "", after > 0 ? `${after} min after waking up` : ""]
    .filter(Boolean).join(", ");
  const awake = n.minutes_awake !== null
    ? `<br/>awake ${fmtNum(n.minutes_awake, 0)} min${n.awake_count !== null ? `, ${n.awake_count} time${n.awake_count === 1 ? "" : "s"}` : ""}` : "";
  return `<br/><b>asleep (${device})</b> ${fmtClock(fell)} → ${fmtClock(woke)}${asleep}`
    + (lying ? `<br/>lying awake ${lying}` : "") + awake
    + (n.pending ? `<br/><span style="color:${C.muted}">sleep stages still being processed</span>` : "");
}

/** Sleep-diary style: one bar per night from going quiet to coming back, with the usual and typical times, and a
 *  line at the last use before the long quiet (option A of process/QuietWindowOnset.md). Over it, when the person
 *  shares it, the Fitbit's sleep as a dashed outline with the awake parts lighter, also on dates without network
 *  data; quiet bars of nights the gateway recorded only in part are lighter (process/FitbitQuietChart.md). */
function QuietWindows({ tl, cols, device, person, different, selectedDay, onSelectDay }: {
  tl: Timeline; cols: QuietCol[]; device: string; person: boolean; different: Set<string>; selectedDay: string | null; onSelectDay: (d: string) => void;
}) {
  const option = useMemo(() => {
    const obs = tl.observed;
    const bars = cols.map((c, i) => [i, c.day?.observed?.quiet_start ?? null, c.day?.observed?.quiet_end ?? null,
      lastUseLater(c.day?.observed) ? c.day!.observed!.last_use : null]);
    const fits = cols.map((c, i) => [i, c.fit?.start_min ?? null, c.fit?.end_min ?? null]);
    const dots: [number, number][] = [];
    cols.forEach((c, i) => {
      const o = c.day?.observed;
      if (!o?.active_hourly || o.quiet_start === null || o.quiet_end === null) return;
      for (let h = 0; h < 14; h++) {
        const t = h * 60 + 30;
        if (o.active_hourly[h] > 0 && t > o.quiet_start && t < o.quiet_end) dots.push([i, t]);
      }
    });
    const u = (k: string) => { const r = usualRange(obs, k); return r ? usualBand({ mean: (r.lo + r.hi) / 2, sd: (r.hi - r.lo) / 2 }) : null; };
    const ty = (k: string) => { const r = typicalRange(obs, k); return r ? typicalBand({ p16: r.lo, p50: r.mid, p84: r.hi }) : null; };
    // next to each value the usual and the typical range, each marked "outside" as in TrackChart's tooltip:
    // "went quiet 03:20 (usual 23:12 – 01:44, outside; typical 23:00 – 00:40)"
    const z = obs?.params.deviation_z ?? 1.5;
    const beyond = (dev: number | null | undefined) => dev !== null && dev !== undefined && Math.abs(dev) >= z;
    const rangeTxt = (d: Day, k: string, f: (v: number) => string) => {
      const r = usualRange(obs, k), t = typicalRange(obs, k);
      const parts = [
        r ? `usual ${f(r.lo)} – ${f(r.hi)}${beyond(d.observed?.deviation?.[k]) ? ", <b>outside</b>" : ""}` : "",
        t ? `typical ${f(t.lo)} – ${f(t.hi)}${beyond(d.observed?.deviation_ref?.[k]) ? ", <b>outside</b>" : ""}` : "",
      ].filter(Boolean);
      return parts.length ? ` <span style="color:${C.text2};margin-left:4px">(${parts.join("; ")})</span>` : "";
    };
    // the norms have a range for the length of the quiet window only, not for its start
    const proxyNote = (typicalRange(obs, "quiet_start") ?? typicalRange(obs, "quiet_hours"))?.proxyNote;
    const sel = cols.findIndex((c) => c.date === selectedDay);
    const network = (d: Day) => {
      const o = d.observed;
      const partial = d.night_recorded === "partial";
      if (!o || o.quiet_start === null) {
        return "<br/>no quiet window found (no data, or no use at all)"
          + (partial ? "<br/>the gateway didn't record the whole night" : "");
      }
      return `<br/>went quiet ${fmtClock(o.quiet_start)}${rangeTxt(d, "quiet_start", fmtClock)}${person ? "" : pctLine(d, "quiet_start")}`
        + (lastUseLater(o) ? `<br/>last use before the long quiet ${fmtClock(o.last_use)}` : "")
        + `<br/>back online ${fmtClock(o.quiet_end)}${rangeTxt(d, "quiet_end", fmtClock)}${person ? "" : pctLine(d, "quiet_end")}`
        + `<br/>quiet for ${fmtHours(o.quiet_hours)}${rangeTxt(d, "quiet_hours", fmtHours)}${person ? "" : pctLine(d, "quiet_hours")}`
        + `<br/>use at night (00–06): ${fmtNum(o.night_minutes, 0)} min`
        + (partial ? "<br/>the gateway didn't record the whole night: the quiet window can be too long" : "")
        + (proxyNote ? `<br/><span style="color:${C.muted}">${proxyNote}</span>` : "");
    };
    type Api = { value: (i: number) => number; coord: (v: number[]) => number[]; size: (v: number[]) => number[] };
    const missing = (v: number | null | undefined) => v === null || v === undefined || Number.isNaN(v);
    return {
      animation: false,
      grid: { left: 60, right: 12, top: 8, bottom: 28 },
      tooltip: {
        trigger: "item",
        formatter: (p: { data: number[] }) => {
          const c = cols[p.data[0]];
          if (!c) return "";
          const head = `<b>${c.weekday} ${fmtDay(c.date)}</b>${different.has(c.date) ? ", clearly different" : ""}`;
          return head + (c.day ? network(c.day) : "<br/>no network data for this night") + (c.fit ? fitbitLines(c.fit, device) : "");
        },
      },
      xAxis: { type: "category", data: cols.map((c) => fmtDay(c.date)), axisLabel: AXIS_LABEL, axisTick: { show: false }, axisLine: { lineStyle: { color: C.grid } } },
      yAxis: {
        type: "value", inverse: true, min: -360, max: 840, interval: 120, ...axisName("clock time", ""),
        axisLabel: { ...AXIS_LABEL, formatter: (v: number) => fmtClock(v) }, splitLine: { lineStyle: { color: C.grid } },
      },
      series: [
        {
          type: "custom", data: bars, encode: { x: 0, y: [1, 2] },
          renderItem: (_: unknown, api: Api) => {
            const i = api.value(0), s = api.value(1), e = api.value(2), last = api.value(3);
            if (missing(s) || missing(e)) return null;
            const [x, y0] = api.coord([i, s]);
            const [, y1] = api.coord([i, e]);
            const w = api.size([1, 0])[0] * 0.56;
            const isDiff = different.has(cols[i].date);
            const partial = cols[i].day?.night_recorded === "partial";
            const bar = {
              type: "rect", shape: { x: x - w / 2, y: y0, width: w, height: y1 - y0, r: 4 },
              style: {
                fill: i === sel ? C.intensity[3] : C.intensity[0], opacity: partial ? 0.4 : 1,
                stroke: isDiff ? C.alert : null, lineWidth: isDiff ? 2 : 0,
              },
            };
            if (missing(last)) return bar;
            const [, yl] = api.coord([i, last]);
            return {
              type: "group",
              children: [bar, { type: "line", shape: { x1: x - w / 2 - 2, y1: yl, x2: x + w / 2 + 2, y2: yl },
                                style: { stroke: C.ink, lineWidth: 2 } }],
            };
          },
          markArea: mergeMarkAreas(baselineMarkArea(cols), u("quiet_start"), u("quiet_end"), ty("quiet_start"), ty("quiet_end")),
        },
        {
          // the Fitbit: a dashed outline around the quiet bar, asleep parts lightly filled, awake parts left out
          type: "custom", data: fits, encode: { x: 0, y: [1, 2] }, z: 3,
          renderItem: (_: unknown, api: Api) => {
            const i = api.value(0), s = api.value(1), e = api.value(2);
            const n = cols[i]?.fit;
            if (!n || missing(s) || missing(e)) return null;
            const [x, y0] = api.coord([i, s]);
            const [, y1] = api.coord([i, e]);
            const w = api.size([1, 0])[0] * 0.56 + 8;
            const parts: [number, number][] = [];
            let from = n.start_min;
            for (const [a, b] of n.awake) { if (a > from) parts.push([from, a]); from = Math.max(from, b); }
            if (n.end_min > from) parts.push([from, n.end_min]);
            const asleep = parts.map(([a, b]) => {
              const [, ya] = api.coord([i, a]);
              const [, yb] = api.coord([i, b]);
              return { type: "rect", shape: { x: x - w / 2, y: ya, width: w, height: yb - ya }, style: { fill: C.ink, opacity: 0.16 } };
            });
            const outline = {
              type: "rect", shape: { x: x - w / 2, y: y0, width: w, height: y1 - y0, r: 3 },
              style: { fill: "none", stroke: C.ink, lineWidth: 1.5, lineDash: [4, 3] },
            };
            return { type: "group", children: [...asleep, outline] };
          },
        },
        { type: "scatter", data: dots, symbolSize: 5, itemStyle: { color: C.intensity[7] }, tooltip: { show: false }, silent: true },
      ],
    };
  }, [tl, cols, device, person, different, selectedDay]);
  return <Chart option={option} height={240} ariaLabel="Devices quiet at night, per night"
    scroll={{ visible: 7, total: cols.length, hint: true }}
    onClick={(p) => { const i = (p.data as number[])?.[0]; const d = cols[i]?.day; if (d) onSelectDay(d.date); }} />;
}

/** One track per day with the usual range (fill), the typical range (dashed) and clearly different days. */
function TrackChart({ tl, days, track, person, group, selectedDay, onSelectDay }: {
  tl: Timeline; days: Day[]; track: string; person: boolean; group: string; selectedDay: string | null; onSelectDay: (d: string) => void;
}) {
  const option = useMemo(() => {
    const obs = tl.observed;
    const u = usualRange(obs, track);
    const ty = typicalRange(obs, track);
    const z = obs?.params.deviation_z ?? 1.5;
    const meta = obs?.tracks.find((t) => t.key === track);
    const sensitive = !!meta?.sensitive;
    const vals = days.map((d) => (d.observed ? (d.observed as unknown as Record<string, number | null>)[track] ?? null : null));
    const sel = selectedIndex(days, selectedDay);
    const beyond = (dev: number | null | undefined) => dev !== null && dev !== undefined && Math.abs(dev) >= z;
    // red: clearly different from the usual or the typical range, higher or lower, and crisis/self-harm
    // sites (clinicians, parents; rule 2). The person: dark dots against the own usual range, no red.
    const data = vals.map((v, i) => {
      const diff = clearlyDifferent(obs, days[i], track, !person);
      return {
        value: v, symbolSize: diff ? 8 : 5,
        itemStyle: sensitive ? { color: C.alert } : { color: diff ? (person ? C.ink : C.alert) : C.intensity[2] },
      };
    });
    const [what, unit] = trackAxis(meta ?? { key: track, label: track, unit: "" });
    return {
      animation: false,
      grid: { left: 64, right: 12, top: 8, bottom: 22 },
      tooltip: {
        trigger: "axis",
        formatter: (ps: { dataIndex: number }[]) => {
          const d = days[ps[0]?.dataIndex];
          if (!d) return "";
          const v = vals[ps[0].dataIndex];
          if (sensitive) {
            const s = d.observed?.sensitive ?? [];
            return `<b>${d.weekday} ${fmtDay(d.date)}</b><br/>${s.length ? s.map((x) => `${x.label}: ${x.visits ? visitText({ visits: x.visits, starts: x.starts ?? [], minutes: x.minutes ?? 0 }) : "more than usual"}`).join("<br/>") : "nothing above the usual level"}`;
          }
          const dev = d.observed?.deviation?.[track];
          const dref = d.observed?.deviation_ref?.[track];
          return `<b>${d.weekday} ${fmtDay(d.date)}</b><br/>${fmtTrack(track, v)}`
            + (u ? `<br/>usual ${fmtTrack(track, u.lo)} – ${fmtTrack(track, u.hi)}${beyond(dev) ? ", <b>outside</b>" : ""}` : "")
            + (ty ? `<br/>typical ${fmtTrack(track, ty.lo)} – ${fmtTrack(track, ty.hi)}${beyond(dref) ? ", <b>outside</b>" : ""}` : "")
            + (person ? "" : pctLine(d, track))
            + (ty?.proxyNote ? `<br/><span style="color:${C.muted}">${ty.proxyNote}</span>` : "");
        },
      },
      xAxis: { type: "category", data: days.map((d) => fmtDay(d.date)), axisLabel: { ...AXIS_LABEL, fontSize: 9 }, axisTick: { show: false }, axisLine: { lineStyle: { color: C.grid } } },
      yAxis: sensitive
        ? { type: "value", min: 0, max: 1, interval: 1, ...axisName(what, unit, 36), axisLabel: { ...AXIS_LABEL, fontSize: 9, formatter: (v: number) => (v ? "yes" : "no") }, splitLine: { show: false } }
        : { type: "value", scale: true, splitNumber: 3, ...axisName(what, unit, 40), axisLabel: { ...AXIS_LABEL, fontSize: 9, formatter: (v: number) => (track === "online_hours" ? `${v} h` : fmtNum(v, 0)) }, splitLine: { lineStyle: { color: C.grid } } },
      series: [{
        type: sensitive ? "bar" : "line", data, barWidth: "40%", connectNulls: false, symbol: "circle",
        lineStyle: { width: 1.5, color: C.intensity[1] },
        markArea: mergeMarkAreas(
          baselineMarkArea(days),
          u && !sensitive ? usualBand({ mean: (u.lo + u.hi) / 2, sd: (u.hi - u.lo) / 2 }) : null,
          ty && !sensitive ? typicalBand({ p16: ty.lo, p50: ty.mid, p84: ty.hi }) : null,
        ),
        markLine: sel >= 0 ? { silent: true, symbol: "none", label: { show: false }, lineStyle: { color: C.text, width: 1, type: "solid" }, data: [{ xAxis: sel }] } : undefined,
      }],
    };
  }, [tl, days, track, person, selectedDay]);
  return <Chart option={option} height={track === "sensitive_days" ? 80 : 120} group={group} ariaLabel={`Daily values: ${track}`}
    scroll={{ visible: 7, total: days.length }}
    onClick={(p) => days[p.dataIndex] && onSelectDay(days[p.dataIndex].date)} />;
}
