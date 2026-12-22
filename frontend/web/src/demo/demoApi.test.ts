import crisis from "../../../shared/crisis_patterns.json";
import type { ChatTurn } from "../api";
import { compileCrisis, createDemo, FIXED_REPLY, LEFT_OUT_REPLY, OVERLAY_KEY, withCrisisHelp } from "./demoApi";

/** A tiny snapshot: a clinician who sees Ben, and Ben himself (process/DemoPortal.md, sections 3 to 5). */
const care = (clinical: boolean) => ({
  routine: { week: {}, devices: [{ id: "p1", name: "iPhone", kind: "phone", ip: "10.42.1.21" }] },
  away_periods: [], clinical: clinical ? { purpose: "assessment", criteria: ["C4"] } : null,
  updated: { routine: { by: "seed", at: "t" }, ...(clinical ? { clinical: { by: "seed", at: "t" } } : {}) },
  ...(clinical ? { purpose: "assessment", change_flags: true } : {}),
});
const FILES: Record<string, unknown> = {
  "logins.json": {
    doc: { role: "multi", label: "Clinician", sees: "", profiles: ["ben"] },
    ben: { role: "single", label: "Ben", sees: "", profiles: ["ben"] },
  },
  "doc/manifest.json": {
    "GET /api/me": { file: "me.json", status: 200 },
    "GET /api/profiles/ben": { file: "profiles/ben.json", status: 200 },
    "GET /api/norms": { file: "norms.json", status: 200 },
  },
  "doc/me.json": { username: "doc", role: "multi", profiles: ["ben"] },
  "doc/norms.json": { norms: [] },
  "doc/profiles/ben.json": { status: "ready", care: care(true), notes: [{ id: "n1", date: "2026-11-03", text: "Intake", author: "seed", created: "t" }], seen: {} },
  "doc/assistant.json": { answers: [
    { kind: "starter", profile: "ben", question: "Recent period vs. baseline?", text: "Baseline answer." },
    { kind: "starter", profile: "ben", question: "Why is this criterion present or absent?", text: "No criterion selected." },
    { kind: "criterion", profile: "ben", question: "Why is this criterion present or absent?", criterion: "C4", text: "About C4." },
    { kind: "flag", profile: "ben", question: "Explain the flag", flag: "later_nights", text: "Later nights answer.", sources: { items: [], fallback: false, no_data: false } },
    { kind: "followup", profile: "ben", question: "Shorter", previous: "What drives the recent likelihoods?", text: "Short drivers." },
  ], left_out: [
    { kind: "flag", profile: "ben", question: "Explain the flag", flag: "less_use", why: "wrong days" },
    { kind: "criterion", profile: "ben", question: "Why is this criterion present or absent?", criterion: "C1" },
  ] },
  "ben/manifest.json": {
    "GET /api/me": { file: "me.json", status: 200 },
    "GET /api/profiles/ben": { file: "profiles/ben.json", status: 200 },
    "GET /api/norms": { file: "norms.json", status: 403 },
  },
  "ben/me.json": { username: "ben", role: "single", profiles: ["ben"] },
  "ben/norms.json": { detail: "only for multi-profile users" },
  "ben/profiles/ben.json": { status: "ready", care: care(false) },
};

function setup() {
  const mem = new Map<string, string>();
  const store = { getItem: (k: string) => mem.get(k) ?? null, setItem: (k: string, v: string) => void mem.set(k, v),
    removeItem: (k: string) => void mem.delete(k) };
  const load = async (p: string) => ({ ok: p in FILES, json: async () => structuredClone(FILES[p]) });
  return { d: createDemo(load, store, { chunkDelayMs: 0 }), mem };
}
const user = (content: string) => ({ role: "user" as const, content });
async function answer(d: ReturnType<typeof createDemo>, messages: ChatTurn[], focus: string | null) {
  let text = "";
  await d.ask("ben", messages, focus, (t) => { text += t; });
  return text;
}

