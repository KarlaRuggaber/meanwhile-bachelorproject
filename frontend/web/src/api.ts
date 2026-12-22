// Types and fetchers for the backend API (frontend/backend/cmn_frontend/api.py).

export type CritKey = "C1" | "C2" | "C3" | "C4" | "C5" | "C6" | "C7" | "C8" | "C9";
export const CRIT_KEYS: CritKey[] = ["C1", "C2", "C3", "C4", "C5", "C6", "C7", "C8", "C9"];

export interface MfSpec { type: string; lo: number; mid: number; hi: number; invert?: boolean }
export interface MetricSpec { w: number; mf: MfSpec; bom?: string }

export interface Config {
  M: number; N: number; theta: number; tau: number; core: string[];
  criteria: Record<CritKey, Record<string, MetricSpec>>;
  criterion_names: Record<CritKey, string>;
  metric_labels: Record<string, string>;
  metric_criterion: Record<string, CritKey>;
  fasl_config_path: string;
  // clinicians and parents only:
  observability?: Record<CritKey, Observability>;
  risk_criteria?: Record<string, CritKey[]>;
  risks?: { id: string; title: string; track: string; icon?: string }[];
}

export type Role = "single" | "multi";
/** `professional`: clinicians and researchers (a multi login with professional); parents are multi without it. */
export interface Me { username: string; role: Role; profiles: string[]; professional?: boolean }

export interface ProfileListItem {
  id: string; name: string; condition: string; source: string; scripted: boolean;
  first_day: string | null; last_day: string | null; n_days: number;
  config: Profile;
  attention?: ProfileAttention;   // added by the backend (v3); absent until then
}

/** What needs a clinician's look per person: new flags, and whether crisis/self-harm sites appeared. */
export interface ProfileAttention { flags: number; alert: boolean }
/** Same as ProfileAttention (K1 name). */
export type Attention = ProfileAttention;

export interface DeviceRef { ip: string; label: string }

/** A person: a name, a traffic source, and their devices (or all devices of the source). The id is drawn by the
 *  server (p and five characters). `source` is "" until the phone's first data arrives (dataset gw_<id>_a). */
export interface Profile {
  id: string; name: string; source: string; all_devices: boolean; devices: DeviceRef[];
  baseline_first: string | null; baseline_last: string | null; persona: string | null; view_key: string;
  reference: "none" | "baseline" | "all" | null; reference_mode: "none" | "baseline" | "all";
  /** who added the person, and the clinicians assigned to them (not shown to the person) */
  created_by?: string | null; clinicians?: string[];
}

export interface Source { source: string; n_days: number; first_day: string | null; last_day: string | null; has_plan: boolean }

export interface SourceDevice {
  ip: string; packets: number; days: number; last_seen: string | null;
  label: string; role: string; assigned_to: string[];
}

/** The form. No id: the server draws it, and refuses a new person that comes with one. */
export interface ProfileBody {
  name: string; source: string; all_devices: boolean; devices: DeviceRef[];
  baseline_first: string | null; baseline_last: string | null;
  reference?: "none" | "baseline" | "all" | null;
  /** Only when adding a person (process/Registration.md 3.4): under 18 needs `guardian_agreed`. */
  under_18?: boolean; guardian_agreed?: boolean;
}

export type Expectation = "present" | "no" | "elevated" | "borderline" | "flag";
export interface PersonaMeta {
  id: string; source: string; scripted: boolean;
  name: string; condition: string; profile: string | null; baseline_profile: string | null;
  summary: string;
  expected: Partial<Record<CritKey, { present: Expectation; note: string }>>;
  episode: { expected: string; note: string } | null;
}

export interface MetricPart { value: number | null; mu: number; w: number }

export interface GroundTruthSummary {
  n_blocks: number; n_profile_blocks: number; n_sensitive: number; n_failed: number;
  n_not_run: number; profile_blocks: Record<string, number>;
}

export interface Day {
  date: string; weekday: string; phase: string; complete: boolean;
  n_partitions: number; packets_kept: number;
  first_packet: string | null; last_packet: string | null; computed_at: string;
  /** Whether the gateway recorded the night before this day, 18:00 to 14:00 (backend api._night_recorded): the
   *  quiet bar of a "partial" night can be too long. null for the day still running without recorded slots. */
  night_recorded?: "ok" | "partial" | null;
  ground_truth: GroundTruthSummary | null;   // only for scripted sources
  metrics: Record<string, number | string | boolean | null>;
  hourly: number[] | null;   // packets per hour of the day
  observed?: DayObserved | null;
  L: Record<CritKey, number | null>;
  parts: Partial<Record<CritKey, Record<string, MetricPart>>>;
}

