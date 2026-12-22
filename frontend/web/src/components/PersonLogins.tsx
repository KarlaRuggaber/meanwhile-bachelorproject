import { useCallback, useEffect, useState } from "react";
import { api, type Invite, type MadeInvite, type Me, type PersonLogins, type Timeline } from "../api";
import { fmtWhen, KIND_LABEL, setupSteps, STATUS_LABEL } from "../lib/invite";
import { EmailField, InviteLink } from "./InviteLink";

/**
 * A person's logins in the care plan (process/Registration.md 3.3, 3.9, 4 and 5): the setup status, "Login" (the
 * patient's login, open links, parents, reset links) and "Clinicians" (who is assigned). The server says what this
 * login may do (`you` in GET /logins); the buttons follow it, everybody else sees the status only.
 */
export function usePersonLogins(pid: string) {
  const [logins, setLogins] = useState<PersonLogins | null>(null);
  const [invites, setInvites] = useState<Invite[]>([]);
  const [error, setError] = useState<string | null>(null);
  const reload = useCallback(async () => {
    try {
      const l = await api.logins(pid);
      setLogins(l);
      setError(null);
      // the links themselves only for whom may make them (403 for everybody else)
      setInvites(l.you.invite_kinds.length ? (await api.invites(pid)).invites : []);
    } catch (e) {
      setError(String((e as Error).message));
    }
  }, [pid]);
  useEffect(() => { setLogins(null); setInvites([]); reload(); }, [reload]);
  return { logins, invites, error, reload };
}
export type PersonLoginsState = ReturnType<typeof usePersonLogins>;

/** The five computed steps of the flow (section 5). */
export function SetupStatus({ tl, logins }: { tl: Timeline; logins: PersonLogins | null }) {
  return (
    <ol className="setup-steps" aria-label="Setup">
      {setupSteps(tl, logins).map((s) => (
        <li key={s.key} className={s.done ? "done" : "todo"}>
          <span className="setup-mark" aria-hidden="true">{s.done ? "✓" : "○"}</span>
          <span>{s.text}<span className="sr-only">{s.done ? " (done)" : " (open)"}</span></span>
        </li>
      ))}
    </ol>
  );
}

type Pending = { kind: "patient" | "parent" | "reset"; username?: string };