describe("demo backend", () => {
  it("needs a demo login, and answers from that login's snapshot", async () => {
    const { d } = setup();
    await expect(d.call("GET", "/api/me")).rejects.toMatchObject({ status: 401 });
    await expect(d.call("POST", "/api/login", { username: "nobody" })).rejects.toMatchObject({ status: 401 });
    expect(await d.call("POST", "/api/login", { username: "doc" })).toMatchObject({ username: "doc" });
    expect(await d.call("GET", "/api/norms")).toEqual({ norms: [] });
    await expect(d.call("GET", "/api/profiles/ben/days/2030-01-01")).rejects.toMatchObject({ status: 404, message: "Not available in the demo" });
    await d.call("POST", "/api/logout");
    await expect(d.call("GET", "/api/me")).rejects.toMatchObject({ status: 401 });
  });

  it("returns the 403 the real API gave for a request, with its message", async () => {
    const { d } = setup();
    await d.call("POST", "/api/login", { username: "ben" });
    await expect(d.call("GET", "/api/norms")).rejects.toMatchObject({ status: 403, message: "only for multi-profile users" });
  });

  it("turns the assistant on and dictation off", async () => {
    const { d } = setup();
    await d.call("POST", "/api/login", { username: "ben" });
    expect(await d.call("GET", "/api/assistant")).toMatchObject({ enabled: true });
    expect(await d.call("GET", "/api/assistant")).not.toHaveProperty("has_key");
    expect(await d.call("GET", "/api/transcribe")).toEqual({ available: false });
  });

  it("shares the care plan per profile: Ben's routine shows in the clinician's care plan", async () => {
    const { d } = setup();
    await d.call("POST", "/api/login", { username: "ben" });
    const routine = { week: { mon: "home" }, devices: [{ id: "p1", name: "My phone", kind: "phone", ip: "1.2.3.4" }, { name: "Tablet", kind: "tablet" }] };
    const saved = await d.call("PUT", "/api/profiles/ben/care/routine", { routine }) as { routine: { devices: { id: string; ip: string | null }[] }; clinical: unknown };
    expect(saved.clinical).toBeNull();
    expect(saved.routine.devices[0].ip).toBe("10.42.1.21");          // the person cannot change a clinician's link
    expect(saved.routine.devices[1].id).toMatch(/^[0-9a-f]{8}$/);
    expect(saved.routine.devices[1].ip).toBeNull();
    await expect(d.call("PUT", "/api/profiles/ben/care/clinical", { clinical: {} })).rejects.toMatchObject({ status: 403 });
    await d.call("POST", "/api/login", { username: "doc" });
    const tl = await d.call("GET", "/api/profiles/ben") as { care: { routine: { week: unknown }; clinical: unknown; updated: Record<string, unknown> } };
    expect(tl.care.routine.week).toEqual({ mon: "home" });
    expect(tl.care.clinical).toMatchObject({ criteria: ["C4"] });
    expect(tl.care.updated).toHaveProperty("clinical");
  });

  it("keeps the clinical setup away from the person view", async () => {
    const { d } = setup();
    await d.call("POST", "/api/login", { username: "doc" });
    await d.call("PUT", "/api/profiles/ben/care/clinical", { clinical: { purpose: "treatment", criteria: ["C2"] } });
    await d.call("POST", "/api/login", { username: "ben" });
    const tl = await d.call("GET", "/api/profiles/ben") as { care: { clinical: unknown; updated: Record<string, unknown> } };
    expect(tl.care.clinical).toBeNull();
    expect(tl.care.updated).not.toHaveProperty("clinical");
  });

  it("keeps notes and seen flags per login, merged into the timeline", async () => {
    const { d } = setup();
    await d.call("POST", "/api/login", { username: "doc" });
    const { notes } = await d.call("POST", "/api/profiles/ben/notes", { date: "2026-11-01", text: " Holiday " }) as { notes: { id: string; text: string }[] };
    expect(notes.map((n) => n.text)).toEqual(["Holiday", "Intake"]);
    await d.call("PUT", "/api/profiles/ben/flags/later_nights/seen", { last_day: "2026-11-20" });
    let tl = await d.call("GET", "/api/profiles/ben") as { notes: { id: string }[]; seen: Record<string, unknown> };
    expect(tl.notes).toHaveLength(2);
    expect(tl.seen).toHaveProperty("later_nights");
    await d.call("DELETE", `/api/profiles/ben/notes/${notes[0].id}`);
    await d.call("DELETE", "/api/profiles/ben/flags/later_nights/seen");
    tl = await d.call("GET", "/api/profiles/ben") as { notes: { id: string }[]; seen: Record<string, unknown> };
    expect(tl.notes.map((n) => n.id)).toEqual(["n1"]);
    expect(tl.seen).toEqual({});
  });

  it("refuses writes that need a server, with a message", async () => {
    const { d } = setup();
    await d.call("POST", "/api/login", { username: "doc" });
    await expect(d.call("POST", "/api/profiles", {})).rejects.toMatchObject({ status: 403, message: "Adding or changing people is off in the demo." });
    await expect(d.call("POST", "/api/sites/not-relevant", { host: "x.ch" })).rejects.toMatchObject({ status: 403, message: expect.stringContaining("Marking sites") });
    await expect(d.call("PUT", "/api/notify", {})).rejects.toMatchObject({ status: 403 });
    for (const [method, path] of [["POST", "/api/profiles/ben/clinicians"], ["DELETE", "/api/profiles/ben/clinicians/doc"],
      ["POST", "/api/profiles/ben/invites"], ["DELETE", "/api/invites/inv_1"]]) {
      await expect(d.call(method, path, {})).rejects.toMatchObject({ status: 403, message: "Invite links and assigned clinicians are off in the demo." });
    }
    expect(await d.call("POST", "/api/profiles/ben/assistant/warm")).toEqual({ warm: "demo" });
  });

  it("forgets every change on reset", async () => {
    const { d, mem } = setup();
    await d.call("POST", "/api/login", { username: "doc" });
    await d.call("POST", "/api/profiles/ben/notes", { date: "2026-11-01", text: "x" });
    expect(mem.has(OVERLAY_KEY)).toBe(true);
    d.reset();
    const tl = await d.call("GET", "/api/profiles/ben") as { notes: unknown[] };
    expect(tl.notes).toHaveLength(1);
  });
});

