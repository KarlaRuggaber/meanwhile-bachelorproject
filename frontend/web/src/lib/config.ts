import type { Config, CritKey, MfSpec, Timeline } from "../api";

/** The configuration the open person is scored with. /api/config has the original thesis's; a person's timeline sends
 * the criteria (and core criteria) the server used: the C1 and C4 of fasl_config_people.json for real people, the
 * persona's own file (fasl_config_personas/) for the scripted ones. */
export function configFor(base: Config, tl: Pick<Timeline, "criteria" | "gate"> | null): Config {
  if (!tl?.criteria) return base;
  const criteria = tl.criteria;
  const observability = base.observability && (Object.fromEntries(Object.entries(base.observability).map(([c, o]) =>
    [c, { ...o, scored: Object.keys(criteria[c as CritKey] ?? {}).length > 0 }])) as Config["observability"]);
  return { ...base, criteria, core: tl.gate?.params?.core ?? base.core, ...(observability ? { observability } : {}) };
}

/** The outer end of a band without a limit there: the config has ±1e30 for it. */
export const isOpen = (edge: number) => !Number.isFinite(edge) || Math.abs(edge) >= 1e9;

/** Which side of a metric counts towards the criterion, from the band's shape as the assistant's risk_direction:
 * a band open below rises towards low values; `invert` flips it. */
export function countsWhen(mf: MfSpec | undefined): "high" | "low" {
  if (!mf) return "high";
  const low = isOpen(mf.lo) && !isOpen(mf.hi);
  return low !== !!mf.invert ? "low" : "high";
}
