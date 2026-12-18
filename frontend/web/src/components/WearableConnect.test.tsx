import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { WearableStatus } from "../api";
import { returnMessage, WearableConnect, wearableLine } from "./WearableConnect";

const off: WearableStatus = {
  available: true, reason: "", connected: false, status: "off", source: null, connected_at: null, last_sync: null,
  last_night: null, nights: 0, error: null, share: { clinicians: true, parents: false, assistant: false, research: false },
};
const on: WearableStatus = {
  ...off, connected: true, status: "connected", source: "google", connected_at: "2026-12-12T09:00:00Z",
  last_sync: "2026-12-18T07:20:00Z", last_night: "2026-12-17", nights: 6,
};

describe("WearableConnect", () => {
  let calls: { url: string; init?: RequestInit }[];
  let current: WearableStatus;
  let revoked: boolean | null = true;
  const assign = vi.fn();

  const stub = () => {
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url, init });
      if (url.endsWith("/google/start")) return new Response(JSON.stringify({ url: "https://accounts.google.com/o/oauth2/v2/auth?x" }));
      if (init?.method === "PUT") {
        current = { ...current, share: JSON.parse(String(init.body)) };
        return new Response(JSON.stringify(current));
      }
      if (init?.method === "DELETE") {
        current = { ...off };
        return new Response(JSON.stringify({ ...current, revoked, google_connections_url: "https://myaccount.google.com/connections" }));
      }
      return new Response(JSON.stringify(current));
    }));
  };
  beforeEach(() => {
    calls = []; assign.mockReset(); revoked = true;
    vi.stubGlobal("location", { ...window.location, assign });
  });
  afterEach(() => { vi.unstubAllGlobals(); });

  it("is hidden when the portal offers no connection", async () => {
    current = { ...off, available: false, reason: "not set up" };
    stub();
    const { container } = render(<WearableConnect profileId="thierry" />);
    await waitFor(() => expect(calls.length).toBe(1));
    expect(container.innerHTML).toBe("");
  });

  it("connects with the chosen sharing and sends the person to Google", async () => {
    current = { ...off };
    stub();
    render(<WearableConnect profileId="thierry" />);
    fireEvent.click(await screen.findByLabelText(/parents may see/));
    expect((screen.getByLabelText(/compared with the network for the bachelor thesis/) as HTMLInputElement).checked).toBe(false);
    fireEvent.click(screen.getByLabelText(/compared with the network for the bachelor thesis/));
    fireEvent.click(screen.getByRole("button", { name: "Connect Fitbit" }));
    await waitFor(() => expect(assign).toHaveBeenCalledWith("https://accounts.google.com/o/oauth2/v2/auth?x"));
    const start = calls.find((c) => c.url.endsWith("/google/start"))!;
    expect(JSON.parse(String(start.init!.body))).toEqual({ clinicians: true, parents: true, assistant: false, research: true });
  });

  it("changes who may see it and disconnects after a confirmation", async () => {
    current = { ...on };
    stub();
    vi.stubGlobal("confirm", () => true);
    render(<WearableConnect profileId="thierry" />);
    expect(await screen.findByText("Fitbit: connected since 12/12, last night 17/12")).toBeTruthy();
    const save = screen.getByRole("button", { name: "Save choices" }) as HTMLButtonElement;
    expect(save.disabled).toBe(true);
    fireEvent.click(screen.getByLabelText(/clinicians may see/));
    fireEvent.click(save);
    await screen.findByText("Saved.");
    expect(current.share?.clinicians).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: "Disconnect and delete" }));
    await screen.findByText(/Disconnected/);
    expect(calls.some((c) => c.init?.method === "DELETE")).toBe(true);
    expect(screen.getByRole("button", { name: "Connect Fitbit" })).toBeTruthy();
  });

  it("asks the person to remove the app at Google when the revoke was not confirmed", async () => {
    current = { ...on };
    revoked = false;
    stub();
    vi.stubGlobal("confirm", () => true);
    render(<WearableConnect profileId="thierry" />);
    fireEvent.click(await screen.findByRole("button", { name: "Disconnect and delete" }));
    expect(await screen.findByText(/did not confirm.*myaccount\.google\.com\/connections/)).toBeTruthy();
  });

  it("asks to connect again when Google no longer accepts the connection", async () => {
    current = { ...on, status: "reconnect", error: "Google no longer accepts the connection. Please connect again." };
    stub();
    render(<WearableConnect profileId="thierry" />);
    expect(await screen.findByRole("button", { name: "Connect again" })).toBeTruthy();
    expect(screen.getByText(/no longer accepts/)).toBeTruthy();
  });
});

describe("wearable texts", () => {
  it("reads the way back from Google once", () => {
    expect(returnMessage("?wearables=connected")?.kind).toBe("ok");
    expect(returnMessage("?wearables=error&msg=Access%20was%20not%20granted")).toEqual({ kind: "error", text: "Access was not granted" });
    expect(returnMessage("")).toBeNull();
  });

  it("says the status in one line for clinicians", () => {
    expect(wearableLine(undefined)).toBe("Fitbit: not connected");
    expect(wearableLine({ ...on, last_night: null, last_sync: null })).toBe("Fitbit: connected since 12/12, first nights are being fetched");
    expect(wearableLine({ ...on, status: "reconnect" })).toBe("Fitbit: needs to be connected again");
    // a parent the person did not share with gets only whether it is connected
    expect(wearableLine({ available: true, reason: "", connected: true, status: "connected" })).toBe("Fitbit: connected");
  });
});