/** The care plan's "Login": the patient's login, open links, parents and reset links. */
export function LoginCard({ tl, state }: { tl: Timeline; state: PersonLoginsState }) {
  const { logins, invites, error, reload } = state;
  const pid = tl.profile.id;
  const [pending, setPending] = useState<Pending | null>(null);
  const [email, setEmail] = useState("");
  const [made, setMade] = useState<MadeInvite | null>(null);
  const [msg, setMsg] = useState<{ kind: "ok" | "error"; text: string } | null>(null);
  const [busy, setBusy] = useState(false);

  const kinds = logins?.you.invite_kinds ?? [];
  const open = invites.filter((i) => i.status === "open");
  const openPatient = open.find((i) => i.kind === "patient");
  const openFor = (kind: string, username?: string) => open.find((i) => i.kind === kind && (i.username ?? undefined) === username);
  const earlier = invites.filter((i) => i.status !== "open");
  const past = earlier.slice(0, 6);   // the latest six; the count is of all of them (review of PR 97)
  const resetFor = new Set(logins?.reset_for ?? []);

  const start = (p: Pending) => { setPending(p); setEmail(""); setMade(null); setMsg(null); };
  const make = async () => {
    if (!pending) return;
    setBusy(true); setMsg(null);
    try {
      const out = await api.makeInvite(pid, { kind: pending.kind, ...(pending.username ? { username: pending.username } : {}),
        ...(email.trim() ? { email: email.trim() } : {}) });
      setMade(out); setPending(null);
      await reload();
    } catch (e) {
      setMsg({ kind: "error", text: String((e as Error).message) });
    } finally {
      setBusy(false);
    }
  };
  const revoke = async (inv: Invite) => {
    if (!window.confirm(`Revoke this ${KIND_LABEL[inv.kind].toLowerCase()}? It stops working at once.`)) return;
    try {
      await api.revokeInvite(inv.id);
      if (made?.invite.id === inv.id) setMade(null);
      setMsg({ kind: "ok", text: "The link was revoked." });
      await reload();
    } catch (e) {
      setMsg({ kind: "error", text: String((e as Error).message) });
      await reload();
    }
  };

  const openLine = (inv: Invite) => (
    <li key={inv.id} className="invite-row">
      <span>{KIND_LABEL[inv.kind]}{inv.username ? ` for ${inv.username}` : ""}: open until {fmtWhen(inv.expires_at)}
        {inv.created_by ? `, made by ${inv.created_by}` : ""}</span>
      <button type="button" className="btn btn-quiet" onClick={() => revoke(inv)}>Revoke</button>
    </li>
  );

  const what = (p: Pending) => p.kind === "patient" ? "a new invite link for the patient"
    : p.kind === "parent" ? "an invite link for a parent" : `a reset link for ${p.username}`;
  const replaces = pending && (pending.kind === "patient" ? openPatient : pending.kind === "reset" ? openFor("reset", pending.username) : undefined);

  return (
    <section className="card person-logins" aria-labelledby="login-title">
      <div className="card-head">
        <h2 id="login-title">Login</h2>
        <p className="card-lead">The patient sets up their own login with a link that works once, for 7 days. Nobody
          else knows the password; a forgotten one gets a reset link.</p>
      </div>
      {error && <p className="error">{error}</p>}
      {!logins && !error && <p>Loading…</p>}
      {logins && (
        <>
          <p className="login-state">
            <b>Patient login:</b>{" "}
            <span>{logins.patient_login ? <>yes{logins.patient ? <> (<code>{logins.patient}</code>)</> : null}</> : "not yet"}</span>
            {logins.patient_login && logins.patient && resetFor.has(logins.patient) && (
              <> <button type="button" className="btn" onClick={() => start({ kind: "reset", username: logins.patient! })}>Reset link</button></>
            )}
          </p>

          {!logins.patient_login && kinds.includes("patient") && (
            <p className="login-state">
              <span>{openPatient ? <>Invite link open until {fmtWhen(openPatient.expires_at)}.</> : "No open invite link."}</span>{" "}
              <button type="button" className="btn" onClick={() => start({ kind: "patient" })}>New link</button>
              {openPatient && <> <button type="button" className="btn btn-quiet" onClick={() => revoke(openPatient)}>Revoke</button></>}
            </p>
          )}

          {logins.you.assigned && (
            <div className="login-parents">
              <p className="login-state"><b>Parents:</b>{" "}
                {(logins.parents ?? []).length === 0 && "none"}
              </p>
              {(logins.parents ?? []).length > 0 && (
                <ul className="invite-list">
                  {(logins.parents ?? []).map((u) => (
                    <li key={u} className="invite-row">
                      <code>{u}</code>
                      {resetFor.has(u)
                        ? <button type="button" className="btn" onClick={() => start({ kind: "reset", username: u })}>Reset link</button>
                        : <span className="field-hint">This login also covers people you are not assigned to, so the
                          study team makes its reset link.</span>}
                    </li>
                  ))}
                </ul>
              )}
              <button type="button" className="btn" onClick={() => start({ kind: "parent" })}>Invite a parent</button>
            </div>
          )}

          {open.filter((i) => i.kind !== "patient" || logins.patient_login).length > 0 && (
            <>
              <h3 className="login-sub">Open links</h3>
              <ul className="invite-list">{open.filter((i) => i.kind !== "patient" || logins.patient_login).map(openLine)}</ul>
            </>
          )}

          {pending && (
            <div className="invite-make">
              <p><b>Make {what(pending)}.</b>{replaces ? " The link that is open now stops working." : ""}</p>
              <EmailField value={email} onChange={setEmail} />
              <div className="row-actions">
                <button type="button" className="btn btn-primary" onClick={make} disabled={busy}>{busy ? "Making…" : "Make the link"}</button>
                <button type="button" className="btn btn-quiet" onClick={() => setPending(null)}>Cancel</button>
              </div>
            </div>
          )}
          {msg && <p className={msg.kind === "error" ? "error" : "notice"}>{msg.text}</p>}
          {made && <InviteLink made={made} onDone={() => setMade(null)}
            title={made.invite.kind === "reset" ? `Reset link for ${made.invite.username}` : KIND_LABEL[made.invite.kind]} />}

          {kinds.length === 0 && (
            <p className="field-hint">{logins.clinicians.length
              ? "Only the clinicians assigned to this person make their invite and reset links."
              : "Once a clinician takes this person on (below), they make the invite and reset links."}</p>
          )}

          {past.length > 0 && (
            <details className="invite-past">
              <summary>Earlier links ({earlier.length}{earlier.length > past.length ? `, the latest ${past.length} shown` : ""})</summary>
              <ul className="invite-list">
                {past.map((i) => (
                  <li key={i.id}>{KIND_LABEL[i.kind]}{i.username ? ` for ${i.username}` : ""}: {STATUS_LABEL[i.status]}
                    {i.status === "used" && i.used_at ? ` on ${fmtWhen(i.used_at)}${i.used_by ? ` by ${i.used_by}` : ""}` : ""}
                    {i.status === "revoked" && i.revoked_at ? ` on ${fmtWhen(i.revoked_at)}` : ""}
                    {i.status === "expired" ? ` on ${fmtWhen(i.expires_at)}` : ""}</li>
                ))}
              </ul>
            </details>
          )}
        </>
      )}
    </section>
  );
}