describe("assistant replay", () => {
  it("matches starter questions on any tab and day", async () => {
    const { d } = setup();
    await d.call("POST", "/api/login", { username: "doc" });
    expect(await answer(d, [user("Recent period vs. baseline?")], "timeline, day 2026-11-08")).toBe("Baseline answer.");
    expect(await answer(d, [user("Recent period vs. baseline?")], "care plan")).toBe("Baseline answer.");
  });

  it("matches the criterion question on the criterion in the focus", async () => {
    const { d } = setup();
    await d.call("POST", "/api/login", { username: "doc" });
    expect(await answer(d, [user("Why is this criterion present or absent?")], "day 2026-11-10, C4 Insomnia or hypersomnia")).toBe("About C4.");
    expect(await answer(d, [user("Why is this criterion present or absent?")], "C6 Fatigue")).toBe(FIXED_REPLY);
    expect(await answer(d, [user("Why is this criterion present or absent?")], "overview")).toBe("No criterion selected.");
  });

  it("matches flag questions on the flag id and passes their sources", async () => {
    const { d } = setup();
    await d.call("POST", "/api/login", { username: "doc" });
    let sources: unknown = null;
    let text = "";
    await d.ask("ben", [user("Explain the flag \"Later nights\" (other words)")], "flag later_nights", (t) => { text += t; }, (s) => { sources = s; });
    expect(text).toBe("Later nights answer.");
    expect(sources).toMatchObject({ items: [] });
  });

  it("matches follow-ups on the question before, else gives the fixed reply", async () => {
    const { d } = setup();
    await d.call("POST", "/api/login", { username: "doc" });
    const after = (q: string) => [user(q), { role: "assistant" as const, content: "..." }, user("Shorter")];
    expect(await answer(d, after("What drives the recent likelihoods?"), null)).toBe("Short drivers.");
    expect(await answer(d, after("Recent period vs. baseline?"), null)).toBe(FIXED_REPLY);
    expect(await answer(d, [user("Anything else?")], null)).toBe(FIXED_REPLY);
  });

  it("says when a suggested question's answer was left out after checking", async () => {
    const { d } = setup();
    await d.call("POST", "/api/login", { username: "doc" });
    expect(await answer(d, [user("Explain the flag \"Less time in use\"")], "flag less_use")).toBe(LEFT_OUT_REPLY);
    expect(await answer(d, [user("Why is this criterion present or absent?")], "C1 Depressed mood")).toBe(LEFT_OUT_REPLY);
    expect(await answer(d, [user("Explain the flag \"Other\"")], "flag other")).toBe(FIXED_REPLY);
  });

  it("adds the crisis line in person views only", async () => {
    const { d } = setup();
    await d.call("POST", "/api/login", { username: "ben" });
    const de = await answer(d, [user("Ich will für immer sterben")], null);
    expect(de).toContain(FIXED_REPLY);
    expect(de).toContain(crisis.crisis_help_de);
    expect(await answer(d, [user("I want to hurt myself")], null)).toContain(crisis.crisis_help);
    await d.call("POST", "/api/login", { username: "doc" });
    expect(await answer(d, [user("I want to hurt myself")], null)).toBe(FIXED_REPLY);
  });
});

describe("crisis help, as v3's with_crisis_help", () => {
  it("matches Python's SELF_HARM_RE and German detection on every exported case", () => {
    const selfHarm = new RegExp(crisis.self_harm, crisis.flags);
    const german = new RegExp(crisis.german, "g" + crisis.flags);
    for (const c of crisis.cases) {
      expect([c.q, selfHarm.test(c.q)]).toEqual([c.q, c.self_harm]);
      expect([c.q, (c.q.match(german) ?? []).length >= crisis.german_min]).toEqual([c.q, c.german]);
    }
    expect(crisis.cases.some((c) => c.self_harm && /[äöüÄÖÜ]/.test(c.q) && c.q.includes(" für "))).toBe(true);
  });

  it("leaves the demo working where lookbehind is missing, and then always adds the line", () => {
    const old = (p: string, f: string) => {
      if (p.includes("(?<")) throw new SyntaxError("Invalid regular expression: invalid group specifier name");
      return new RegExp(p, f);
    };
    const none = compileCrisis(old);
    expect(none).toBeNull();
    expect(withCrisisHelp("Which days stood out?", "Tuesday.", none)).toBe("Tuesday.\n\n" + crisis.crisis_help);
    expect(compileCrisis()).not.toBeNull();
  });

  it("adds nothing when the answer already has an emergency number", () => {
    expect(withCrisisHelp("I want to hurt myself", "Please call 144 now.")).toBe("Please call 144 now.");
    expect(withCrisisHelp("Which days stood out?", "Tuesday.")).toBe("Tuesday.");
  });
});