/** "current" = the clinical phase of a scripted run, or the recent days of live traffic. */
export type PhaseKey = "baseline" | "current";

export interface PhaseInfo {
  days: number; n_phase_days: number; total_present: number; core_present: boolean; episode: boolean;
  criteria: Partial<Record<CritKey, { days_over: number; present: boolean }>>;
  planned_first: string | null; planned_last: string | null; planned_days: number;
  counted: string[]; in_progress: string[];
}

/** Layer 1: what the network saw on a day (times in minutes from midnight; negative = evening before). */
export interface DayObserved {
  quiet_start: number | null; quiet_end: number | null; quiet_hours: number | null;
  /** The last use before the long quiet (minutes from midnight): often close to falling asleep, but
   *  it can also be a short check after waking up in the night. The person and
   *  professionals only, not parents (backend PARENT_HIDDEN_OBSERVED). */
  last_use?: number | null;
  online_hours: number | null; night_minutes: number | null;
  chat_sessions: number | null; sites: number | null;
  call_minutes?: number | null;       // minutes on calls (null: not measured on this day)
  calls?: { start: number; minutes: number; video: boolean }[];   // start: minutes from midnight
  active_hourly: number[] | null;     // minutes in use per hour
  has_data: boolean;
  deviation: Record<string, number | null>;   // z against the person's usual range
  deviation_ref?: Record<string, number | null>;   // z against the typical range (from percentile_ref; clinicians and parents)
  quiet_start_sd7?: number | null;   // SD of the went-quiet time over the last 7 nights (min)
  sensitive?: { metric: string; label: string; value: number | null; visits?: number; starts?: string[]; minutes?: number }[];   // clinicians and parents only
  site_visits?: Record<string, { visits: number; starts: string[]; minutes: number }>;   // per site group (clinicians and parents)
  sensitive_days?: number;
  percentile_ref?: Record<string, number | null>;   // v3 (K1): position in the typical range, 0–100, per track
  in_use_note?: string;   // organisation rule: much of the traffic had no hostname (calls, games), use may be missing
}

export interface ObservedTrack {
  key: string; label: string; unit: string; sensitive: boolean;
  risk: number[];          // direction(s) that count as a risk: 1 higher than usual, -1 lower
  icon?: string;           // Icon name
}
export interface BetterDay { date: string; items: { track: string; text: string }[] }
export interface RiskFlag {
  id: string; title: string; track: string; direction: number; days: string[]; count: number;
  window: number; unit: string; phrase: string; text: string; sensitive: boolean; names?: string[];
  basis: "own" | "reference";     // compared with the person's usual weeks, or with the typical range
  kind?: "risk" | "change";       // v3 (K1): change = notable change in the other direction, "to discuss"
  icon?: string;                  // v3 (K1): one of the Icon names
  sensitivity?: string;
  /** Crisis or self-harm flag, professionals only: the most visited sites behind it (expert call 03.12.). */
  sites?: FlagSite[];
}
export type FlagKind = "risk" | "change";
/** A site behind the crisis flag: `mark` is the domain a "not relevant" mark covers; crisis-list sites are not markable. */
export interface FlagSite { host: string; visits: number; mark: string; markable: boolean }
/** Settings: a site only the model or a public list counted as help (backend sites.model_help_hits), over all people. */
export interface HelpHit { host: string; mark: string; source: "model" | "public list"; visits: number; dates: number; last_day: string }
/** A site marked as "not relevant" (no crisis or help site), for everyone; backend sites.NotRelevantStore. */
export interface NotRelevantSite { host: string; by: string; at: string }
export type ReferenceSource = "pooled" | "external";
export type AgeBand = "15-18" | "19-24";

