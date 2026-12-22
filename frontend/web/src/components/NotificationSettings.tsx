import { useEffect, useState } from "react";
import { api, type NotifyStatus } from "../api";
import { PRODUCT_NAME } from "../theme";

const pad = (n: number) => String(n).padStart(2, "0");

function when(iso: string): string {
  const d = new Date(iso);
  return `${pad(d.getDate())}.${pad(d.getMonth() + 1)}. ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

/** Clinicians and researchers: an email when something new comes up (backend notify.py). Shown only when the
 *  backend answers, which it does for professionals only. */
export function NotificationSettings() {
  const [st, setSt] = useState<NotifyStatus | null>(null);
  const [enabled, setEnabled] = useState(true);
  const [email, setEmail] = useState("");
  const [hour, setHour] = useState(7);
  const [immediate, setImmediate] = useState(true);
  const [names, setNames] = useState(false);
  const [msg, setMsg] = useState<{ kind: "ok" | "error"; text: string } | null>(null);
  const [sending, setSending] = useState(false);

  const apply = (s: NotifyStatus) => {
    setSt(s); setEnabled(s.enabled); setEmail(s.email); setHour(s.digest_hour);
    setImmediate(s.immediate); setNames(s.names);
  };
  useEffect(() => { api.notify().then(apply).catch(() => setSt(null)); }, []);

  if (!st) return null;
  const [dayFrom, dayTo] = st.day_hours;
  const hours = st.digest_hours.includes(hour) ? st.digest_hours : [...st.digest_hours, hour].sort((a, b) => a - b);
  const dirty = enabled !== st.enabled || email.trim() !== st.email || hour !== st.digest_hour
    || immediate !== st.immediate || names !== st.names;

  const save = async () => {
    try {
      const s = await api.saveNotify({ enabled, email: email.trim(), digest_hour: hour, immediate, names });
      apply(s);
      setMsg({ kind: "ok", text: !s.enabled ? "Saved. Notifications are off." : s.email ? "Saved." : "Saved, but no email address yet: nothing is sent." });
    } catch (e) {
      setMsg({ kind: "error", text: String((e as Error).message) });
    }
  };

  const test = async () => {
    setSending(true);
    try {
      setMsg({ kind: "ok", text: (await api.testNotify()).message });   // "Last email" counts notifications only
    } catch (e) {
      setMsg({ kind: "error", text: String((e as Error).message) });
    } finally {
      setSending(false);
    }
  };

  return (
    <section className="card" aria-labelledby="notify-title">
      <div className="card-head">
        <h2 id="notify-title">Notifications</h2>
        <p className="sub">An email when something new comes up for the people you can see: once a day as a digest, and
          right away ({pad(dayFrom)}:00–{pad(dayTo)}:00) when someone visits crisis or self-harm sites. The email says only
          how many people have something new, never values, times or sites. {PRODUCT_NAME} is not watched around the clock
          and is not an emergency service.</p>
      </div>
      {!st.configured && (
        <p className="notice" role="status">Sending email is not set up on the server yet. You can save your settings now;
          emails start once it is.</p>
      )}
      {msg && <p className={msg.kind === "error" ? "error" : "notice"} role="status">{msg.text}</p>}
      <div className="editor">
        <label className="radio"><input type="checkbox" checked={enabled} onChange={(e) => setEnabled(e.target.checked)} />
          Email me when something new comes up</label>
        <div className="form-grid">
          <label className="field">Email address
            <input type="email" autoComplete="email" value={email} onChange={(e) => setEmail(e.target.value)}
              placeholder="name@clinic.ch" disabled={!enabled} />
          </label>
          <label className="field">Daily digest
            <select value={hour} onChange={(e) => setHour(Number(e.target.value))} disabled={!enabled}>
              {hours.map((h) => <option key={h} value={h}>{`${pad(h)}:00 (arrives about ${pad(h)}:25)`}</option>)}
            </select>
          </label>
        </div>
        <label className="radio"><input type="checkbox" checked={immediate} disabled={!enabled}
          onChange={(e) => setImmediate(e.target.checked)} />
          Also right away when someone visits crisis or self-harm sites ({pad(dayFrom)}:00–{pad(dayTo)}:00; at night with
          the first email in the morning)</label>
        <label className="radio"><input type="checkbox" checked={names} disabled={!enabled}
          onChange={(e) => setNames(e.target.checked)} />
          Name the people in the email: this sends their display names (e.g. "Lea M.") through Resend, our email
          service</label>
        {names && (
          <p className="error small">Email is not encrypted end to end. A name next to "crisis or self-harm sites" is
            health information about that person, and it stays in your mailbox. Only switch this on if your mailbox is
            suitable for that.</p>
        )}
        <div className="row-actions">
          <button className="btn btn-primary" onClick={save} disabled={!dirty}>Save</button>
          <button className="btn" onClick={test} disabled={sending || dirty || !st.email || !st.configured}
            title={!st.email ? "Save an email address first" : dirty ? "Save first" : undefined}>
            {sending ? "Sending…" : "Send test message"}</button>
          {st.last_sent && <span className="muted small">Last notification: {when(st.last_sent)}</span>}
        </div>
      </div>
    </section>
  );
}
