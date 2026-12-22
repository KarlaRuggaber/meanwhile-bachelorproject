export function fmtNum(v: unknown, digits = 2): string {
  if (typeof v !== "number" || !Number.isFinite(v)) return "–";
  const a = Math.abs(v);
  if (a >= 1e5) return v.toLocaleString("en-US", { notation: "compact", maximumFractionDigits: 1 });
  if (a !== 0 && a < 1e-3) return v.toExponential(1);
  if (Number.isInteger(v)) return v.toLocaleString("en-US");
  return v.toLocaleString("en-US", { maximumFractionDigits: a >= 100 ? 0 : digits });
}

/** A score between 0 and 1 (a daily likelihood, the threshold θ) as a whole percentage. Rounded down, so a day just
 * below the threshold never shows as the threshold itself (L = 0.496 with θ = 0.50 is 49, not 50). The tolerance is
 * for floating point only: a day at 0.5999999999995 (memberships just under 1) is not counted, so it shows 59. */
export function pctOf(v: number): number {
  return Math.floor(v * 100 + 1e-12);   // + 1e-12: 0.58 * 100 is 57.99999999999999
}

/** The same with the unit, for text: "45 %"; "–" without a value. */
export function fmtPct(v: unknown): string {
  return typeof v === "number" && Number.isFinite(v) ? `${pctOf(v)} %` : "–";
}

export function fmtDay(iso: string): string {
  const d = new Date(iso + "T00:00:00");
  return d.toLocaleDateString("en-GB", { day: "2-digit", month: "2-digit" });
}

export function fmtTime(iso: string | null): string {
  if (!iso) return "–";
  // keep the local wall-clock time written in the ISO string (Europe/Zurich)
  const m = iso.match(/T(\d{2}:\d{2})/);
  return m ? m[1] : iso;
}

/** Minutes since local midnight of `day` for an ISO timestamp with offset (wall clock). */
export function minutesInDay(iso: string, day: string): number {
  const [d, t] = iso.split("T");
  const [hh, mm, ss] = t.slice(0, 8).split(":").map(Number);
  const base = hh * 60 + mm + (ss || 0) / 60;
  if (d < day) return 0;
  if (d > day) return 24 * 60;
  return base;
}