/** Typical range of one track: P16-P84 (central 68 %), with the source for external norms. */
export interface TypicalTrack {
  p16: number; p50: number; p84: number; n?: number;
  citation?: string; proxy_note?: string; label?: string; location?: string; population?: string; url?: string;
  normal_assumption?: boolean; day?: string; age?: number[] | null;
}
/** A published centre without a spread (median, mean, pooled mean): shown, never used for percentiles. */
export interface NormPoint {
  stat: string; unit: string; values: Record<string, number>; ci95?: Record<string, number[]> | null;
  citation: string; proxy_note: string; label: string; location: string; population: string; url: string;
  age?: number[] | null; age_note?: string | null;
}
/** The typical (reference-group) range: other people's usual weeks (pooled) or published norms (external). */
export interface TypicalReference {
  source: ReferenceSource;
  label: string;                  // "typical (other people's usual weeks)" / "typical 15–18 y (published norms, proxies)"
  tracks: Record<string, TypicalTrack>;
  normal_assumption?: boolean;    // percentiles from mean ± SD under a normal assumption
  available?: ReferenceSource[];
  age_band?: AgeBand;             // external only
  points?: Record<string, NormPoint[]>;   // external only
  context?: (Omit<NormPoint, "values"> & { values: Record<string, number> | null; iqr?: number[] | null })[];
  // v2 fields, kept
  stats: Record<string, { mean: number; sd: number; n: number }>; n_days: number; people: string[];
}
/** Published norms for "About the data" (backend norms.json via /api/norms). */
export interface NormSourceInfo { citation: string; url: string; population: string; method: string }
export interface NormEntry {
  id: string; source: string; track: string | null; stat: string; unit: string; label: string; location: string;
  proxy_note: string; age?: number[] | null; age_note?: string | null;
}
export interface NormsList { sources: Record<string, NormSourceInfo>; entries: NormEntry[]; age_bands: AgeBand[]; age_band: AgeBand }
/** v3 (K1): typical range per track as percentiles (P16–P84 = central 68 %). */
export interface ReferenceTrack { p16: number; p50: number; p84: number; n?: number; citation?: string; proxy_note?: string }
export interface Observed {
  tracks: ObservedTrack[];
  usual: Record<string, { mean: number; sd: number; n: number }>;
  // v2: stats (mean ± SD of the pooled reference); v3 (K1): source, label, tracks (percentiles)
  reference: {
    stats?: Record<string, { mean: number; sd: number; n: number }>; n_days?: number;
    people?: string[];      // only the reference people this user may see
    n_people?: number;      // everyone in the reference group
    source?: "pooled" | "external"; label?: string; tracks?: Record<string, ReferenceTrack & Partial<TypicalTrack>>;
    // v3 (K1) extras, see TypicalReference
    normal_assumption?: boolean; available?: ReferenceSource[]; age_band?: AgeBand;
    /** A real person without an explicit source: how many other real people are in the comparison group with enough
     *  days, and how many it takes before their weeks replace the published norms. Never set for a scripted persona. */
    group?: { people: number; needed: number; days: number };
    points?: Record<string, NormPoint[]>; context?: TypicalReference["context"];
  } | null;
  flags: RiskFlag[];
  /** Single recent days on which a measure was clearly better than the usual range (observed.better_days). */
  better_days?: BetterDay[];
  params: { active_packets: number; active_rule?: InUseRule; active_orgs?: number | null;
    /** Organisation rule: packets without a hostname per 5 minutes that also count (calls, games); null: off. */
    active_hostless?: number | null;
    /** Organisation rule: a device's own cutoff (by device name), e.g. a laptop left on at night. */
    active_device_cutoffs?: Record<string, number> | null;
    /** Organisation rule: devices (by name) whose lone 5 minutes between 00:00 and 06:00 do not count (laptop night rule). */
    active_night_isolated?: string[] | null;
    /** Why the organisation rule is (not) used: ok, off, no_data, missing (days not recomputed yet), outdated (older lists). */
    active_rule_reason?: "ok" | "off" | "no_data" | "missing" | "outdated" | null;
    deviation_z: number; flag_days: number; flag_window: number;
    sensitive_window: number; night_from_hour: number; night_to_hour: number;
    irregular_window?: number; typical_range?: [number, number]; changes?: boolean };
}

export interface Note { id: string; date: string; text: string; author: string; created: string }