/** The care plan's "Clinicians": who is assigned, "Add", "Remove me", and "Take on" when nobody is. */
export function CliniciansCard({ tl, me, state }: { tl: Timeline; me: Me; state: PersonLoginsState }) {
  const { logins, reload } = state;
  const pid = tl.profile.id;
  const [all, setAll] = useState<string[] | null>(null);
  const [pick, setPick] = useState("");
  const [msg, setMsg] = useState<{ kind: "ok" | "error"; text: string } | null>(null);
  const [busy, setBusy] = useState(false);

  const canAdd = !!logins?.you.can_add_clinician;
  useEffect(() => {
    if (!canAdd) return;
    api.clinicians().then((r) => setAll(r.clinicians)).catch(() => setAll([]));
  }, [canAdd]);

  const run = async (f: () => Promise<unknown>, ok: string) => {
    setBusy(true); setMsg(null);
    try { await f(); setMsg({ kind: "ok", text: ok }); setPick(""); }
    catch (e) { setMsg({ kind: "error", text: String((e as Error).message) }); }
    finally { setBusy(false); await reload(); }
  };

  const assigned = logins?.clinicians ?? [];
  const choices = (all ?? []).filter((u) => !assigned.includes(u));
  return (
    <section className="card person-clinicians" aria-labelledby="clinicians-title">
      <div className="card-head">
        <h2 id="clinicians-title">Clinicians</h2>
        <p className="card-lead">The clinicians assigned to this person manage their logins: invite links, reset links
          and revoking. Every clinician still sees the person and the care plan.</p>
      </div>
      {!logins && <p>Loading…</p>}
      {logins && (
        <>
          {assigned.length > 0
            ? <ul className="clinician-list">{assigned.map((u) => <li key={u}><code>{u}</code>{u === me.username ? " (you)" : ""}</li>)}</ul>
            : <p>No clinician assigned yet.</p>}
          {logins.you.can_take_on && (
            <div className="row-actions">
              <button type="button" className="btn btn-primary" disabled={busy}
                onClick={() => run(() => api.addClinician(pid, me.username), "You are now this person's clinician.")}>Take on</button>
              <span className="field-hint">You become this person's clinician and manage their logins.</span>
            </div>
          )}
          {canAdd && (
            <div className="row-actions clinician-add">
              <label className="field">Add a clinician
                <select value={pick} onChange={(e) => setPick(e.target.value)} disabled={!choices.length}>
                  <option value="">{all === null ? "Loading…" : choices.length ? "Choose…" : "Nobody else to add"}</option>
                  {choices.map((u) => <option key={u} value={u}>{u}</option>)}
                </select>
              </label>
              <button type="button" className="btn" disabled={!pick || busy}
                onClick={() => run(() => api.addClinician(pid, pick), `${pick} is now assigned too.`)}>Add</button>
            </div>
          )}
          {logins.you.assigned && (
            logins.you.can_remove_self
              ? <div className="row-actions"><button type="button" className="btn btn-quiet" disabled={busy}
                  onClick={() => window.confirm("Remove yourself from this person's clinicians? You still see them, but no "
                    + "longer manage their logins.") && run(() => api.removeClinician(pid, me.username), "You were removed.")}>Remove me</button></div>
              : <p className="field-hint">You are this person's only clinician. To hand them over, add another clinician
                  first, then remove yourself.</p>
          )}
          {!logins.you.assigned && assigned.length > 0 && me.professional && (
            <p className="field-hint">To manage this person's logins, ask one of them to add you.</p>
          )}
          {msg && <p className={msg.kind === "error" ? "error" : "notice"}>{msg.text}</p>}
        </>
      )}
    </section>
  );
}

/** A person without data yet (no care plan tab): the setup status, "Login" and "Clinicians" on their own. */
export function PersonSetup({ tl, me }: { tl: Timeline; me: Me }) {
  const state = usePersonLogins(tl.profile.id);
  return (
    <>
      <section className="card" aria-labelledby="setup-title">
        <div className="card-head">
          <h2 id="setup-title">Setup of {tl.persona.name}</h2>
          <p className="card-lead">Each step is checked by the portal; nobody ticks anything.</p>
        </div>
        <SetupStatus tl={tl} logins={state.logins} />
      </section>
      <LoginCard tl={tl} state={state} />
      <CliniciansCard tl={tl} me={me} state={state} />
    </>
  );
}
