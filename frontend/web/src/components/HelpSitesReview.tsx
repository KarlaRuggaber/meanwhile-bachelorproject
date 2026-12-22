import { useEffect, useState } from "react";
import { api, type HelpHit } from "../api";
import { fmtDay } from "../lib/format";

/** Settings, clinicians and researchers: the sites only the model or a public list counted as help in the last days,
 *  over all people and naming nobody (PR 65: correct the classifier's recall in one place, e.g. sleep-help pages).
 *  "Not relevant" marks one for everyone; it then moves to "Sites marked as not relevant", where it can be undone. */
export function HelpSitesReview({ version = 0, onChanged }: { version?: number; onChanged?: () => void }) {
  const [data, setData] = useState<{ window_days: number; sites: HelpHit[] } | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => { api.helpReview().then(setData).catch(() => setData(null)); }, [version]);
  if (!data) return null;

  const mark = async (h: HelpHit) => {
    if (!window.confirm(`Mark ${h.mark} as not relevant?\n\nThis covers ${h.mark} and every site under it. They will no longer ` +
      "count as a help site, for every person. You can undo this under Sites marked as not relevant.")) return;
    setBusy(h.host); setError(null);
    try {
      await api.markNotRelevant(h.mark);
      onChanged?.();
    } catch (e) {
      setError(String((e as Error).message));
    } finally {
      setBusy(null);
    }
  };

  return (
    <section className="card" aria-labelledby="help-review-title">
      <div className="card-head">
        <h2 id="help-review-title">Help sites the model or a public list counted</h2>
        <p className="sub">Sites counted as mental-health help in the last {data.window_days} days only because the language
          model or a public list said so (not the fixed help lists), over all people, without saying whose. The model leans
          towards counting too much: mark a site that is no help site (for example a sleep-tips page) as not relevant.</p>
      </div>
      {error && <p className="error" role="status">{error}</p>}
      {data.sites.length === 0 ? <p className="muted">None in the last {data.window_days} days.</p> : (
        <ul className="sources-list">
          {data.sites.map((h) => (
            <li key={h.host}>
              <b>{h.host}</b>{" "}
              <span className="muted">{h.visits === 1 ? "1 visit" : `${h.visits} visits`} on {h.dates === 1 ? "1 date" : `${h.dates} dates`},
                last {fmtDay(h.last_day)}, by the {h.source}</span>{" "}
              <button className="link small" disabled={busy !== null} onClick={() => mark(h)}
                title={`Not a help site: stop counting ${h.mark} and the sites under it, for everyone`}>
                {busy === h.host ? "marking…" : "not relevant"}</button>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