export type DayType = "away" | "home" | "free";
export const WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"] as const;
export type Weekday = typeof WEEKDAYS[number];
export interface NamedDevice { id?: string; name: string; kind: string; shared: boolean; ip?: string | null }
/** The patient's routine (onboarding, changeable later). */
export type Half = "am" | "pm";
/** One weekday: the morning (until about noon) and the afternoon. */
export type HalfDays = Record<Half, DayType>;
export interface Routine {
  week: Record<Weekday, HalfDays>;
  away_from: string | null; away_to: string | null;
  bedtime: string | null; wake: string | null; bedtime_free: string | null; wake_free: string | null;
  devices: NamedDevice[]; note: string;
}
export interface AwayPeriod { id?: string; from: string; to: string; reason: string }
/** A suggested change to the routine from the last four weeks of use (backend routine_suggest.py). */
export interface RoutineSuggestion {
  id: string;
  field: "week" | "away_from" | "away_to" | "bedtime" | "wake" | "bedtime_free" | "wake_free";
  day?: Weekday; half?: Half;            // field "week"
  current: string | null; proposed: string;
  n: number;                             // days behind it
  text: string;                          // the evidence, in plain words
}
export interface RoutineSuggestions { suggestions: RoutineSuggestion[]; notes: string[]; window: { from: string; to: string; days: number } }
export type Sensitivity = "strict" | "standard" | "relaxed";
/** The clinician's setup (clinicians and parents only). */
export interface Clinical {
  history: string; concerns: string; treatment: string; criteria: CritKey[];
  focus: Record<string, { enabled: boolean; sensitivity: Sensitivity }>;
  normals: Record<string, { min: number | null; max: number | null }>;
  purpose?: CarePurpose;
  change_flags?: boolean | null;    // null: default (on)
}
/** Why a person is monitored: assessment (status vs. the typical range first) or treatment
 *  monitoring (change over time first, "notable change" flags on by default). */
export type CarePurpose = "assessment" | "treatment";
export interface Care {
  routine: Routine | null; away_periods: AwayPeriod[]; clinical: Clinical | null;
  updated: Record<string, { by: string; at: string }>;
  purpose?: CarePurpose;            // clinicians and parents only; "assessment" without a setup
  change_flags?: boolean;           // effective: whether "notable change" flags are shown
}
export interface FocusSuggestion {
  criteria: { criterion: CritKey; priority: "high" | "medium" | "low"; reason: string }[];
  risks: { id: string; enabled: boolean; sensitivity: Sensitivity; reason: string }[];
  caveats: string[];
}
export interface Observability { level: "good" | "partial" | "none"; observes: string; cannot: string; caveats: string[]; scored: boolean }
export type SeenMarks = Record<string, { last_day: string; by: string; at: string }>;

export interface Timeline {
  profile: Profile & { has_plan: boolean; phase_labels: Record<PhaseKey, string> };
  persona: PersonaMeta;
  /** waiting: no source yet (the phone's first data has not arrived); pending: a source, no day computed yet */
  status: "ready" | "pending" | "waiting";
  days: Day[];
  /** The criteria this person is scored with (real people: C4 without the wake time); /api/config has the thesis's. */
  criteria?: Record<CritKey, Record<string, MetricSpec>>;
  gate: {
    params: { theta: number; N: number; M: number; core: string[]; min_present: number };
    /** Per-phase gate with the configured parameters (the UI recomputes it for its sliders). */
    phases: Record<PhaseKey, PhaseInfo>;
    /** Rolling window over the last M days: optional extra view, mixes phases. */
    rolling: { present: Partial<Record<CritKey, boolean[]>>; episode: boolean[]; note: string };
  };
  baseline_stats: Record<string, { mean: number; sd: number; n: number }>;
  observed?: Observed;
  notes?: Note[];            // clinicians and parents only
  care?: Care;
  seen?: SeenMarks;          // flags marked as seen (clinicians and parents only)
}

export interface Block {
  block_id: string; start: string; end: string; device: string; activity: string;
  profile_block: string; phase: string; plan_day: string; mix: string; flag: string;
  profile: string; companion_of: string; started_at: string | null; late_s: number | null;
  exited_at: string | null; exit_code: number | null; status: string;
}

/** How "in use" is counted: packets per 5 minutes, or different organisations per 5 minutes and device. */
export type InUseRule = "packets" | "orgs";

export interface DayDetail {
  profile: string; date: string;
  activity: {
    bin_minutes: number; total: number[]; devices: Record<string, number[]>;
    orgs?: number[]; orgs_devices?: Record<string, number[]>; orgs_version?: string; orgs_unknown_share?: number | null;
    orgs_hostless?: number[]; orgs_hostless_devices?: Record<string, number[]>;
  } | null;
  blocks: Block[];
  packets_raw: number; packets_kept: number; n_partitions: number;
  last_partition_start: string | null;
}

export class ApiError extends Error {
  /** `body`: the error's JSON, e.g. the invite routes' 410 with `status` (used, revoked or expired). */
  constructor(public status: number, message: string, public body?: unknown) { super(message); }
}

