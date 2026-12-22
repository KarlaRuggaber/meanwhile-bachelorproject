import { useEffect, useState } from "react";
import { api, type DayType, type Routine, type RoutineSuggestion, type RoutineSuggestions as Suggestions } from "../api";
import { fmtDay } from "../lib/format";

const DAY: Record<string, string> = { mon: "Monday", tue: "Tuesday", wed: "Wednesday", thu: "Thursday", fri: "Friday", sat: "Saturday", sun: "Sunday" };
const FIELD: Record<string, string> = {
  bedtime: "Bedtime on school or work days", wake: "Wake up on school or work days",
  bedtime_free: "Bedtime on free days", wake_free: "Wake up on free days",
  away_from: "Leave home", away_to: "Back home",
};
const TYPE: Record<string, string> = { away: "Away", home: "At home", free: "Free" };

/** What a suggestion changes, in the form's words: "Wednesday morning", "Bedtime on free days". */
export function suggestionLabel(s: RoutineSuggestion): string {
  return s.field === "week" ? `${DAY[s.day ?? ""] ?? s.day} ${s.half === "am" ? "morning" : "afternoon"}` : FIELD[s.field] ?? s.field;
}

const valueText = (s: RoutineSuggestion, v: string | null) => (v ? (s.field === "week" ? TYPE[v] ?? v : v) : "not set");

/** The routine with one suggestion applied (the form shows it; Save stores it). */
export function applySuggestion(r: Routine, s: RoutineSuggestion): Routine {
  if (s.field === "week") {
    if (!s.day || !s.half) return r;
    return { ...r, week: { ...r.week, [s.day]: { ...r.week[s.day], [s.half]: s.proposed as DayType } } };
  }
  return { ...r, [s.field]: s.proposed };
}

/** The value the form has now for what a suggestion changes (it may differ from the saved plan). */
export function formValue(r: Routine, s: RoutineSuggestion): string | null {
  return s.field === "week" ? (s.day && s.half ? r.week[s.day]?.[s.half] ?? null : null) : r[s.field];
}

/** Whether the form already has the suggested value (applied here, or set by hand). */
export function hasSuggested(r: Routine, s: RoutineSuggestion): boolean {
  return s.field === "week" ? !!s.day && !!s.half && r.week[s.day]?.[s.half] === s.proposed : r[s.field] === s.proposed;
}

/** Suggested changes to the weekly plan from the last four weeks of use. Nothing changes until a
 * suggestion is applied and the form is saved; a dismissed one stays hidden until the page reloads. */
export function RoutineSuggestions({ profileId, value, onChange, person }: {
  profileId: string; value: Routine; onChange: (r: Routine) => void; person: boolean;
}) {
  const [data, setData] = useState<Suggestions | null>(null);
  const [dismissed, setDismissed] = useState<Set<string>>(new Set());
  const [applied, setApplied] = useState<Set<string>>(new Set());
  useEffect(() => {
    let live = true;
    api.routineSuggestions(profileId).then((d) => live && setData(d)).catch(() => live && setData(null));
    return () => { live = false; };
  }, [profileId]);
  if (!data) return null;
  const open = data.suggestions.filter((s) => !dismissed.has(s.id) && !hasSuggested(value, s));
  const done = data.suggestions.filter((s) => applied.has(s.id) && hasSuggested(value, s));
  if (!open.length && !done.length) return null;

  const apply = (ss: RoutineSuggestion[]) => {
    onChange(ss.reduce(applySuggestion, value));
    setApplied((a) => new Set([...a, ...ss.map((s) => s.id)]));
  };
  return (
    <div className="suggest-box" role="region" aria-label="Suggested changes from use">
      <div className="row-between">
        <b>Suggested from {person ? "your" : "the"} last four weeks</b>
        {open.length > 1 && <button type="button" className="btn small" onClick={() => apply(open)}>Apply all</button>}
      </div>
      <p className="muted small">From {data.window.days} days with data ({fmtDay(data.window.from)} to {fmtDay(data.window.to)}),
        {" "}as the network saw them. Nothing changes until you apply a suggestion and save.</p>
      <ul className="suggest-list">
        {open.map((s) => (
          <li key={s.id}>
            <div><b>{suggestionLabel(s)}</b>: {valueText(s, formValue(value, s))} → <b>{valueText(s, s.proposed)}</b></div>
            <div className="muted small">{s.text}</div>
            <div className="suggest-actions">
              <button type="button" className="btn small" onClick={() => apply([s])}
                aria-label={`Apply: ${suggestionLabel(s)} ${valueText(s, s.proposed)}`}>Apply</button>
              <button type="button" className="link small" onClick={() => setDismissed((d) => new Set([...d, s.id]))}
                aria-label={`Dismiss: ${suggestionLabel(s)}`}>Dismiss</button>
            </div>
          </li>
        ))}
      </ul>
      {done.length > 0 && <p className="notice small">{done.length} applied below: click Save to keep {done.length === 1 ? "it" : "them"}.</p>}
      {data.notes.length > 0 && (
        <details className="small muted"><summary>Why some parts have no suggestion</summary>
          <ul>{data.notes.map((n) => <li key={n}>{n}</li>)}</ul>
        </details>
      )}
    </div>
  );
}
