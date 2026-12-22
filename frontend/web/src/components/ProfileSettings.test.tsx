import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { guardianText, ProfileSettings, savedMessage, vpnNames } from "./ProfileSettings";

describe("saving a profile", () => {
  it("says plainly that it was saved", () => {
    expect(savedMessage({ name: "Alex", pending: false })).toBe("Saved.");
    expect(savedMessage({ name: "Alex", pending: false, night_isolated_dropped: [] })).toBe("Saved.");
    expect(savedMessage({ name: "Alex", pending: true })).toContain("next export run");
  });

  it("names the study VPN's names for a person without a source", () => {
    expect(vpnNames("p7k3m2")).toEqual({ dataset: "gw_p7k3m2_a", device: "p7k3m2_phone_vpn" });
    const text = savedMessage({ id: "p7k3m2", name: "Lea M.", pending: true, waiting: true });
    expect(text).toContain("Lea M. has no recording yet");
    expect(text).toContain("dataset gw_p7k3m2_a, device p7k3m2_phone_vpn");
    expect(text).not.toContain("export");
  });

  it("names a device the night rule no longer applies to (laptop removed from the profile)", () => {
    const text = savedMessage({ name: "Alex", pending: false, night_isolated_dropped: ["alex_laptop"] });
    expect(text).toContain("alex_laptop is no longer in this profile");
    expect(text).toContain("does not switch the rule back on");
    const two = savedMessage({ name: "Alex", pending: false, night_isolated_dropped: ["alex_laptop", "desk"] });
    expect(two).toContain("alex_laptop, desk are no longer in this profile");
  });
});

