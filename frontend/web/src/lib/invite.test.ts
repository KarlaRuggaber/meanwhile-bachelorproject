import { describe, expect, it } from "vitest";
import type { PersonLogins, Timeline } from "../api";
import { canAccept, closedText, fmtWhen, fullLink, passwordProblem, readInviteToken, setupSteps, typedUsername } from "./invite";

describe("the invite link", () => {
  it("reads the token after #invite=, and nothing else", () => {
    expect(readInviteToken("#invite=Ab_c-12345")).toBe("Ab_c-12345");
    expect(readInviteToken("#/p7k3m2/2026-12-01//overview")).toBeNull();
    expect(readInviteToken("")).toBeNull();
    expect(readInviteToken("#invite=")).toBe("");                  // cut off: the page says the link is not valid
    expect(readInviteToken("#invite=Ab_c-12345.")).toBe("Ab_c-12345");   // a full stop after the link in a sentence
  });

  it("puts the page's own address in front of a link without one (no CMN_PORTAL_URL)", () => {
    expect(fullLink("/#invite=tok", "https://cmn-gateway.example.ts.net")).toBe("https://cmn-gateway.example.ts.net/#invite=tok");
    expect(fullLink("https://portal/#invite=tok", "http://localhost:5173")).toBe("https://portal/#invite=tok");
  });

  it("shows the expiry in the gateway's time, as the email does", () => {
    expect(fmtWhen("2026-12-28T10:00:00Z")).toBe("28.12.2026, 11:00");
    expect(fmtWhen("2026-07-01T22:30:00Z")).toBe("02.07.2026, 00:30");
  });

  it("says why a link is closed and points to the clinician", () => {
    for (const s of ["used", "revoked", "expired", undefined]) expect(closedText(s)).toContain("ask your clinician");
    expect(closedText("expired")).toContain("expired");
  });
});

describe("the new login", () => {
  it("lowercases the username as it is typed and drops spaces", () => {
    expect(typedUsername("Lea M")).toBe("leam");
    expect(typedUsername("LEA.m_2")).toBe("lea.m_2");
  });

  it("needs a long enough password, typed twice the same", () => {
    expect(passwordProblem("short", "", 10)).toBe("At least 10 characters.");
    expect(passwordProblem("long enough pw", "", 10)).toBeNull();
    expect(passwordProblem("long enough pw", "long enough", 10)).toBe("The two passwords are not the same.");
  });

  it("is sent only with everything the link asks for", () => {
    const base = { needsUsername: true, username: "lea", password: "0123456789", repeat: "0123456789", min: 10,
      needsConsent: true, consent: true };
    expect(canAccept(base)).toBe(true);
    expect(canAccept({ ...base, consent: false })).toBe(false);
    expect(canAccept({ ...base, username: "le" })).toBe(false);
    expect(canAccept({ ...base, username: "-lea" })).toBe(false);
    expect(canAccept({ ...base, repeat: "012345678" })).toBe(false);
    expect(canAccept({ ...base, password: "012345678", repeat: "012345678" })).toBe(false);
    // a reset link: no username, no consent
    expect(canAccept({ ...base, needsUsername: false, username: "", needsConsent: false, consent: false })).toBe(true);
  });
});

describe("the setup status per person", () => {
  const day = (date: string, phase: string) => ({ date, phase }) as Timeline["days"][number];
  const tl = (over: Partial<Timeline["profile"]>, extra: Partial<Timeline> = {}) => ({
    profile: { id: "p7k3m2", name: "Lea M.", source: "", all_devices: true, devices: [], ...over },
    days: [], care: { routine: null, away_periods: [], clinical: null, updated: {} },
    gate: { phases: { baseline: { planned_days: 0 } } }, ...extra,
  }) as unknown as Timeline;
  const logins = (patient_login: boolean) => ({ patient_login }) as PersonLogins;

  it("a new person: every step open, with the names for add-phone.sh", () => {
    const steps = setupSteps(tl({}), logins(false));
    expect(steps.map((s) => s.key)).toEqual(["vpn", "login", "onboarding", "devices", "baseline"]);
    expect(steps.every((s) => !s.done)).toBe(true);
    expect(steps[0].text).toContain("device p7k3m2_phone_vpn, dataset gw_p7k3m2_a");
    expect(steps[4].text).toBe("Baseline: 0 of 14 days");
  });

  it("follows the data: login, onboarding, the phone filled in, and the baseline days", () => {
    const days = Array.from({ length: 16 }, (_, i) => day(`2026-12-${String(i + 1).padStart(2, "0")}`, i < 5 ? "baseline" : "current"));
    const routine = { week: {}, devices: [] } as unknown as NonNullable<NonNullable<Timeline["care"]>["routine"]>;
    const t = tl({ source: "gw_p7k3m2_a", all_devices: false, devices: [{ ip: "10.42.2.7", label: "Phone" }] },
      { days: days.slice(0, 5), care: { routine, away_periods: [], clinical: null, updated: { routine: { by: "leam", at: "" } } } });
    const steps = setupSteps(t, logins(true));
    expect(steps.slice(0, 4).every((s) => s.done)).toBe(true);
    expect(steps[0].text).toContain("gw_p7k3m2_a");
    expect(steps[2].text).toContain("leam");
    expect(steps[3].text).toBe("Devices in the profile: Phone");
    expect(steps[4]).toMatchObject({ done: false, text: "Baseline: 5 of 14 days" });
    const full = setupSteps({ ...t, days: Array.from({ length: 14 }, (_, i) => day(`2026-12-${i + 1}`, "baseline")) }, logins(true));
    expect(full[4]).toMatchObject({ done: true, text: "Baseline: 14 of 14 days" });
  });

  it("takes a baseline period set by hand", () => {
    const t = tl({ source: "gw_x_a" }, { gate: { phases: { baseline: { planned_days: 7 } } } as unknown as Timeline["gate"] });
    expect(setupSteps(t, null)[4].text).toBe("Baseline: 0 of 7 days");
    expect(setupSteps(t, null)[1].text).toBe("Login: loading…");
  });
});
