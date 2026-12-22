import { lazy, Suspense, useState } from "react";
import { api, ApiError, type Me } from "../api";
import { PRODUCT_NAME, PRODUCT_SLOGAN } from "../theme";
import { Logo } from "./Logo";

/** The demo build's login is a choice of view (src/demo/, process/DemoPortal.md); null in every other build. */
const DemoLogin = __DEMO__ ? lazy(() => import("../demo/DemoLogin")) : null;

export function Login({ onLogin }: { onLogin: (me: Me) => void }) {
  if (DemoLogin) return <Suspense fallback={null}><DemoLogin onLogin={onLogin} /></Suspense>;
  return <PasswordLogin onLogin={onLogin} />;
}

/** Login card: logo, slogan, username and password, nothing else. */
function PasswordLogin({ onLogin }: { onLogin: (me: Me) => void }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true); setError(null);
    try {
      onLogin(await api.login(username, password));
    } catch (err) {
      setError(err instanceof ApiError && err.status === 401 ? "Invalid login data." : `Could not log in: ${(err as Error).message}`);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="login-page">
      <form className="login-card card" onSubmit={submit}>
        <h1><Logo className="login-logo" title={PRODUCT_NAME} /></h1>
        <p className="tagline">{PRODUCT_SLOGAN}</p>
        <h2 className="login-title">Welcome – please log in</h2>
        <label className="field">Username
          <input autoFocus autoComplete="username" value={username} onChange={(e) => setUsername(e.target.value)} />
        </label>
        <label className="field">Password
          <input type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} />
        </label>
        {error && <p className="error" role="alert">{error}</p>}
        <button className="btn btn-primary" type="submit" disabled={busy || !username || !password}>
          {busy ? "Logging in…" : "Log in"}
        </button>
        <p className="muted small">Research prototype, not a diagnostic tool. If you need access, ask your clinician or the study team.</p>
      </form>
    </div>
  );
}