/** Called when the session is gone (401), so the app can show the login again. */
let onUnauthorized: () => void = () => undefined;
export const setUnauthorizedHandler = (f: () => void) => { onUnauthorized = f; };

/** The demo build (VITE_DEMO=1, process/DemoPortal.md) answers from a snapshot in the browser instead of /api.
 *  `__DEMO__` is a build-time constant (vite.config.ts): in the normal build these branches and src/demo/ are
 *  left out. Errors keep their status, so the components handle them as the real API's. */
async function viaDemo<T>(path: string, f: (d: import("./demo/demoApi").DemoBackend) => Promise<unknown>): Promise<T> {
  const { demo } = await import("./demo/demoApi");
  try {
    return await f(demo()) as T;
  } catch (e) {
    const err = e as { status?: number; message?: string };
    if (typeof err.status !== "number") throw e;
    if (err.status === 401 && path !== "/api/login") onUnauthorized();
    throw new ApiError(err.status, err.message ?? "");
  }
}

async function call<T>(method: string, path: string, body?: unknown): Promise<T> {
  if (__DEMO__) return viaDemo<T>(path, (d) => d.call(method, path, body));
  const r = await fetch(path, {
    method, credentials: "same-origin",
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!r.ok) {
    let msg = `${r.status} ${r.statusText}`;
    let data: unknown;
    try { data = await r.json(); const d = (data as { detail?: unknown }).detail; msg = typeof d === "string" ? d : JSON.stringify(d); } catch { /* not JSON */ }
    if (r.status === 401 && path !== "/api/login") onUnauthorized();
    throw new ApiError(r.status, msg, data);
  }
  return r.json() as Promise<T>;
}
const get = <T,>(path: string) => call<T>("GET", path);
const enc = encodeURIComponent;

export type AssistantProviderId = "anthropic" | "local";
export interface AssistantProvider { id: AssistantProviderId; label: string; default_model: string; default_base_url?: string }
export interface AssistantStatus {
  enabled: boolean; notice: string;
  // multi-profile users only:
  model?: string; default_model?: string; has_key?: boolean;
  provider?: AssistantProviderId; base_url?: string; providers?: AssistantProvider[]; has_claude_key?: boolean;
  fallback?: boolean;         // local: Claude answers when the local model cannot be reached
  fallback_ready?: boolean;   // ... and Claude credentials exist
}
export interface AssistantSettingsBody {
  enabled: boolean; model: string; api_key?: string | null;
  provider?: AssistantProviderId; base_url?: string | null; fallback?: boolean | null;
}
export interface AssistantCheck { ok: boolean; message: string; models: string[] }
/** Email notifications for clinicians and researchers (backend notify.py). */
export interface NotifySettings { enabled: boolean; email: string; digest_hour: number; immediate: boolean; names: boolean }
export interface NotifyStatus extends NotifySettings {
  configured: boolean; digest_hours: number[]; day_hours: [number, number]; last_sent: string | null;
}
/** One thing an answer was based on (the backend's sources.py validates and fills it from the data). */
export interface SourceItem {
  kind: "day" | "metric" | "criterion" | "flag" | "wearable";
  id: string;                    // day: ISO date; metric: observed track or metric code; criterion: C1..C9 (clinician) or area name; flag: flag id; wearable: "wearable_sleep" (values: the nights the answer used)
  name: string;                  // display name; the person view has area names, never criterion codes
  icon: string | null;           // an Icon name, when one has a fixed meaning
  unit: string | null;
  values: { day: string; text: string }[];   // the value on a day, as text from the data
  usual: string | null;          // the usual range, as text
  detail: string | null;
  code: string | null;           // clinician only: criterion code, or the metric code of a scored metric
  days: string[];                // days to jump to
}
export interface AnswerSources { items: SourceItem[]; fallback: boolean; no_data: boolean; sig?: string }   // sig: the server signs the answer shown
export interface ChatTurn { role: "user" | "assistant"; content: string; sources?: AnswerSources }

/** ASCII record separator: after the answer text, the stream carries one record, this character and JSON. */
export const RECORD_SEP = "\x1e";

/**
 * Splits the answer stream into text and the final sources record. The record is never passed to
 * onText, however the stream is cut into chunks; it is parsed at the end (a broken record is dropped).
 */
export function splitSources(onText: (t: string) => void, onSources?: (s: AnswerSources) => void) {
  let record: string | null = null;
  return {
    push(chunk: string) {
      if (record !== null) { record += chunk; return; }
      const i = chunk.indexOf(RECORD_SEP);
      if (i < 0) { if (chunk) onText(chunk); return; }
      if (i > 0) onText(chunk.slice(0, i));
      record = chunk.slice(i + 1);
    },
    end() {
      if (record === null) return;
      try {
        const s = JSON.parse(record) as AnswerSources;
        if (s && Array.isArray(s.items)) onSources?.(s);
      } catch { /* a cut-off record: no sources shown */ }
      record = null;
    },
  };
}

/** Ask the explanation assistant; calls onText for every streamed chunk and onSources once at the end. */
async function ask(id: string, messages: ChatTurn[], focus: string | null, onText: (t: string) => void,
  onSources?: (s: AnswerSources) => void): Promise<void> {
  if (__DEMO__) return viaDemo<void>("/api/assistant", (d) => d.ask(id, messages, focus, onText, onSources));
  const r = await fetch(`/api/profiles/${encodeURIComponent(id)}/assistant`, {
    method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" },
    // the sources of earlier answers stay in the browser; the model gets the conversation text only, and
    // each earlier answer goes back with the server's signature (a changed or made-up answer is left out)
    body: JSON.stringify({
      messages: messages.map(({ role, content, sources }) => (role === "assistant" && sources?.sig
        ? { role, content, sig: sources.sig } : { role, content })),
      focus,
    }),
  });
  if (!r.ok || !r.body) {
    let msg = `${r.status} ${r.statusText}`;
    try { const d = (await r.json()).detail; msg = typeof d === "string" ? d : msg; } catch { /* not JSON */ }
    if (r.status === 401) onUnauthorized();
    throw new ApiError(r.status, msg);
  }
  const reader = r.body.getReader();
  const dec = new TextDecoder();
  const split = splitSources(onText, onSources);
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    split.push(dec.decode(value, { stream: true }));
  }
  split.push(dec.decode());
  split.end();
}

