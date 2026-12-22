/// <reference types="vitest" />
import fs from "node:fs";
import path from "node:path";
import { defineConfig, type Plugin } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

// The API (FastAPI, port 8600) serves /api; in dev Vite proxies to it.
const api = process.env.CMN_API ?? "http://127.0.0.1:8600";

// The privacy policy (docs/privacy.html, also on the project's public homepage) is served by the portal as
// /privacy.html: the invite page links to its portal section, and a phone in the study VPN reaches the portal for
// sure. One file, so the two never differ.
const PRIVACY = path.resolve(__dirname, "../../docs/privacy.html");
function privacyPage(): Plugin {
  return {
    name: "privacy-page",
    configureServer(server) {
      server.middlewares.use("/privacy.html", (_req, res) => {
        res.setHeader("Content-Type", "text/html; charset=utf-8");
        res.end(fs.readFileSync(PRIVACY));
      });
    },
    generateBundle() {
      this.emitFile({ type: "asset", fileName: "privacy.html", source: fs.readFileSync(PRIVACY, "utf-8") });
    },
  };
}

// The demo build (process/DemoPortal.md): `VITE_DEMO=1 vite build` answers every request from a snapshot in the
// browser. A literal false in every other build, so the demo code is left out of it.
const demo = process.env.VITE_DEMO === "1";
// The demo is meant for a link sent to experts, not for search engines.
const noindex: Plugin = {
  name: "demo-noindex",
  transformIndexHtml: (html) => html.replace("<head>", '<head>\n    <meta name="robots" content="noindex, nofollow" />'),
};

export default defineConfig({
  // the demo is a static page without a server, so it has no invite page and no privacy page of its own
  plugins: [react(), tailwindcss(), ...(demo ? [noindex] : [privacyPage()])],
  define: { __DEMO__: JSON.stringify(demo) },
  resolve: { alias: { "@": path.resolve(__dirname, "src") } },
  server: { host: "127.0.0.1", port: 5173, proxy: { "/api": api } },
  build: { chunkSizeWarningLimit: 1500 },   // ECharts is one large chunk; fine for a local tool
  test: { environment: "jsdom", globals: true, setupFiles: ["./src/test-setup.ts"] },
});
