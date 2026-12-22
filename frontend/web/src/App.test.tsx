import { render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "./App";

const CONFIG = { M: 14, N: 6, theta: 0.6, tau: 0.5, core: ["C1", "C2"], criteria: {}, criterion_names: {},
  metric_labels: {}, metric_criterion: {}, fasl_config_path: "" };
const person = (id: string, name: string) => ({ id, name, condition: "", source: "", scripted: false, first_day: null,
  last_day: null, n_days: 0, config: { id, name, source: "", all_devices: true, devices: [] } });

/** The portal's API for one login: `profiles` is the list it sees. A person's timeline never answers, so the page
 *  stays at "Loading" for it; what counts here is which person was asked for. */
function stub(me: unknown, profiles: unknown[]) {
  const urls: string[] = [];
  vi.stubGlobal("fetch", vi.fn((url: string) => {
    urls.push(url);
    const body = url === "/api/me" ? me : url === "/api/config" ? CONFIG : url === "/api/profiles" ? profiles : null;
    if (body !== null) return Promise.resolve(new Response(JSON.stringify(body), { status: 200 }));
    if (url.startsWith("/api/profiles/")) return new Promise(() => undefined);
    return Promise.resolve(new Response(JSON.stringify({ detail: "?" }), { status: 404 }));
  }));
  return urls;
}

afterEach(() => { vi.unstubAllGlobals(); window.history.replaceState(null, "", "/"); });

describe("an address that points to a person this login may not see", () => {
  it("opens the login's own start page instead of an error", async () => {
    window.history.replaceState(null, "", "/#/pother/2026-12-01//care");
    const urls = stub({ username: "dad", role: "multi", profiles: ["p7k3m2"], professional: false },
      [person("p7k3m2", "Lea M.")]);
    render(<App />);
    await waitFor(() => expect(urls).toContain("/api/profiles/p7k3m2"));
    expect(urls.some((u) => u.startsWith("/api/profiles/pother"))).toBe(false);
    expect(window.location.hash).toMatch(/^#\/p7k3m2\//);
    expect(screen.queryByText(/Could not load data/)).toBeNull();
  });

  it("the person's own login opens their own page", async () => {
    window.history.replaceState(null, "", "/#/pother");
    const urls = stub({ username: "lea", role: "single", profiles: ["p7k3m2"] }, [person("p7k3m2", "Lea M.")]);
    render(<App />);
    await waitFor(() => expect(urls).toContain("/api/profiles/p7k3m2"));
    expect(urls.some((u) => u.startsWith("/api/profiles/pother"))).toBe(false);
  });

  it("a login without people sees that it has none yet", async () => {
    window.history.replaceState(null, "", "/#/pother");
    const urls = stub({ username: "dad", role: "multi", profiles: [], professional: false }, []);
    render(<App />);
    expect(await screen.findByText("No profile yet")).toBeTruthy();
    expect(urls.some((u) => u.startsWith("/api/profiles/"))).toBe(false);
    expect(screen.queryByText(/Could not load data/)).toBeNull();
  });
});