export interface SpeechStatus { available: boolean; max_seconds?: number }
export interface Transcript { text: string; language?: string | null; seconds?: number | null }

/** Send a recording to the local speech-to-text service (Whisper on the portal's own machine). */
async function transcribe(audio: Blob): Promise<Transcript> {
  if (__DEMO__) throw new ApiError(403, "Dictation is off in the demo.");
  const r = await fetch("/api/transcribe", {
    method: "POST", credentials: "same-origin",
    headers: { "Content-Type": audio.type || "audio/webm" }, body: audio,
  });
  if (!r.ok) {
    let msg = `${r.status} ${r.statusText}`;
    try { const d = (await r.json()).detail; if (typeof d === "string") msg = d; } catch { /* not JSON */ }
    if (r.status === 401) onUnauthorized();
    throw new ApiError(r.status, msg);
  }
  return r.json() as Promise<Transcript>;
}

/** Who besides the person may see their wearable's nights, and whether they go into the thesis comparison
 *  (`research`, backend wearables.py and wearable_compare.py). */
export interface WearableShare { clinicians: boolean; parents: boolean; assistant: boolean; research: boolean }
/** A wearable the person can pick in My week (backend wearables.DEVICES; for now only Fitbit, id "google"). */
export interface WearableDevice { id: string; name: string; via: string; available: boolean; reason: string }
/** A person's wearable connection (one at a time; for now a Fitbit through the Google Health API). `status`:
 *  "off", "connected", or "reconnect" (the device's service no longer accepts it). `available`: false when the
 *  server has no wearable set up, or for scripted people. `device`: the connected one's name, for everybody. */
export interface WearableStatus {
  available: boolean; reason: string; connected: boolean; status: "off" | "connected" | "reconnect";
  device?: string | null;
  /** What the person can pick (and which others are not supported yet); for the person. */
  devices?: WearableDevice[]; other_wearables?: string;
  /** The details: for the person, and for whom the person allowed to see the nights; absent for everybody else. */
  source?: string | null; connected_at?: string | null; last_sync?: string | null; last_night?: string | null;
  nights?: number; error?: string | null;
  /** The person's choices: for the person only. */
  share?: WearableShare;
}
/** After disconnecting: `revoked` false when Google did not confirm (the access may still be active there). */
/** A wearable night in the short form for the quiet-window chart (backend wearables.chart_night): in the gateway's
 *  time (Europe/Zurich), minutes from midnight of `date`, negative = the evening before. */
