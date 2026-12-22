import { useEffect, useState } from "react";
import { api, ApiError, type InviteCheck, type Me } from "../api";
import { PRODUCT_NAME, PRODUCT_SLOGAN } from "../theme";
import { canAccept, closedText, fmtWhen, keepInvite, passwordProblem, typedUsername, USERNAME_RE, USERNAME_RULE } from "../lib/invite";
import { Logo } from "./Logo";
import { agreeText, CONSENT_VERSION, StudyInfo } from "./StudyInfo";

type State =
  | { kind: "checking" }
  | { kind: "open"; check: InviteCheck }
  | { kind: "closed"; text: string }          // used, revoked, expired or not valid: ask the clinician
  | { kind: "error"; text: string };          // the server could not be asked (try again)

/** The answer of check or accept that ends the link for this page: 404 (not valid) or 410 (used, revoked, expired). */
function closedBy(e: unknown): string | null {
  if (!(e instanceof ApiError) || (e.status !== 404 && e.status !== 410)) return null;
  return e.message && !/^\d{3} /.test(e.message) ? e.message : closedText((e.body as { status?: string } | undefined)?.status);
}

/**
 * The invite page (`#invite=<token>`), in the look of the login page (process/Registration.md 4). A patient or parent
 * reads the study information, agrees with the required checkbox and chooses a username and a password; a reset link
 * asks only for the new password. Then the server logs them in and the app opens: the patient's onboarding.
 * The token is already gone from the address bar (App.tsx); it only goes to the server in POST bodies. The tab keeps
 * it for a reload until the link is used (App.tsx) or closed (here).
 */
export function InvitePage({ token, onLogin, onToLogin }: { token: string; onLogin: (me: Me) => void; onToLogin: () => void }) {
  const [state, setState] = useState<State>({ kind: "checking" });
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [repeat, setRepeat] = useState("");
  const [consent, setConsent] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const check = () => {
    if (!token) {
      setState({ kind: "closed", text: "This link is not valid. Please check that it was copied completely, or ask "
        + "your clinician for a new one." });
      return;
    }
    setState({ kind: "checking" });
    api.checkInvite(token).then((c) => setState({ kind: "open", check: c })).catch((e) => {
      const closed = closedBy(e);
      setState(closed ? { kind: "closed", text: closed } : { kind: "error", text: String((e as Error).message) });
    });
  };
  useEffect(check, [token]); // eslint-disable-line react-hooks/exhaustive-deps
  // a used, revoked, expired or invalid link: a reload shows the login, not this page again
  useEffect(() => { if (state.kind === "closed") keepInvite(null); }, [state.kind]);

  const c = state.kind === "open" ? state.check : null;
  const reset = c?.kind === "reset";
  const parent = c?.kind === "parent";
  // the page's own text version: a server that expects another one (the page is older than the server) says so
  const outdated = !!c?.needs_consent && c.consent_version !== CONSENT_VERSION;
  const min = c?.min_password ?? 10;
  const pwProblem = password ? passwordProblem(password, repeat, min) : null;
  const ready = !!c && !outdated && canAccept({
    needsUsername: c.needs_username, username, password, repeat, min, needsConsent: c.needs_consent, consent,
  });

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!c || !ready) return;
    setBusy(true); setError(null);
    try {
      onLogin(await api.acceptInvite({
        token, password, ...(c.needs_username ? { username } : {}),
        consent: c.needs_consent ? consent : false, consent_version: c.needs_consent ? CONSENT_VERSION : null,
      }));
    } catch (err) {
      const closed = closedBy(err);
      if (closed) setState({ kind: "closed", text: closed });
      else setError(String((err as Error).message));
    } finally {
      setBusy(false);
    }
  };

  const title = !c ? "Your invite"
    : reset ? "Choose a new password"
    : c.kind === "clinician" ? "Create your clinician login"
    : parent ? "Create your parent login"
    : `Welcome to ${PRODUCT_NAME}`;

  return (
    <div className="login-page">
      <form className={`login-card card invite-card ${c?.needs_consent ? "invite-wide" : ""}`} onSubmit={submit} noValidate>
        <h1><Logo className="login-logo" title={PRODUCT_NAME} /></h1>
        <p className="tagline">{PRODUCT_SLOGAN}</p>
        <h2 className="login-title">{title}</h2>

        {state.kind === "checking" && <p>Checking the link…</p>}
        {state.kind === "closed" && (
          <>
            <p className="error" role="alert">{state.text}</p>
            <p>If you already set up your login, you can log in.</p>
            <button type="button" className="btn" onClick={onToLogin}>Go to the login</button>
          </>
        )}
        {state.kind === "error" && (
          <>
            <p className="error" role="alert">The link could not be checked: {state.text}</p>
            <button type="button" className="btn" onClick={check}>Try again</button>
          </>
        )}

        {c && (
          <>
            <p>{reset
              ? "Your username stays the same. The link works once, "
              : "Choose your own username and password. Nobody else gets to know them. The link works once, "}
              until {fmtWhen(c.expires_at)}.</p>

            {c.needs_consent && <StudyInfo parent={parent} />}
            {outdated && <p className="error" role="alert">The study information has changed. Please reload the page, or
              open the invite link again, and read the new version.</p>}
            {c.needs_consent && (
              <label className="consent-box">
                <input type="checkbox" checked={consent} onChange={(e) => setConsent(e.target.checked)} required />
                <span>{agreeText(parent)}</span>
              </label>
            )}

            {c.needs_username && (
              <div className="field">
                <label htmlFor="invite-username">Username</label>
                <input id="invite-username" autoComplete="username" autoCapitalize="none" autoCorrect="off" spellCheck={false}
                  value={username} onChange={(e) => setUsername(typedUsername(e.target.value))} aria-describedby="invite-username-rule" />
                <span id="invite-username-rule" className={`field-hint ${username && !USERNAME_RE.test(username) ? "error" : ""}`}>
                  {USERNAME_RULE}</span>
              </div>
            )}
            <div className="field">
              <label htmlFor="invite-password">{reset ? "New password" : "Password"}</label>
              <input id="invite-password" type="password" autoComplete="new-password" value={password}
                onChange={(e) => setPassword(e.target.value)} aria-describedby="invite-password-rule" />
              <span id="invite-password-rule" className="field-hint">At least {min} characters.</span>
            </div>
            <div className="field">
              <label htmlFor="invite-repeat">Repeat the password</label>
              <input id="invite-repeat" type="password" autoComplete="new-password" value={repeat} onChange={(e) => setRepeat(e.target.value)} />
            </div>
            {pwProblem && repeat && <p className="error">{pwProblem}</p>}
            {error && <p className="error" role="alert">{error}</p>}
            <button className="btn btn-primary" type="submit" disabled={busy || !ready}>
              {busy ? "Saving…" : reset ? "Save the new password" : "Create my login"}
            </button>
            {c.kind === "patient" && <p className="field-hint">After this, a few short questions about your usual week
              follow. You can change the answers later.</p>}
            <button type="button" className="btn btn-quiet invite-to-login" onClick={onToLogin}>I have a login already</button>
          </>
        )}
      </form>
    </div>
  );
}
