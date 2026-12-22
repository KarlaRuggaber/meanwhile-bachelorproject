// Invite and reset links, and where a person stands in the setup (process/Registration.md 3.3, 4 and 5).
// Pure helpers: the screens are InvitePage.tsx, PersonLogins.tsx and ProfileSettings.tsx.

import type { InviteKind, InviteStatus, PersonLogins, Timeline } from "../api";
import { vpnNames } from "./vpn";

/**
 * The token of an invite link, `<portal>/#invite=<token>`. It sits after the `#`, so it never reaches the server's
 * logs; the page sends it in a POST body and removes it from the address bar. null: no invite link; "": an invite
 * link whose token is missing or cut off.
 */
export function readInviteToken(hash: string): string | null {
  const m = /^#invite=(.*)$/.exec(hash.trim());
  if (!m) return null;
  const t = /^[A-Za-z0-9_-]+/.exec(m[1]);
  return t ? t[0] : "";
}

/**
 * The token of the invite page in this tab, kept in the tab's sessionStorage until the link is used or closed, so a
 * reload finds it (review of PR 97): the address bar no longer has it, and someone who scanned the QR code off the
 * clinician's screen has no link to open again. sessionStorage belongs to this tab and goes when it is closed.
 */
const KEPT = "cmn.invite";
export function keepInvite(token: string | null): void {
  try {
    if (token === null) window.sessionStorage.removeItem(KEPT);
    else window.sessionStorage.setItem(KEPT, token);
  } catch { /* no storage here: a reload then shows the login, and the link has to be opened again */ }
}
export function keptInvite(): string | null {
  try { return window.sessionStorage.getItem(KEPT); } catch { return null; }
}

/** The server answers "/#invite=..." when it has no CMN_PORTAL_URL: then the page puts its own address in front. */
export const fullLink = (link: string, origin: string) => (link.startsWith("/") ? origin.replace(/\/+$/, "") + link : link);

/** New usernames (backend auth.USERNAME_RE). */
export const USERNAME_RE = /^[a-z0-9][a-z0-9._-]{2,39}$/;
/** The username as it is typed: lowercase, without spaces, so nobody has to remember how they wrote it. */
export const typedUsername = (s: string) => s.toLowerCase().replace(/\s+/g, "");
export const USERNAME_RULE = "3 to 40 characters: lowercase letters, digits, . _ or -, starting with a letter or digit.";

/** What is wrong with the new password, or null. The repeat only counts once something is typed in it. */
export function passwordProblem(password: string, repeat: string, min: number): string | null {
  if (password.length < min) return `At least ${min} characters.`;
  if (repeat && repeat !== password) return "The two passwords are not the same.";
  return null;
}

/** The form can be sent: a valid username (when asked for), a long enough password typed twice, consent (when asked). */
export function canAccept(f: { needsUsername: boolean; username: string; password: string; repeat: string; min: number;
  needsConsent: boolean; consent: boolean }): boolean {
  return (!f.needsUsername || USERNAME_RE.test(f.username))
    && f.password.length >= f.min && f.repeat === f.password
    && (!f.needsConsent || f.consent);
}

/** "28.12.2026, 10:00" in the gateway's time (Europe/Zurich), as in the invite email (invites.expiry_text). */
export function fmtWhen(iso: string): string {
  const parts = new Intl.DateTimeFormat("en-GB", {
    timeZone: "Europe/Zurich", day: "2-digit", month: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit",
    hourCycle: "h23",
  }).formatToParts(new Date(iso));
  const v = (t: string) => parts.find((p) => p.type === t)?.value ?? "";
  return `${v("day")}.${v("month")}.${v("year")}, ${v("hour")}:${v("minute")}`;
}

/** A closed link, when the server's answer has no text (invites.closed_message has the same). */
export function closedText(status: string | undefined): string {
  switch (status) {
    case "used": return "This link was used already. Please ask your clinician for a new one.";
    case "expired": return "This link has expired. Please ask your clinician for a new one.";
    default: return "This link is no longer valid. Please ask your clinician for a new one.";
  }
}

export const KIND_LABEL: Record<InviteKind, string> = {
  patient: "Patient's invite", parent: "Parent's invite", clinician: "Clinician's invite", reset: "Reset link",
};
export const STATUS_LABEL: Record<InviteStatus, string> = {
  open: "open", used: "used", revoked: "revoked", expired: "expired",
};

/** The default baseline: the first 14 days with data (backend api.DEFAULT_BASELINE_DAYS). */
export const DEFAULT_BASELINE_DAYS = 14;

export interface SetupStep { key: "vpn" | "login" | "onboarding" | "devices" | "baseline"; done: boolean; text: string }

/**
 * The five steps of the flow for one person, all computed, nobody ticks anything (Registration.md section 5):
 * the phone in the VPN (the source exists), the login (invite used), the onboarding (`care.routine`), the devices in
 * the profile (filled in with the first data) and the baseline (n of 14 days). `logins` null: not known (yet).
 */
export function setupSteps(tl: Timeline, logins: PersonLogins | null): SetupStep[] {
  const p = tl.profile;
  const names = vpnNames(p.id);
  const planned = tl.gate?.phases?.baseline?.planned_days || DEFAULT_BASELINE_DAYS;
  const baselineDays = tl.days.filter((d) => d.phase === "baseline").length;
  const devices = p.all_devices ? "all devices of the source" : p.devices.map((d) => d.label || d.ip).join(", ");
  return [
    p.source
      ? { key: "vpn", done: true, text: `First data arrived (${p.source})` }
      : { key: "vpn", done: false, text: `Phone not in the study VPN yet: the study team adds it with add-phone.sh as `
          + `device ${names.device}, dataset ${names.dataset}` },
    logins === null
      ? { key: "login", done: false, text: "Login: loading…" }
      : logins.patient_login
      ? { key: "login", done: true, text: "Login created" }
      : { key: "login", done: false, text: "No login yet: the patient creates it with the invite link" },
    tl.care?.routine
      ? { key: "onboarding", done: true, text: `Onboarding done (last changed by ${tl.care.updated?.routine?.by ?? "unknown"})` }
      : { key: "onboarding", done: false, text: "Onboarding not done yet: the patient does it right after creating the login" },
    p.source && (p.all_devices || p.devices.length > 0)
      ? { key: "devices", done: true, text: `Devices in the profile: ${devices}` }
      : { key: "devices", done: false, text: "No devices in the profile yet: filled in with the first data" },
    { key: "baseline", done: baselineDays >= planned, text: `Baseline: ${Math.min(baselineDays, planned)} of ${planned} days` },
  ];
}