export interface WearableNight {
  date: string; start_min: number; end_min: number;
  /** awake parts of 5 minutes or more, [from, to] in the same minutes */
  awake: [number, number][];
  minutes_asleep: number | null; minutes_awake: number | null; awake_count: number | null;
  /** Google has not finished the sleep stages yet */
  pending: boolean;
}

export interface WearableDisconnected extends WearableStatus { revoked: boolean | null; google_connections_url: string }

/** Extra fields of a saved profile: no data yet, no source yet, and the devices the laptop night rule no longer
 *  applies to. */
export type ProfileSaved = { pending: boolean; waiting?: boolean; night_isolated_dropped?: string[] };

// ---- logins of a person: invites, reset links, assigned clinicians (process/Registration.md 3.3, 3.9) ----

export type InviteKind = "patient" | "parent" | "clinician" | "reset";
export type InviteStatus = "open" | "used" | "revoked" | "expired";
/** An invite or reset link, without its token (the link is only in the answer that made it). */
export interface Invite {
  id: string; kind: InviteKind; profile: string | null; username: string | null; created_by: string | null;
  created_at: string; expires_at: string; used_at: string | null; used_by: string | null; revoked_at: string | null;
  status: InviteStatus;
}
/** A new link: shown once. `link` starts with "/" when the server has no CMN_PORTAL_URL (fullLink adds the origin). */
export interface MadeInvite { invite: Invite; link: string; emailed: boolean; email_error: string | null }
/** The care plan's "Login" and "Clinicians". `patient`, `parents` and `reset_for` only for assigned clinicians. */
export interface PersonLogins {
  patient_login: boolean;
  clinicians: string[];
  you: { assigned: boolean; invite_kinds: InviteKind[]; can_add_clinician: boolean; can_remove_self: boolean; can_take_on: boolean };
  patient?: string | null; parents?: string[]; reset_for?: string[];
}
/** What the invite page shows (nothing about the person). */
export interface InviteCheck {
  kind: InviteKind; expires_at: string; needs_username: boolean; needs_consent: boolean;
  consent_version: number; min_password: number;
}
export interface AcceptBody { token: string; username?: string; password: string; consent: boolean; consent_version: number | null }