describe("adding a person", () => {
  const lea = {
    id: "p7k3m2", name: "Lea M.", source: "", all_devices: true, devices: [], baseline_first: null, baseline_last: null,
    persona: null, view_key: "all", reference: null, reference_mode: "none", created_by: "doc", clinicians: ["doc"],
  };

  const invite = (kind = "patient") => ({
    invite: { id: "inv_1", kind, profile: "p7k3m2", username: null, created_by: "doc", created_at: "2026-12-21T10:00:00Z",
      expires_at: "2026-12-28T10:00:00Z", used_at: null, used_by: null, revoked_at: null, status: "open" },
    link: "/#invite=TOKEN123456789012345678901", emailed: false, email_error: null,
  });
  const stub = (opts: { inviteStatus?: number; emailed?: boolean; listFailsAfterAdd?: boolean } = {}) => {
    const posts: { url: string; body: unknown }[] = [];
    let people: unknown[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
      if (init?.method === "POST") posts.push({ url, body: JSON.parse(String(init.body)) });
      if (url === "/api/profiles" && init?.method === "POST") {
        people = [{ id: lea.id, name: lea.name, condition: "", source: "", scripted: false, n_days: 0,
          first_day: null, last_day: null, config: lea }];
        return new Response(JSON.stringify({ ...lea, pending: true, waiting: true, night_isolated_dropped: [] }));
      }
      if (url === "/api/profiles/p7k3m2/invites") {
        if (opts.inviteStatus) return new Response(JSON.stringify({ detail: "Only the clinicians assigned to this person manage their logins." }), { status: opts.inviteStatus });
        return new Response(JSON.stringify({ ...invite(), emailed: !!opts.emailed }));
      }
      if (url === "/api/profiles") {
        if (opts.listFailsAfterAdd && people.length) return new Response(JSON.stringify({ detail: "profiles.json is not readable" }), { status: 500 });
        return new Response(JSON.stringify(people));
      }
      if (url === "/api/sources") return new Response(JSON.stringify([
        { source: "gw_test_a", n_days: 3, first_day: "2026-11-08", last_day: "2026-11-10", has_plan: false }]));
      return new Response(JSON.stringify({ available: false, profiles: {} }));
    }));
    return posts;
  };

  it("asks only for the display name, then shows the VPN names and the patient's invite link", async () => {
    const posts = stub();
    try {
      render(<ProfileSettings professional onChanged={() => undefined} onClose={() => undefined} />);
      fireEvent.click(await screen.findByRole("button", { name: "+ Add a person" }));
      expect(screen.queryByRole("combobox", { name: /Traffic source/ })).toBeNull();   // no source, no devices
      expect(screen.queryByText("Devices")).toBeNull();
      expect(screen.getByText(/First name and initial/)).toBeTruthy();
      const add = screen.getByRole("button", { name: "Add the person" }) as HTMLButtonElement;
      expect(add.disabled).toBe(true);
      fireEvent.change(screen.getByPlaceholderText("e.g. Lea M."), { target: { value: "Lea M." } });
      expect(add.disabled).toBe(false);
      fireEvent.click(add);
      await screen.findByText("Lea M. was added");
      expect(posts).toEqual([
        { url: "/api/profiles", body: { name: "Lea M.", source: "", all_devices: true, devices: [], baseline_first: null,
          baseline_last: null, reference: null, under_18: false, guardian_agreed: false } },
        { url: "/api/profiles/p7k3m2/invites", body: { kind: "patient" } },
      ]);
      expect(screen.getByText("p7k3m2_phone_vpn")).toBeTruthy();
      expect(screen.getByText("gw_p7k3m2_a")).toBeTruthy();
      expect((screen.getByRole("textbox", { name: "Invite link" }) as HTMLInputElement).value)
        .toBe(`${window.location.origin}/#invite=TOKEN123456789012345678901`);
      expect(screen.getByRole("img", { name: "QR code of the invite link" })).toBeTruthy();
      expect(screen.getByText(/until 28\.12\.2026, 11:00/)).toBeTruthy();
      expect(screen.getByText(/with the study VPN switched on/)).toBeTruthy();
      fireEvent.click(screen.getByRole("button", { name: "Done" }));
      await waitFor(() => expect(screen.getByText(/waiting for the first data/)).toBeTruthy());
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("under 18 needs the confirmation, in the clinician's or the parent's words", async () => {
    expect(guardianText(true)).toBe("The parents agreed to taking part");
    expect(guardianText(false)).toBe("I'm a parent or legal guardian and I agree");
    const posts = stub({ emailed: true });
    try {
      render(<ProfileSettings onChanged={() => undefined} onClose={() => undefined} />);    // a parent
      fireEvent.click(await screen.findByRole("button", { name: "+ Add a person" }));
      fireEvent.change(screen.getByPlaceholderText("e.g. Lea M."), { target: { value: "Lea M." } });
      fireEvent.click(screen.getByRole("checkbox", { name: "Under 18?" }));
      const add = screen.getByRole("button", { name: "Add the person" }) as HTMLButtonElement;
      expect(add.disabled).toBe(true);
      fireEvent.click(screen.getByRole("checkbox", { name: "I'm a parent or legal guardian and I agree" }));
      expect(add.disabled).toBe(false);
      fireEvent.change(screen.getByRole("textbox", { name: /Patient's email/ }), { target: { value: "lea@example.org" } });
      fireEvent.click(add);
      await screen.findByText(/Also sent by email/);
      expect(posts[0].body).toMatchObject({ under_18: true, guardian_agreed: true });
      expect(posts[1].body).toEqual({ kind: "patient", email: "lea@example.org" });
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("says where to make the link when it could not be made", async () => {
    stub({ inviteStatus: 403 });
    try {
      render(<ProfileSettings professional onChanged={() => undefined} onClose={() => undefined} />);
      fireEvent.click(await screen.findByRole("button", { name: "+ Add a person" }));
      fireEvent.change(screen.getByPlaceholderText("e.g. Lea M."), { target: { value: "Lea M." } });
      fireEvent.click(screen.getByRole("button", { name: "Add the person" }));
      await screen.findByText(/The invite link could not be made: Only the clinicians assigned/);
      expect(screen.getByText(/in the care plan, under Login/)).toBeTruthy();
      expect(screen.getByText("p7k3m2_phone_vpn")).toBeTruthy();       // the VPN names all the same
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("adds the person once, however often the button is clicked", async () => {
    const posts = stub();
    try {
      render(<ProfileSettings professional onChanged={() => undefined} onClose={() => undefined} />);
      fireEvent.click(await screen.findByRole("button", { name: "+ Add a person" }));
      fireEvent.change(screen.getByPlaceholderText("e.g. Lea M."), { target: { value: "Lea M." } });
      const add = screen.getByRole("button", { name: "Add the person" });
      fireEvent.click(add);
      fireEvent.click(add);
      fireEvent.click(add);
      expect((screen.getByRole("button", { name: "Adding…" }) as HTMLButtonElement).disabled).toBe(true);
      await screen.findByText("Lea M. was added");
      expect(posts.map((p) => p.url)).toEqual(["/api/profiles", "/api/profiles/p7k3m2/invites"]);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("still selects the new person when the list can't be loaded again, and says so", async () => {
    stub({ listFailsAfterAdd: true });
    const onChanged = vi.fn();
    try {
      render(<ProfileSettings professional onChanged={onChanged} onClose={() => undefined} />);
      fireEvent.click(await screen.findByRole("button", { name: "+ Add a person" }));
      fireEvent.change(screen.getByPlaceholderText("e.g. Lea M."), { target: { value: "Lea M." } });
      fireEvent.click(screen.getByRole("button", { name: "Add the person" }));
      await screen.findByText(/Lea M\. was added, but the list could not be loaded again: profiles\.json is not readable/);
      expect(onChanged).toHaveBeenCalledWith("p7k3m2");
      expect(screen.getByText("Lea M. was added")).toBeTruthy();          // the link is shown all the same
      expect(screen.getByRole("textbox", { name: "Invite link" })).toBeTruthy();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("offers \"None yet\" only for a still waiting person, never to empty a source", async () => {
    const tim = { ...lea, id: "tim", name: "Tim K.", source: "gw_test_a" };
    const item = (c: typeof lea) => ({ id: c.id, name: c.name, condition: "", source: c.source, scripted: false,
      n_days: 0, first_day: null, last_day: null, config: c });
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url === "/api/profiles") return new Response(JSON.stringify([item(tim), item(lea)]));
      if (url === "/api/sources") return new Response(JSON.stringify([
        { source: "gw_test_a", n_days: 3, first_day: "2026-11-08", last_day: "2026-11-10", has_plan: false }]));
      if (url.endsWith("/devices")) return new Response(JSON.stringify([]));
      return new Response(JSON.stringify({ available: false, profiles: {} }));
    }));
    const options = () => Array.from((screen.getByRole("combobox", { name: /Traffic source/ }) as HTMLSelectElement)
      .options).map((o) => o.value);
    try {
      render(<ProfileSettings onChanged={() => undefined} onClose={() => undefined} />);
      fireEvent.click((await screen.findAllByRole("button", { name: "Edit" }))[0]);      // Tim: has a source
      expect(options()).toEqual(["gw_test_a"]);
      fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
      fireEvent.click((await screen.findAllByRole("button", { name: "Edit" }))[1]);      // Lea: still waiting
      expect(options()).toEqual(["", "gw_test_a"]);
      fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
      fireEvent.click(screen.getByRole("button", { name: "+ Add a person" }));
      expect(screen.queryByRole("combobox", { name: /Traffic source/ })).toBeNull();   // a new person: the name only
    } finally {
      vi.unstubAllGlobals();
    }
  });
});
