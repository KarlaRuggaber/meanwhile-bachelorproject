import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { Me, PersonLogins, Timeline } from "../api";
import { PersonSetup } from "./PersonLogins";

const TL = {
  profile: { id: "p7k3m2", name: "Lea M.", source: "", all_devices: true, devices: [] },
  persona: { name: "Lea M." }, status: "waiting", days: [],
  care: { routine: null, away_periods: [], clinical: null, updated: {} },
  gate: { phases: { baseline: { planned_days: 0 } } },
} as unknown as Timeline;
const DOC: Me = { username: "doc", role: "multi", profiles: ["*"], professional: true };
const OPEN = { id: "inv_open", kind: "patient", profile: "p7k3m2", username: null, created_by: "doc",
  created_at: "2026-12-21T10:00:00Z", expires_at: "2026-12-28T10:00:00Z", used_at: null, used_by: null, revoked_at: null,
  status: "open" };
const assigned = (over: Partial<PersonLogins> = {}): PersonLogins => ({
  patient_login: false, clinicians: ["doc"],
  you: { assigned: true, invite_kinds: ["patient", "parent", "reset"], can_add_clinician: true, can_remove_self: false, can_take_on: false },
  patient: null, parents: [], reset_for: [], ...over,
});

/** fetch for the care plan's login routes; records every call that is not a GET. */
function stub(logins: () => PersonLogins, invites: unknown[] = [], extra: Record<string, unknown> = {}) {
  const calls: { method: string; url: string; body?: unknown }[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    calls.push({ method, url, body: init?.body ? JSON.parse(String(init.body)) : undefined });
    if (url in extra) return new Response(JSON.stringify(extra[url]));
    if (url.endsWith("/logins")) return new Response(JSON.stringify(logins()));
    if (url.endsWith("/invites") && method === "GET") return new Response(JSON.stringify({ invites }));
    if (url === "/api/clinicians") return new Response(JSON.stringify({ clinicians: ["doc", "doc2"] }));
    return new Response(JSON.stringify({ detail: "unexpected" }), { status: 500 });
  }));
  return calls;
}
const card = (name: string) => screen.getByRole("region", { name });

afterEach(() => vi.unstubAllGlobals());

describe("the care plan's Login", () => {
  it("an assigned clinician: the open invite with its expiry, New link, Revoke and Invite a parent", async () => {
    stub(() => assigned(), [OPEN]);
    render(<PersonSetup tl={TL} me={DOC} />);
    const login = await waitFor(() => card("Login"));
    await within(login).findByText(/Invite link open until 28\.12\.2026, 11:00/);
    expect(within(login).getByText("not yet")).toBeTruthy();
    expect(within(login).getByRole("button", { name: "New link" })).toBeTruthy();
    expect(within(login).getByRole("button", { name: "Revoke" })).toBeTruthy();
    expect(within(login).getByRole("button", { name: "Invite a parent" })).toBeTruthy();
    // the setup status sees that there is no login yet
    expect(screen.getByText("No login yet: the patient creates it with the invite link")).toBeTruthy();
  });

  it("a new link replaces the open one, and is shown once with Copy and a QR code", async () => {
    const calls = stub(() => assigned(), [OPEN]);
    // POST answers with the new link
    const fetchMock = globalThis.fetch as unknown as ReturnType<typeof vi.fn>;
    const base = fetchMock.getMockImplementation()!;
    fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
      if (url === "/api/profiles/p7k3m2/invites" && init?.method === "POST") {
        calls.push({ method: "POST", url, body: JSON.parse(String(init.body)) });
        return new Response(JSON.stringify({ invite: { ...OPEN, id: "inv_new" }, link: "https://portal/#invite=NEWTOKEN",
          emailed: false, email_error: "Not sent: sending email is not set up on the server." }));
      }
      return base(url, init);
    });
    render(<PersonSetup tl={TL} me={DOC} />);
    const login = await waitFor(() => card("Login"));
    fireEvent.click(await within(login).findByRole("button", { name: "New link" }));
    expect(within(login).getByText(/The link that is open now stops working/)).toBeTruthy();
    fireEvent.change(within(login).getByRole("textbox", { name: "Email (optional)" }), { target: { value: "lea@example.org" } });
    fireEvent.click(within(login).getByRole("button", { name: "Make the link" }));
    expect(await within(login).findByDisplayValue("https://portal/#invite=NEWTOKEN")).toBeTruthy();
    expect(within(login).getByRole("img", { name: "QR code of the invite link" })).toBeTruthy();
    expect(within(login).getByText("Not sent: sending email is not set up on the server.")).toBeTruthy();
    expect(calls.find((c) => c.method === "POST")?.body).toEqual({ kind: "patient", email: "lea@example.org" });
  });

  it("counts all earlier links, and shows the latest six", async () => {
    const used = Array.from({ length: 15 }, (_, n) => ({ ...OPEN, id: `inv_${n}`, status: "revoked", revoked_at: "2026-12-21T11:00:00Z" }));
    stub(() => assigned(), used);
    render(<PersonSetup tl={TL} me={DOC} />);
    const login = await waitFor(() => card("Login"));
    const summary = await within(login).findByText("Earlier links (15, the latest 6 shown)");
    expect(summary.closest("details")!.querySelectorAll("li").length).toBe(6);
  });

  it("revokes an open link after asking", async () => {
    const calls = stub(() => assigned(), [OPEN], { "/api/invites/inv_open": { invite: { ...OPEN, status: "revoked" } } });
    vi.spyOn(window, "confirm").mockReturnValue(true);
    render(<PersonSetup tl={TL} me={DOC} />);
    const login = await waitFor(() => card("Login"));
    fireEvent.click(await within(login).findByRole("button", { name: "Revoke" }));
    await within(login).findByText("The link was revoked.");
    expect(calls.some((c) => c.method === "DELETE" && c.url === "/api/invites/inv_open")).toBe(true);
  });

  it("Reset link only for the logins in reset_for", async () => {
    stub(() => assigned({ patient_login: true, patient: "leam", parents: ["dad", "mum"], reset_for: ["leam", "dad"] }));
    render(<PersonSetup tl={TL} me={DOC} />);
    const login = await waitFor(() => card("Login"));
    await within(login).findByText("leam");
    expect(within(login).getAllByRole("button", { name: "Reset link" })).toHaveLength(2);     // leam and dad
    const mum = within(login).getByText("mum").closest("li")!;
    expect(within(mum).queryByRole("button")).toBeNull();
    expect(within(mum).getByText(/study team makes its reset link/)).toBeTruthy();
    expect(within(login).queryByRole("button", { name: "New link" })).toBeNull();           // has a login: no second
    expect(screen.getByText("Login created")).toBeTruthy();
  });

  it("another clinician sees the status, no buttons, and does not ask for the links", async () => {
    const calls = stub(() => ({ patient_login: false, clinicians: ["doc2"],
      you: { assigned: false, invite_kinds: [], can_add_clinician: false, can_remove_self: false, can_take_on: false } }));
    render(<PersonSetup tl={TL} me={DOC} />);
    const login = await waitFor(() => card("Login"));
    await within(login).findByText("not yet");
    expect(within(login).queryAllByRole("button")).toHaveLength(0);
    expect(within(login).getByText(/Only the clinicians assigned to this person/)).toBeTruthy();
    expect(within(card("Clinicians")).queryAllByRole("button")).toHaveLength(0);
    expect(within(card("Clinicians")).getByText(/ask one of them to add you/)).toBeTruthy();
    expect(calls.some((c) => c.url.endsWith("/invites"))).toBe(false);
    expect(calls.some((c) => c.url === "/api/clinicians")).toBe(false);
  });

  it("a parent who added the person makes the patient's invite only", async () => {
    stub(() => ({ patient_login: false, clinicians: [],
      you: { assigned: false, invite_kinds: ["patient"], can_add_clinician: false, can_remove_self: false, can_take_on: false } }));
    const dad: Me = { username: "dad", role: "multi", profiles: ["p7k3m2"], professional: false };
    render(<PersonSetup tl={TL} me={dad} />);
    const login = await waitFor(() => card("Login"));
    expect(await within(login).findByRole("button", { name: "New link" })).toBeTruthy();
    expect(within(login).queryByRole("button", { name: "Invite a parent" })).toBeNull();
    expect(within(card("Clinicians")).getByText("No clinician assigned yet.")).toBeTruthy();
    expect(within(card("Clinicians")).queryAllByRole("button")).toHaveLength(0);
  });
});

