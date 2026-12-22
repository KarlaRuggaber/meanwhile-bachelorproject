/**
 * The demo portal's backend, in the browser (process/DemoPortal.md, section 4).
 *
 * Every request the app makes is answered from the snapshot of the real v3 API (frontend/demo/snapshot.py) for
 * the current demo login, plus an overlay in localStorage for what experts change: the care plan and onboarding
 * per profile (shared by all demo logins, as v3 stores them per person), notes and seen flags per login. Nothing is
 * recomputed: flags and usual ranges stay as computed for the seeded care plan. Writes that need a server are
 * refused with a message. The assistant replays recorded answers (section 5).
 *
 * Only the demo build loads this module (api.ts, `__DEMO__`).
 */
import crisis from "../../../shared/crisis_patterns.json";
import type { AnswerSources, Care, ChatTurn, Clinical, Note, SeenMarks } from "../api";

/** Same shape as api.ts's ApiError, so the components handle it the same way. */
export class DemoError extends Error {
  constructor(public status: number, message: string) { super(message); }
}

export interface DemoLogin { role: "multi" | "single"; label: string; sees: string; profiles: string[] }
type Manifest = Record<string, { file: string; status: number }>;
interface Recording {
  kind: "starter" | "criterion" | "flag" | "followup";
  profile: string; question: string; text: string; sources?: AnswerSources | null;
  criterion?: string; flag?: string; previous?: string;
}
/** A suggested question whose recorded answer had a mistake after checking, kept out of the demo on purpose. */
type LeftOut = Omit<Recording, "text" | "sources"> & { why?: string };
interface Overlay {
  care: Record<string, { routine?: unknown; away_periods?: unknown[]; clinical?: Clinical | null;
    updated?: Record<string, { by: string; at: string }> }>;
  logins: Record<string, { notes?: Record<string, Note[]>; seen?: Record<string, SeenMarks> }>;
}
type Load = (path: string) => Promise<{ ok: boolean; json: () => Promise<unknown> }>;
type Store = Pick<Storage, "getItem" | "setItem" | "removeItem">;

export const LOGIN_KEY = "meanwhile-demo:login";
export const OVERLAY_KEY = "meanwhile-demo:overlay:v1";
export const NOTICE_EVENT = "meanwhile-demo-notice";
export const RECOMPUTE_NOTICE =
  "Saved in this browser. In the demo, flags and usual ranges stay as computed for the original setup.";
export const FIXED_REPLY =
  "The demo has recorded answers only for the questions suggested when a conversation starts, the criterion " +
  "question, a flag's Explain, and Shorter or More detail after the first suggested question. In the real portal " +
  "the assistant answers any question about the data shown.";
export const LEFT_OUT_REPLY =
  "This answer is left out of the demo: the recorded one had a mistake when it was checked against the data. In " +
  "the real portal the assistant answers it from the data.";
export const DEMO_ASSISTANT_NOTICE =
  "Demo: these answers were recorded once with the portal's assistant on the local Qwen model, with its thinking " +
  "on (the portal runs it with thinking off), and checked against the data.";
const CRITERION_QUESTION = "Why is this criterion present or absent?";
const FOLLOW_UPS = ["Shorter", "More detail"];

