import { lazy, StrictMode, Suspense } from "react";
import { createRoot } from "react-dom/client";
import App from "./App";
import "./tailwind.css";
import "./styles.css";

/** The demo build's banner (src/demo/, process/DemoPortal.md); null in every other build. Beside the app, not in a
 *  page: it starts at the very top of the window and is there on every page, the role picker included. */
const DemoBanner = __DEMO__ ? lazy(() => import("./demo/DemoBanner")) : null;

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    {DemoBanner && <Suspense fallback={null}><DemoBanner /></Suspense>}
    <App />
  </StrictMode>,
);
