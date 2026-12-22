import { useEffect, useState } from "react";
import { api, type NormsList, type Observed, type ObservedTrack } from "../api";

/** Whether a published norm gives a range (a spread between people) or only a centre, shown as a point. */
const GIVES_RANGE = new Set(["mean_sd", "mean_sd_by_age"]);

/** "Maslowsky et al. 2014" from a full citation ("Maslowsky J, Ozer EJ. Developmental trends ... 2014;54(6) ..."). */
export function shortCitation(citation: string): string {
  const surname = citation.split(/[ ,]/)[0] ?? citation;
  const authors = citation.split(".")[0] ?? "";
  const year = citation.match(/\b(19|20)\d{2}\b/)?.[0];
  return `${surname}${authors.includes(",") ? " et al." : ""}${year ? ` ${year}` : ""}`;
}

/** "About the data", clinicians and parents: what "usual" and "typical" mean, which typical range the portal uses
 *  now, and the published norms (TODO 03.12.: sources for the norm ranges). A scripted persona is compared with the
 *  other personas; a real person with the norms, until enough other real people can be compared with
 *  (api.typical_reference). The person never sees a typical range, so this section is not on their page. */
export function TypicalRangeSources({ reference, tracks, scripted = false }: {
  reference?: Observed["reference"]; tracks?: ObservedTrack[]; scripted?: boolean;
}) {
  const [norms, setNorms] = useState<NormsList | null>(null);
  useEffect(() => { api.norms().then(setNorms).catch(() => setNorms(null)); }, []);
  const trackLabel = (key: string | null) =>
    key === null ? "Context only" : tracks?.find((t) => t.key === key)?.label ?? key;
  const pooled = reference?.source !== "external";
  const n = reference?.n_people ?? reference?.people?.length;
  const group = reference?.group;

  return (
    <section className="card" aria-labelledby="typical-sources-title">
      <div className="card-head">
        <h2 id="typical-sources-title">Where the typical range comes from</h2>
        <p className="sub">Two ranges appear next to a person's values.</p>
      </div>
      <ul className="sources-terms">
        <li><b>Usual</b>: the person's own range, from their own usual weeks (the baseline). It shows a change in
          this person.</li>
        <li><b>Typical</b>: the range of a comparison group, the middle two thirds of its days (16th to 84th
          percentile). It shows how this person compares with others, also before they have usual weeks of their own.</li>
      </ul>

      <h3>Used now</h3>
      {!reference ? (
        <p className="muted">No typical range yet: the comparison group has too few days.</p>
      ) : pooled ? (
        <p>{reference.label ?? "Other people's usual weeks"}
          {n ? `: ${n === 1 ? "1 person" : `${n} people`}` : ""}{reference.n_days ? `, ${reference.n_days} days` : ""}.
          {" "}{scripted
            ? <>By default these are the baseline weeks of the study's scripted test persons, who follow an everyday routine
              without symptoms; real volunteers can be added.</>
            : <>These are other real people whose days count as typical (Settings, "Counts as typical reference"); the study's
              scripted test persons are not among them.</>} A small group that mixes routines (student, office job) can make a
          lifestyle look like a difference.</p>
      ) : (
        <>
          <p>Published norms{reference.age_band ? ` for ages ${reference.age_band.replace("-", "–")}` : ""}. Each norm describes a
            behaviour our measure only stands in for (hover over a typical range in the overview to see how they differ).
            Measures without a range below are only compared with the person's own usual weeks.</p>
          {group && <p>Real people are compared with the norms until there are {group.needed} other real people to compare with,
            each with at least {group.days} days that count as typical (Settings, "Counts as typical reference") and with
            "in use" counted the same way. Now: {group.people}. The study's scripted test persons never count.</p>}
        </>
      )}

      <h3>Published norms</h3>
      <p className="muted small">There are no published norms for network data. These studies measured the behaviour a
        measure stands in for (sleep, screen time, phone use at night), so they are only proxies. {scripted
          ? "The portal can use them instead of the comparison group"
          : "The portal uses them for a real person until there are enough other people to compare with"}{norms ? ` (age band ${norms.age_band.replace("-", "–")} years)` : ""}. "Range": the
        study gives a spread between people; "point only": just an average, shown for orientation.</p>
      {!norms ? (
        <p className="muted small">The list of sources could not be loaded.</p>
      ) : (
        <ul className="sources-list">
          {norms.entries.map((e) => {
            const src = norms.sources[e.source];
            const cite = src ? shortCitation(src.citation) : e.source;
            return (
              <li key={e.id}>
                <b>{trackLabel(e.track)}</b>
                {": "}{src?.url ? <a href={src.url} target="_blank" rel="noreferrer" title={src.citation}>{cite}</a> : cite}
                <span className="muted">, {e.label} · {e.track === null ? "context only" : GIVES_RANGE.has(e.stat) ? "range" : "point only"}</span>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