describe("the care plan's Clinicians", () => {
  it("Take on when the person has nobody, with your own username", async () => {
    let taken = false;
    const calls = stub(() => taken ? assigned()
      : { patient_login: false, clinicians: [],
          you: { assigned: false, invite_kinds: [], can_add_clinician: false, can_remove_self: false, can_take_on: true } },
      [], {});
    const fetchMock = globalThis.fetch as unknown as ReturnType<typeof vi.fn>;
    const base = fetchMock.getMockImplementation()!;
    fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
      if (url === "/api/profiles/p7k3m2/clinicians" && init?.method === "POST") {
        calls.push({ method: "POST", url, body: JSON.parse(String(init.body)) });
        taken = true;
        return new Response(JSON.stringify({ clinicians: ["doc"] }));
      }
      return base(url, init);
    });
    render(<PersonSetup tl={TL} me={DOC} />);
    const box = await waitFor(() => card("Clinicians"));
    fireEvent.click(await within(box).findByRole("button", { name: "Take on" }));
    await within(box).findByText("You are now this person's clinician.");
    expect(calls.find((c) => c.method === "POST")?.body).toEqual({ username: "doc" });
    expect(within(box).getByText("(you)", { exact: false })).toBeTruthy();
    // now assigned: the login buttons appear
    expect(await within(card("Login")).findByRole("button", { name: "Invite a parent" })).toBeTruthy();
  });

  it("Add offers the other clinicians; Remove me only while another one stays", async () => {
    stub(() => assigned({ clinicians: ["doc", "doc2"], you: { ...assigned().you, can_remove_self: true } }));
    render(<PersonSetup tl={TL} me={DOC} />);
    const box = await waitFor(() => card("Clinicians"));
    expect(await within(box).findByRole("button", { name: "Remove me" })).toBeTruthy();
    await within(box).findByText("Nobody else to add");          // doc2 is assigned already
    vi.unstubAllGlobals();

    stub(() => assigned());
    render(<PersonSetup tl={TL} me={DOC} />);
    const boxes = await screen.findAllByRole("region", { name: "Clinicians" });
    const only = boxes[boxes.length - 1];
    expect(await within(only).findByText(/You are this person's only clinician/)).toBeTruthy();
    expect(within(only).queryByRole("button", { name: "Remove me" })).toBeNull();
    expect(await within(only).findByRole("option", { name: "doc2" })).toBeTruthy();
  });
});