export const api = {
  speechStatus: () => get<SpeechStatus>("/api/transcribe"),
  transcribe,
  assistant: () => get<AssistantStatus>("/api/assistant"),
  saveAssistant: (b: AssistantSettingsBody) => call<AssistantStatus>("PUT", "/api/assistant", b),
  checkAssistant: (b: { base_url: string; model: string }) => call<AssistantCheck>("POST", "/api/assistant/check", b),
  notify: () => get<NotifyStatus>("/api/notify"),
  saveNotify: (b: NotifySettings) => call<NotifyStatus>("PUT", "/api/notify", b),
  testNotify: () => call<{ ok: boolean; message: string }>("POST", "/api/notify/test"),
  /** Local model only: read this page's data in the background, so the first question is fast. */
  warmAssistant: (id: string) => call<{ warm: string }>("POST", `/api/profiles/${enc(id)}/assistant/warm`),
  ask,
  login: (username: string, password: string) => call<Me>("POST", "/api/login", { username, password }),
  logout: () => call<{ ok: boolean }>("POST", "/api/logout"),
  me: () => get<Me>("/api/me"),
  config: () => get<Config>("/api/config"),
  norms: () => get<NormsList>("/api/norms"),
  notRelevantSites: () => get<{ sites: NotRelevantSite[] }>("/api/sites/not-relevant"),
  helpReview: () => get<{ window_days: number; sites: HelpHit[] }>("/api/sites/help-review"),
  markNotRelevant: (host: string) => call<{ sites: NotRelevantSite[] }>("POST", "/api/sites/not-relevant", { host }),
  unmarkNotRelevant: (host: string) => call<{ sites: NotRelevantSite[] }>("DELETE", `/api/sites/not-relevant/${enc(host)}`),
  profiles: () => get<ProfileListItem[]>("/api/profiles"),
  wearables: () => get<{ available: boolean; profiles: Record<string, WearableStatus> }>("/api/wearables"),
  wearable: (id: string) => get<WearableStatus>(`/api/profiles/${enc(id)}/wearables`),
  wearableNights: (id: string, first: string, last: string) =>
    get<{ source: string; device?: string | null; nights: WearableNight[] }>(
      `/api/profiles/${enc(id)}/wearables/nights?first=${enc(first)}&last=${enc(last)}`),
  connectWearable: (id: string, device: string, share: WearableShare) =>
    call<{ url: string }>("POST", `/api/profiles/${enc(id)}/wearables/${enc(device)}/start`, share),
  shareWearable: (id: string, share: WearableShare) => call<WearableStatus>("PUT", `/api/profiles/${enc(id)}/wearables/share`, share),
  disconnectWearable: (id: string) => call<WearableDisconnected>("DELETE", `/api/profiles/${enc(id)}/wearables`),
  timeline: (id: string, ref?: { reference?: ReferenceSource; age_band?: AgeBand }) =>
    get<Timeline>(`/api/profiles/${enc(id)}${ref ? "?" + new URLSearchParams(ref as Record<string, string>).toString() : ""}`),
  day: (id: string, day: string) => get<DayDetail>(`/api/profiles/${enc(id)}/days/${day}`),
  sources: () => get<Source[]>("/api/sources"),
  sourceDevices: (source: string) => get<SourceDevice[]>(`/api/sources/${enc(source)}/devices`),
  putRoutine: (id: string, routine: Routine) => call<Care>("PUT", `/api/profiles/${enc(id)}/care/routine`, { routine }),
  routineSuggestions: (id: string) => get<RoutineSuggestions>(`/api/profiles/${enc(id)}/care/suggestions`),
  putAway: (id: string, away_periods: AwayPeriod[]) => call<Care>("PUT", `/api/profiles/${enc(id)}/care/away`, { away_periods }),
  putClinical: (id: string, clinical: Clinical) => call<Care>("PUT", `/api/profiles/${enc(id)}/care/clinical`, { clinical }),
  suggestRoutine: (id: string, text: string) => call<{ routine: Routine }>("POST", `/api/profiles/${enc(id)}/setup-suggestion`, { kind: "routine", text }),
  suggestFocus: (id: string, text: string) => call<{ focus: FocusSuggestion }>("POST", `/api/profiles/${enc(id)}/setup-suggestion`, { kind: "focus", text }),
  addNote: (id: string, date: string, text: string) => call<{ notes: Note[] }>("POST", `/api/profiles/${enc(id)}/notes`, { date, text }),
  deleteNote: (id: string, noteId: string) => call<{ notes: Note[] }>("DELETE", `/api/profiles/${enc(id)}/notes/${enc(noteId)}`),
  markSeen: (id: string, flag: string, lastDay: string) => call<{ seen: SeenMarks }>("PUT", `/api/profiles/${enc(id)}/flags/${enc(flag)}/seen`, { last_day: lastDay }),
  unmarkSeen: (id: string, flag: string) => call<{ seen: SeenMarks }>("DELETE", `/api/profiles/${enc(id)}/flags/${enc(flag)}/seen`),
  createProfile: (b: ProfileBody) => call<Profile & ProfileSaved>("POST", "/api/profiles", b),
  updateProfile: (id: string, b: ProfileBody) => call<Profile & ProfileSaved>("PUT", `/api/profiles/${enc(id)}`, b),
  deleteProfile: (id: string) => call<{ ok: boolean; wearable_revoked?: boolean | null }>("DELETE", `/api/profiles/${enc(id)}`),
  logins: (id: string) => get<PersonLogins>(`/api/profiles/${enc(id)}/logins`),
  invites: (id: string) => get<{ invites: Invite[] }>(`/api/profiles/${enc(id)}/invites`),
  makeInvite: (id: string, b: { kind: "patient" | "parent" | "reset"; username?: string; email?: string }) =>
    call<MadeInvite>("POST", `/api/profiles/${enc(id)}/invites`, b),
  revokeInvite: (inviteId: string) => call<{ invite: Invite }>("DELETE", `/api/invites/${enc(inviteId)}`),
  clinicians: () => get<{ clinicians: string[] }>("/api/clinicians"),
  addClinician: (id: string, username: string) => call<{ clinicians: string[] }>("POST", `/api/profiles/${enc(id)}/clinicians`, { username }),
  removeClinician: (id: string, username: string) =>
    call<{ clinicians: string[] }>("DELETE", `/api/profiles/${enc(id)}/clinicians/${enc(username)}`),
  checkInvite: (token: string) => call<InviteCheck>("POST", "/api/invite/check", { token }),
  acceptInvite: (b: AcceptBody) => call<Me>("POST", "/api/invite/accept", b),
};
