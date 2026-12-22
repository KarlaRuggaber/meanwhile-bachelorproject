import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import App, { readHash } from "../App";
import { InvitePage } from "./InvitePage";
import { CONSENT_VERSION, PRIVACY_URL } from "./StudyInfo";

const CHECK = { kind: "patient", expires_at: "2026-12-28T10:00:00Z", needs_username: true, needs_consent: true,
  consent_version: CONSENT_VERSION, min_password: 10 };
const ME = { username: "leam", role: "single", profiles: ["p7k3m2"], professional: false };

/** fetch for the invite routes: `check` answers /api/invite/check, `accept` /api/invite/accept. */
function stub(check: { status?: number; body: unknown }, accept?: { status?: number; body: unknown }) {
  const posts: { url: string; body: Record<string, unknown> }[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    posts.push({ url, body: init?.body ? JSON.parse(String(init.body)) : {} });
    const r = url === "/api/invite/check" ? check : url === "/api/invite/accept" && accept ? accept : { status: 404, body: { detail: "?" } };
    return new Response(JSON.stringify(r.body), { status: r.status ?? 200 });
  }));
  return posts;
}
const type = (label: RegExp | string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });

afterEach(() => { vi.unstubAllGlobals(); window.sessionStorage.clear(); });

describe("the invite page", () => {
  it("shows the study information, asks for consent, a lowercase username and the password twice", async () => {
    const posts = stub({ body: CHECK }, { body: ME });
    const onLogin = vi.fn();
    render(<InvitePage token="TOKEN_abc-123" onLogin={onLogin} onToLogin={() => undefined} />);
    await screen.findByText("What Meanwhile is for");
    expect(posts[0]).toEqual({ url: "/api/invite/check", body: { token: "TOKEN_abc-123" } });   // in the body, never the URL
    for (const h of ["Used together with the clinician", "What is measured", "What is not measured", "Who sees what"]) {
      expect(screen.getByText(h)).toBeTruthy();
    }
    expect(screen.getByRole("link", { name: "The privacy policy" }).getAttribute("href")).toBe(PRIVACY_URL);
    expect(screen.getByText(/the data the answer needs\. We replace your name before that, but we can't catch every way/))
      .toBeTruthy();
    expect(screen.getByText(/so please don't write full names in the portal\./)).toBeTruthy();
    expect(screen.getByText(/If a clinician turns names on, these emails contain the name the portal shows for you .* Resend/))
      .toBeTruthy();
    expect(screen.getByText(/a week of your usual days goes into a range that other people in the study are compared with/))
      .toBeTruthy();
    expect(screen.getByText(/until 28\.12\.2026, 11:00/)).toBeTruthy();

    const create = screen.getByRole("button", { name: "Create my login" }) as HTMLButtonElement;
    type("Username", "Lea M");
    expect((screen.getByLabelText("Username") as HTMLInputElement).value).toBe("leam");
    type("Password", "0123456789");
    type("Repeat the password", "012345678");
    expect(screen.getByText("The two passwords are not the same.")).toBeTruthy();
    type("Repeat the password", "0123456789");
    expect(create.disabled).toBe(true);           // no consent yet
    fireEvent.click(screen.getByRole("checkbox", { name: "I have read this and I agree to take part." }));
    expect(create.disabled).toBe(false);
    fireEvent.click(create);
    await waitFor(() => expect(onLogin).toHaveBeenCalledWith(ME));
    expect(posts[1]).toEqual({ url: "/api/invite/accept", body: { token: "TOKEN_abc-123", username: "leam",
      password: "0123456789", consent: true, consent_version: CONSENT_VERSION } });
  });

  it("a parent's invite agrees as a parent", async () => {
    stub({ body: { ...CHECK, kind: "parent" } });
    render(<InvitePage token="TOKEN_abc-123" onLogin={() => undefined} onToLogin={() => undefined} />);
    expect(await screen.findByText("Create your parent login")).toBeTruthy();
    expect(screen.getByRole("checkbox", { name: "I have read this and I agree to take part as a parent." })).toBeTruthy();
    expect(screen.getByText(/Your login sees only this person/)).toBeTruthy();
    expect(screen.getByText(/The person's days can also help to show what is typical/)).toBeTruthy();
    expect(screen.getByText(/We replace the person's name before that, .* so please don't write full names in notes\./)).toBeTruthy();
    expect(screen.getByText(/these emails contain the name the portal shows for the person .* through Resend/)).toBeTruthy();
  });

  it("a reset link asks only for the new password", async () => {
    const posts = stub({ body: { ...CHECK, kind: "reset", needs_username: false, needs_consent: false } }, { body: ME });
    const onLogin = vi.fn();
    render(<InvitePage token="TOKEN_abc-123" onLogin={onLogin} onToLogin={() => undefined} />);
    expect(await screen.findByText("Choose a new password")).toBeTruthy();
    expect(screen.queryByText("What Meanwhile is for")).toBeNull();
    expect(screen.queryByLabelText("Username")).toBeNull();
    expect(screen.queryByRole("checkbox")).toBeNull();
    type("New password", "a new password");
    type("Repeat the password", "a new password");
    fireEvent.click(screen.getByRole("button", { name: "Save the new password" }));
    await waitFor(() => expect(onLogin).toHaveBeenCalled());
    expect(posts[1].body).toEqual({ token: "TOKEN_abc-123", password: "a new password", consent: false, consent_version: null });
  });

  it("a used, revoked or expired link says so and points to the clinician", async () => {
    stub({ status: 410, body: { detail: "This link has expired. Please ask your clinician for a new one.", status: "expired" } });
    const onToLogin = vi.fn();
    render(<InvitePage token="TOKEN_abc-123" onLogin={() => undefined} onToLogin={onToLogin} />);
    expect(await screen.findByText("This link has expired. Please ask your clinician for a new one.")).toBeTruthy();
    expect(screen.queryByLabelText("Password")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Go to the login" }));
    expect(onToLogin).toHaveBeenCalled();
  });

  it("an unknown or cut-off link is not valid", async () => {
    stub({ status: 404, body: { detail: "This link is not valid. Please check that it was copied completely, or ask your clinician for a new one." } });
    render(<InvitePage token="TOKEN_abc-123" onLogin={() => undefined} onToLogin={() => undefined} />);
    expect(await screen.findByText(/This link is not valid/)).toBeTruthy();
    const posts = stub({ body: CHECK });
    render(<InvitePage token="" onLogin={() => undefined} onToLogin={() => undefined} />);
    expect((await screen.findAllByText(/This link is not valid/)).length).toBe(2);
    expect(posts.length).toBe(0);                  // an empty token is not even sent
  });

  it("a link used in the meantime closes the form; a taken username stays on it", async () => {
    stub({ body: CHECK }, { status: 409, body: { detail: "This username is taken. Please choose another one." } });
    render(<InvitePage token="TOKEN_abc-123" onLogin={() => undefined} onToLogin={() => undefined} />);
    await screen.findByText("What Meanwhile is for");
    type("Username", "lea");
    type("Password", "0123456789");
    type("Repeat the password", "0123456789");
    fireEvent.click(screen.getByRole("checkbox", { name: /agree to take part/ }));
    fireEvent.click(screen.getByRole("button", { name: "Create my login" }));
    expect(await screen.findByText("This username is taken. Please choose another one.")).toBeTruthy();
    expect(screen.getByLabelText("Username")).toBeTruthy();

    stub({ body: CHECK }, { status: 410, body: { detail: "This link was used already. Please ask your clinician for a new one.", status: "used" } });
    fireEvent.click(screen.getByRole("button", { name: "Create my login" }));
    expect(await screen.findByText(/This link was used already/)).toBeTruthy();
    expect(screen.queryByLabelText("Username")).toBeNull();
  });

  it("refuses to send consent to a text the server no longer expects", async () => {
    stub({ body: { ...CHECK, consent_version: CONSENT_VERSION + 1 } });
    render(<InvitePage token="TOKEN_abc-123" onLogin={() => undefined} onToLogin={() => undefined} />);
    expect(await screen.findByText(/The study information has changed/)).toBeTruthy();
    type("Username", "lea");
    type("Password", "0123456789");
    type("Repeat the password", "0123456789");
    fireEvent.click(screen.getByRole("checkbox", { name: /agree to take part/ }));
    expect((screen.getByRole("button", { name: "Create my login" }) as HTMLButtonElement).disabled).toBe(true);
  });
});

describe("opening an invite link", () => {
  it("is never read as a person in the portal's address", () => {
    expect(readHash("#invite=TOKEN_abc-123")).toEqual({ settings: false });
    expect(readHash("#/lab/2026-12-01//care")).toMatchObject({ pid: "lab", day: "2026-12-01", tab: "care", settings: false });
  });

  it("in a tab that has the portal open already: the invite page, and the token only in the POST body", async () => {
    window.history.replaceState(null, "", "/");
    const posts = stub({ body: CHECK });           // /api/me answers 404 here: the login page
    render(<App />);
    await screen.findByText(/please log in/);
    window.location.hash = "#invite=TOKEN_def-456";
    await screen.findByText("What Meanwhile is for");
    expect(window.location.hash).toBe("");
    expect(posts.every((p) => !p.url.includes("TOKEN"))).toBe(true);
    expect(posts.find((p) => p.url === "/api/invite/check")?.body).toEqual({ token: "TOKEN_def-456" });

    // the same link opened again (it expired meanwhile) is checked again
    stub({ status: 410, body: { detail: "This link has expired. Please ask your clinician for a new one.", status: "expired" } });
    window.location.hash = "#invite=TOKEN_def-456";
    expect(await screen.findByText(/This link has expired/)).toBeTruthy();
  });

  it("a reload finds the invite page again, until the login is created", async () => {
    window.history.replaceState(null, "", "/#invite=TOKEN_abc-123");
    stub({ body: CHECK });
    const first = render(<App />);
    await screen.findByText("What Meanwhile is for");
    first.unmount();
    // the reload: no token in the address any more, the tab still has it
    expect(window.location.href).not.toContain("TOKEN");
    const posts = stub({ body: CHECK }, { body: ME });
    render(<App />);
    await screen.findByText("What Meanwhile is for");
    expect(posts[0]).toEqual({ url: "/api/invite/check", body: { token: "TOKEN_abc-123" } });
    type("Username", "lea");
    type("Password", "0123456789");
    type("Repeat the password", "0123456789");
    fireEvent.click(screen.getByRole("checkbox", { name: /agree to take part/ }));
    fireEvent.click(screen.getByRole("button", { name: "Create my login" }));
    await waitFor(() => expect(window.sessionStorage.length).toBe(0));
  });

  it("forgets a closed link, and the person can go to the login instead", async () => {
    window.history.replaceState(null, "", "/#invite=TOKEN_abc-123");
    stub({ status: 410, body: { detail: "This link was used already. Please ask your clinician for a new one.", status: "used" } });
    const first = render(<App />);
    await screen.findByText(/This link was used already/);
    expect(window.sessionStorage.length).toBe(0);                 // a reload shows the login
    first.unmount();

    window.history.replaceState(null, "", "/#invite=TOKEN_def-456");
    stub({ body: CHECK });
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "I have a login already" }));
    await screen.findByText(/please log in/);
    expect(window.sessionStorage.length).toBe(0);
  });

  it("removes the token from the address bar and shows the invite page, without asking who is logged in", async () => {
    window.history.replaceState(null, "", "/#invite=TOKEN_abc-123");
    const posts = stub({ body: CHECK });
    render(<App />);
    await screen.findByText("What Meanwhile is for");
    expect(window.location.hash).toBe("");
    expect(window.location.href).not.toContain("TOKEN");
    expect(posts.map((p) => p.url)).toEqual(["/api/invite/check"]);
    expect(posts[0].body).toEqual({ token: "TOKEN_abc-123" });
  });
});
