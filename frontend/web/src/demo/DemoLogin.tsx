import { useEffect, useState } from "react";
import { api, type Me } from "../api";
import { Logo } from "../components/Logo";
import { PRODUCT_NAME, PRODUCT_SLOGAN } from "../theme";
import { demo, type DemoLogin as Login } from "./demoApi";
import "./demo.css";

/** The demo's login: a choice of view instead of a username and password (process/DemoPortal.md, 4.6). */
export default function DemoLogin({ onLogin }: { onLogin: (me: Me) => void }) {
  const [logins, setLogins] = useState<[string, Login][] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  useEffect(() => {
    demo().logins().then((l) => setLogins(Object.entries(l))).catch((e) => setError(String(e.message ?? e)));
  }, []);

  const choose = async (name: string) => {
    setBusy(name); setError(null);
    try {
      onLogin(await api.login(name, "demo"));
    } catch (e) {
      setError(`Could not open this view: ${(e as Error).message}`);
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="login-page">
      <div className="login-card card demo-login">
        <h1><Logo className="login-logo" title={PRODUCT_NAME} /></h1>
        <p className="tagline">{PRODUCT_SLOGAN}</p>
        <h2 className="login-title">Demo – choose a view</h2>
        <p className="muted small">
          Ben, Maria and Carl are scripted personas: their network traffic was produced by scripts on test devices,
          following written profiles of insomnia, depression and social anxiety. No real person is shown.
        </p>
        {error && <p className="error" role="alert">{error}</p>}
        {!logins && !error && <p className="muted">Loading…</p>}
        <div className="demo-views">
          {logins?.map(([name, l]) => (
            <button key={name} type="button" className={`demo-view ${l.role === "multi" ? "demo-view-main" : ""}`}
              onClick={() => choose(name)} disabled={busy !== null}>
              <strong>{l.role === "multi" ? l.label : `${l.label}, as the person`}</strong>
              <span className="muted small">Sees {l.sees}.</span>
              {busy === name && <span className="muted small">Opening…</span>}
            </button>
          ))}
        </div>
        <p className="muted small">Research prototype, not a diagnostic tool. Changes stay in this browser.</p>
      </div>
    </div>
  );
}
