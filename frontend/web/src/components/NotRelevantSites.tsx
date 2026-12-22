import { useEffect, useState } from "react";
import { api, type NotRelevantSite } from "../api";

function when(iso: string): string {
  const d = new Date(iso);
  return d.toLocaleDateString("en-GB", { day: "2-digit", month: "2-digit", year: "numeric" });
}

/** Settings, clinicians and researchers: the sites marked as "not relevant" on a crisis flag (they count as no
 *  crisis or help site, for everyone), each with "Undo". Shown only when the backend answers (professionals). */
export function NotRelevantSites({ version = 0, onChanged }: { version?: number; onChanged?: () => void } = {}) {
  const [sites, setSites] = useState<NotRelevantSite[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => { api.notRelevantSites().then((r) => setSites(r.sites)).catch(() => setSites(null)); }, [version]);
  if (!sites) return null;

  const undo = async (host: string) => {
    try {
      setSites((await api.unmarkNotRelevant(host)).sites);
      setError(null);
      onChanged?.();
    } catch (e) {
      setError(String((e as Error).message));
    }
  };

  return (
    <section className="card" aria-labelledby="not-relevant-title">
      <div className="card-head">
        <h2 id="not-relevant-title">Sites marked as not relevant</h2>
        <p className="sub">Sites a clinician marked on a crisis or self-harm flag as no crisis or help site (for example a
          sleep-help page). They no longer count as one, for every person. The thesis's own values stay as they are.</p>
      </div>
      {error && <p className="error" role="status">{error}</p>}
      {sites.length === 0 ? <p className="muted">None so far.</p> : (
        <ul className="sources-list">
          {sites.map((s) => (
            <li key={s.host}>
              <b>{s.host}</b> <span className="muted">marked by {s.by} on {when(s.at)}</span>{" "}
              <button className="link small" onClick={() => undo(s.host)}>Undo</button>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
