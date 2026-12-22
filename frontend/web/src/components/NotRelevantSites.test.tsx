import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { NotRelevantSites } from "./NotRelevantSites";

describe("NotRelevantSites", () => {
  afterEach(() => { vi.unstubAllGlobals(); });

  it("lists the marked sites and undoes one", async () => {
    let sites = [{ host: "sleep.example.org", by: "doc", at: "2026-12-04T10:00:00+00:00" }];
    const calls: { url: string; init?: RequestInit }[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url, init });
      if (init?.method === "DELETE") sites = [];
      return new Response(JSON.stringify({ sites }));
    }));
    render(<NotRelevantSites />);
    expect(await screen.findByText("sleep.example.org")).toBeTruthy();
    expect(screen.getByText(/marked by doc on 04\/12\/2026/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Undo" }));
    await screen.findByText("None so far.");
    expect(calls[1]).toMatchObject({ url: "/api/sites/not-relevant/sleep.example.org", init: { method: "DELETE" } });
  });

  it("is not shown to logins that are not clinicians or researchers", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({ detail: "no" }), { status: 403 }));
    vi.stubGlobal("fetch", fetchMock);
    const { container } = render(<NotRelevantSites />);
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    expect(container.innerHTML).toBe("");
  });
});
