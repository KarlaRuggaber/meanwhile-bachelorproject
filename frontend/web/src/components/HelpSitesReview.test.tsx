import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { HelpSitesReview } from "./HelpSitesReview";

describe("HelpSitesReview", () => {
  afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); });

  it("lists the model's help hits without a person and marks one as not relevant after a confirmation", async () => {
    const calls: { url: string; init?: RequestInit }[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url, init });
      if (url === "/api/sites/help-review")
        return new Response(JSON.stringify({ window_days: 30, sites: [
          { host: "www.sleep.example.org", mark: "sleep.example.org", source: "model", visits: 4, dates: 2, last_day: "2026-12-03" }] }));
      return new Response(JSON.stringify({ sites: [] }));
    }));
    vi.spyOn(window, "confirm").mockReturnValue(true);
    const changed = vi.fn();
    render(<HelpSitesReview onChanged={changed} />);
    expect(await screen.findByText("www.sleep.example.org")).toBeTruthy();
    expect(screen.getByText(/4 visits on 2 dates, last 03\/12, by the model/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "not relevant" }));
    await waitFor(() => expect(changed).toHaveBeenCalled());
    const post = calls.find((c) => c.init?.method === "POST")!;
    expect(JSON.parse(String(post.init!.body))).toEqual({ host: "sleep.example.org" });
    expect((window.confirm as unknown as { mock: { calls: string[][] } }).mock.calls[0][0]).toContain("every site under it");
  });

  it("says so when there is nothing to review, and is not shown to other logins", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ window_days: 30, sites: [] }))));
    const { unmount } = render(<HelpSitesReview />);
    expect(await screen.findByText("None in the last 30 days.")).toBeTruthy();
    unmount();
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({ detail: "no" }), { status: 403 }));
    vi.stubGlobal("fetch", fetchMock);
    const { container } = render(<HelpSitesReview />);
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    expect(container.innerHTML).toBe("");
  });
});
