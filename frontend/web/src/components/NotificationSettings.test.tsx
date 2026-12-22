import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { NotificationSettings } from "./NotificationSettings";

const status = {
  enabled: true, email: "", digest_hour: 7, immediate: true, names: false,
  configured: true, digest_hours: [5, 6, 7, 8, 9, 10, 11, 12], day_hours: [7, 21], last_sent: null,
};

describe("NotificationSettings", () => {
  let calls: { url: string; init?: RequestInit }[];
  let current: typeof status;

  const stub = (getStatus = 200) => {
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url, init });
      if (url === "/api/notify/test")
        return new Response(JSON.stringify({ ok: true, message: `Test message sent to ${current.email}.` }));
      if (init?.method === "PUT") {
        current = { ...current, ...JSON.parse(String(init.body)) };
        return new Response(JSON.stringify(current));
      }
      return getStatus === 200 ? new Response(JSON.stringify(current))
        : new Response(JSON.stringify({ detail: "only for clinicians and researchers" }), { status: getStatus });
    }));
  };
  beforeEach(() => { calls = []; current = { ...status }; });
  afterEach(() => { vi.unstubAllGlobals(); });

  it("is not shown to logins that are not clinicians or researchers", async () => {
    stub(403);
    const { container } = render(<NotificationSettings />);
    await waitFor(() => expect(calls.length).toBe(1));
    expect(container.innerHTML).toBe("");
  });

  it("saves the address and settings, warns about names, then sends a test message", async () => {
    stub();
    render(<NotificationSettings />);
    const test = await screen.findByRole("button", { name: "Send test message" });
    expect((test as HTMLButtonElement).disabled).toBe(true);                     // no address saved yet
    expect(screen.getByText(/arrives about 07:25/)).toBeTruthy();

    fireEvent.change(screen.getByLabelText("Email address"), { target: { value: "doc@clinic.ch" } });
    fireEvent.change(screen.getByLabelText("Daily digest"), { target: { value: "8" } });
    fireEvent.click(screen.getByLabelText(/Name the people in the email: this sends their display names .* through Resend/));
    expect(screen.getByText(/not encrypted end to end/)).toBeTruthy();
    expect((test as HTMLButtonElement).disabled).toBe(true);                     // save first

    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await screen.findByText("Saved.");
    const put = calls.find((c) => c.init?.method === "PUT")!;
    expect(JSON.parse(String(put.init!.body))).toEqual({ enabled: true, email: "doc@clinic.ch", digest_hour: 8, immediate: true, names: true });

    fireEvent.click(screen.getByRole("button", { name: "Send test message" }));
    await screen.findByText("Test message sent to doc@clinic.ch.");
  });

  it("says when sending is not set up on the server", async () => {
    current = { ...status, configured: false, email: "doc@clinic.ch" };
    stub();
    render(<NotificationSettings />);
    await screen.findByText(/not set up on the server yet/);
    expect((screen.getByRole("button", { name: "Send test message" }) as HTMLButtonElement).disabled).toBe(true);
  });
});