const OFF: [RegExp, string][] = [
  [/^\/api\/profiles(\/[^/]+)?$/, "Adding or changing people is off in the demo."],
  [/^\/api\/(profiles\/[^/]+\/(invites|clinicians)|invites\/)/, "Invite links and assigned clinicians are off in the demo."],
  [/^\/api\/sites\//, "Marking sites is off in the demo: in the portal it changes the flags, which the demo cannot recompute."],
  [/^\/api\/profiles\/[^/]+\/setup-suggestion$/, "Suggestions from the assistant are off in the demo."],
  [/^\/api\/profiles\/[^/]+\/wearables/, "Wearables are off in the demo."],
  [/^\/api\/(notify|assistant)/, "Settings are off in the demo."],
  [/^\/api\/transcribe$/, "Dictation is off in the demo."],
];

export interface CrisisPatterns { selfHarm: RegExp; emergency: RegExp; german: RegExp }

/** The patterns, or null where the browser cannot compile them: they use lookbehind, which Safari has only from
 *  16.4. Compiled on first use, not when the module loads, so an old browser keeps the rest of the demo. */
export function compileCrisis(make = (p: string, f: string) => new RegExp(p, f)): CrisisPatterns | null {
  try {
    return { selfHarm: make(crisis.self_harm, crisis.flags), emergency: make(crisis.emergency, crisis.flags),
      german: make(crisis.german, "g" + crisis.flags) };
  } catch {
    return null;
  }
}
let compiled: CrisisPatterns | null | undefined;

/** v3's with_crisis_help (assistant.py): the 144/143 line after an answer to a question about hurting oneself,
 *  when the answer has no emergency number; in German when the question is. Person views only. Where the patterns
 *  do not compile, every answer gets the line (in English, the portal's language): it is never left out. */
export function withCrisisHelp(question: string, answer: string, patterns?: CrisisPatterns | null): string {
  const re = patterns !== undefined ? patterns : (compiled === undefined ? (compiled = compileCrisis()) : compiled);
  let german = false;
  if (re) {
    if (!re.selfHarm.test(question) || re.emergency.test(answer)) return answer;
    german = (question.match(re.german) ?? []).length >= crisis.german_min;
  }
  return (answer.trim() ? answer + "\n\n" : "") + (german ? crisis.crisis_help_de : crisis.crisis_help);
}

const now = () => new Date().toISOString().replace(/\.\d{3}Z$/, "+00:00");
const randomId = (n = 6) => Array.from(crypto.getRandomValues(new Uint8Array(n)), (b) => b.toString(16).padStart(2, "0")).join("");
const notify = (text: string) => {
  if (typeof window !== "undefined") window.dispatchEvent(new CustomEvent(NOTICE_EVENT, { detail: text }));
};

export function createDemo(load: Load, store: Store, opts: { chunkDelayMs?: number } = {}) {
  const cache = new Map<string, Promise<unknown>>();
  const delay = opts.chunkDelayMs ?? 70;

  const file = (path: string): Promise<unknown> => {
    if (!cache.has(path)) {
      cache.set(path, load(path).then((r) => {
        if (!r.ok) throw new DemoError(404, "Not available in the demo");
        return r.json();
      }));
    }
    return cache.get(path)!;
  };
  const logins = () => file("logins.json") as Promise<Record<string, DemoLogin>>;
  const current = () => store.getItem(LOGIN_KEY);
  const overlay = (): Overlay => {
    try {
      const o = JSON.parse(store.getItem(OVERLAY_KEY) ?? "null");
      if (o && typeof o === "object") return { care: o.care ?? {}, logins: o.logins ?? {} };
    } catch { /* a broken overlay counts as empty */ }
    return { care: {}, logins: {} };
  };
  const save = (o: Overlay) => store.setItem(OVERLAY_KEY, JSON.stringify(o));
  const mine = (o: Overlay, login: string) => (o.logins[login] ??= {});

  async function role(login: string): Promise<DemoLogin> {
    const l = (await logins())[login];
    if (!l) throw new DemoError(401, "please log in");
    return l;
  }

  async function snapshot(login: string, path: string): Promise<unknown> {
    const manifest = await file(`${login}/manifest.json`) as Manifest;
    const entry = manifest[`GET ${path}`];
    if (!entry) throw new DemoError(404, "Not available in the demo");
    const body = await file(`${login}/${entry.file}`);
    if (entry.status !== 200) {
      const detail = (body as { detail?: unknown })?.detail;
      throw new DemoError(entry.status, typeof detail === "string" ? detail : "Not available in the demo");
    }
    return body;
  }

  /** The care object as v3 returns it to this login (api._care_out), with the overlay applied. */
  function mergeCare(base: Care, pid: string, multi: boolean): Care {
    const c = overlay().care[pid];
    if (!c) return base;
    const out = { ...base } as Care & Record<string, unknown>;
    if (c.routine !== undefined) out.routine = c.routine as Care["routine"];
    if (c.away_periods !== undefined) out.away_periods = c.away_periods as Care["away_periods"];
    const updated = { ...(base.updated ?? {}), ...(c.updated ?? {}) };
    if (multi) {
      if (c.clinical !== undefined) out.clinical = c.clinical;
      out.purpose = out.clinical?.purpose ?? "assessment";
      out.change_flags = typeof out.clinical?.change_flags === "boolean" ? out.clinical.change_flags : true;
    } else {
      delete updated.clinical;
    }
    out.updated = updated;
    return out;
  }

  async function timeline(login: string, pid: string) {
    return await snapshot(login, `/api/profiles/${pid}`) as Record<string, unknown> & { care?: Care; notes?: Note[]; seen?: SeenMarks };
  }

  async function get(login: string, path: string): Promise<unknown> {
    const l = await role(login);
    if (path === "/api/assistant") return { enabled: true, notice: DEMO_ASSISTANT_NOTICE };
    if (path === "/api/transcribe") return { available: false };
    const body = await snapshot(login, path);
    const m = path.match(/^\/api\/profiles\/([^/?]+)$/);
    if (m) {
      const pid = decodeURIComponent(m[1]);
      const tl = { ...(body as Record<string, unknown>) } as Record<string, unknown> & { care?: Care; notes?: Note[]; seen?: SeenMarks };
      if (tl.care) tl.care = mergeCare(tl.care, pid, l.role === "multi");
      const o = mine(overlay(), login);
      if (l.role === "multi") {
        if (o.notes?.[pid]) tl.notes = o.notes[pid];
        if (o.seen?.[pid]) tl.seen = o.seen[pid];
      }
      return tl;
    }
    return body;
  }

  async function putCare(login: string, pid: string, key: "routine" | "away_periods" | "clinical", value: unknown): Promise<Care> {
    const l = await role(login);
    if (!l.profiles.includes(pid)) throw new DemoError(404, `no profile ${pid}`);
    if (key === "clinical" && l.role !== "multi") throw new DemoError(403, "only for multi-profile users");
    const base = (await timeline(login, pid)).care as Care;
    const o = overlay();
    const entry = (o.care[pid] ??= {});
    if (key === "routine") {
      const r = { ...(value as Record<string, unknown>) };
      const before = ((entry.routine ?? base.routine) as { devices?: { id: string; ip?: string | null }[] } | null)?.devices ?? [];
      const ips = new Map(before.map((d) => [d.id, d.ip ?? null]));
      r.devices = ((r.devices as { id?: string; ip?: string | null }[] | undefined) ?? []).map((d) => {
        const id = d.id || randomId(4);
        // as in v3, the person cannot change the links a clinician made (care.set_routine keep_links)
        return { ...d, id, ip: l.role === "multi" ? (d.ip || null) : (ips.get(id) ?? null) };
      });
      entry.routine = r;
    } else if (key === "away_periods") {
      entry.away_periods = ((value as { id?: string; from: string }[]) ?? [])
        .map((p) => ({ ...p, id: p.id || randomId(4) }))
        .sort((a, b) => a.from.localeCompare(b.from));
    } else {
      entry.clinical = value as Clinical;
    }
    entry.updated = { ...(entry.updated ?? {}), [key]: { by: login, at: now() } };
    save(o);
    notify(RECOMPUTE_NOTICE);
    return mergeCare(base, pid, l.role === "multi");
  }

  async function notesOf(login: string, pid: string): Promise<Note[]> {
    return mine(overlay(), login).notes?.[pid] ?? (await timeline(login, pid)).notes ?? [];
  }
  async function seenOf(login: string, pid: string): Promise<SeenMarks> {
    return mine(overlay(), login).seen?.[pid] ?? (await timeline(login, pid)).seen ?? {};
  }

  async function write(login: string, method: string, path: string, body: unknown): Promise<unknown> {
    const l = await role(login);
    let m = path.match(/^\/api\/profiles\/([^/]+)\/care\/(routine|away|clinical)$/);
    if (m && method === "PUT") {
      const b = body as Record<string, unknown>;
      const key = m[2] === "away" ? "away_periods" : m[2] as "routine" | "clinical";
      return putCare(login, decodeURIComponent(m[1]), key, b[key]);
    }
    if (/^\/api\/profiles\/[^/]+\/assistant\/warm$/.test(path)) return { warm: "demo" };
    if (l.role !== "multi") throw new DemoError(403, "only for multi-profile users");
    m = path.match(/^\/api\/profiles\/([^/]+)\/notes(?:\/([^/]+))?$/);
    if (m) {
      const pid = decodeURIComponent(m[1]);
      const notes = [...await notesOf(login, pid)];
      let next: Note[];
      if (method === "POST" && !m[2]) {
        const { date, text } = body as { date: string; text: string };
        if (!text?.trim()) throw new DemoError(422, "the note is empty");
        next = [...notes, { id: randomId(), date, text: text.trim(), author: login, created: now() }]
          .sort((a, b) => (a.date + a.created).localeCompare(b.date + b.created));
      } else if (method === "DELETE" && m[2]) {
        next = notes.filter((n) => n.id !== decodeURIComponent(m![2]));
        if (next.length === notes.length) throw new DemoError(404, "no such note");
      } else {
        throw new DemoError(405, "Not available in the demo");
      }
      const o = overlay();
      (mine(o, login).notes ??= {})[pid] = next;
      save(o);
      return { notes: next };
    }
    m = path.match(/^\/api\/profiles\/([^/]+)\/flags\/([^/]+)\/seen$/);
    if (m) {
      const pid = decodeURIComponent(m[1]), flag = decodeURIComponent(m[2]);
      const seen = { ...await seenOf(login, pid) };
      if (method === "PUT") seen[flag] = { last_day: (body as { last_day: string }).last_day, by: login, at: now() };
      else delete seen[flag];
      const o = overlay();
      (mine(o, login).seen ??= {})[pid] = seen;
      save(o);
      return { seen };
    }
    const off = OFF.find(([re]) => re.test(path));
    throw new DemoError(403, off ? off[1] : "Not available in the demo.");
  }

  async function call(method: string, path: string, body?: unknown): Promise<unknown> {
    if (path === "/api/login" && method === "POST") {
      const name = (body as { username?: string })?.username ?? "";
      if (!(await logins())[name]) throw new DemoError(401, "Invalid login data");
      store.setItem(LOGIN_KEY, name);
      return snapshot(name, "/api/me");
    }
    if (path === "/api/logout" && method === "POST") {
      store.removeItem(LOGIN_KEY);
      return { ok: true };
    }
    const login = current();
    if (!login) throw new DemoError(401, "please log in");
    return method === "GET" ? get(login, path) : write(login, method, path, body);
  }

  async function recordings(login: string): Promise<{ answers: Recording[]; leftOut: LeftOut[] }> {
    try {
      const f = (await file(`${login}/assistant.json`)) as { answers?: Recording[]; left_out?: LeftOut[] };
      return { answers: f.answers ?? [], leftOut: f.left_out ?? [] };
    } catch {
      return { answers: [], leftOut: [] };      // no recording yet: every question gets the fixed reply
    }
  }

  /** The recorded answer for this question (section 5): starters by text, the criterion question by the
   *  criterion in the focus, flag questions by the flag id, follow-ups by the question before. */
  function match<T extends LeftOut>(recs: T[], pid: string, messages: ChatTurn[], focus: string | null): T | undefined {
    const users = messages.filter((t) => t.role === "user").map((t) => t.content);
    const q = users.at(-1) ?? "";
    const mine = recs.filter((r) => r.profile === pid);
    if (FOLLOW_UPS.includes(q)) {
      const previous = users.at(-2);
      return mine.find((r) => r.kind === "followup" && r.question === q && r.previous === previous);
    }
    const flag = focus?.match(/^flag (\S+)/)?.[1];
    if (flag) return mine.find((r) => r.kind === "flag" && r.flag === flag);
    if (q === CRITERION_QUESTION) {
      const crit = focus?.match(/\bC[1-9]\b/)?.[0];
      if (crit) return mine.find((r) => r.kind === "criterion" && r.criterion === crit);
    }
    return mine.find((r) => r.kind === "starter" && r.question === q);
  }

  async function ask(pid: string, messages: ChatTurn[], focus: string | null, onText: (t: string) => void,
    onSources?: (s: AnswerSources) => void): Promise<void> {
    const login = current();
    if (!login) throw new DemoError(401, "please log in");
    const l = await role(login);
    const { answers, leftOut } = await recordings(login);
    const rec = match(answers, pid, messages, focus);
    const q = messages.filter((t) => t.role === "user").at(-1)?.content ?? "";
    let text = rec?.text ?? (match(leftOut, pid, messages, focus) ? LEFT_OUT_REPLY : FIXED_REPLY);
    if (l.role === "single") text = withCrisisHelp(q, text);
    const chunks = text.match(/[\s\S]{1,40}/g) ?? [text];
    for (const c of chunks) {
      if (delay > 0) await new Promise((r) => setTimeout(r, delay));
      onText(c);
    }
    if (rec?.sources && onSources) onSources(rec.sources);
  }

  return { call, ask, logins, current, reset: () => store.removeItem(OVERLAY_KEY) };
}

export type DemoBackend = ReturnType<typeof createDemo>;
let instance: DemoBackend | null = null;

/** The demo backend of the page: the snapshot next to index.html (dist-demo/demo-data/), localStorage. */
export function demo() {
  instance ??= createDemo((path) => fetch(`./demo-data/${path}`), window.localStorage);
  return instance;
}
