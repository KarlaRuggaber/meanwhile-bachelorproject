import { useEffect, useState } from "react";
import { api, type WearableShare, type WearableStatus } from "../api";
import { fmtDay } from "../lib/format";

const SHARE_TEXT: { key: keyof WearableShare; label: string }[] = [
  { key: "clinicians", label: "My clinicians may see my Fitbit sleep" },
  { key: "parents", label: "My parents may see my Fitbit sleep" },
  { key: "assistant", label: "The assistant may use my Fitbit sleep (its answers may then be written by Anthropic's Claude in the USA)" },
];
const RESEARCH_TEXT = "My Fitbit nights may be compared with the network for the bachelor thesis behind this prototype "
  + "(only totals over all nights appear in it, no single nights)";
const NO_SHARE: WearableShare = { clinicians: true, parents: false, assistant: false, research: false };

/** "connected since 12/12, last night 17/12" for a status, also for clinicians (Settings). */
export function wearableLine(st: WearableStatus | undefined): string {
  if (!st || !st.connected) return "Fitbit: not connected";
  if (st.status === "reconnect") return "Fitbit: needs to be connected again";
  if (!("last_sync" in st)) return "Fitbit: connected";            // the person did not share the details
  const since = st.connected_at ? ` since ${fmtDay(st.connected_at.slice(0, 10))}` : "";
  const last = st.last_night ? `, last night ${fmtDay(st.last_night)}` : st.last_sync ? ", no nights yet" : ", first nights are being fetched";
  return `Fitbit: connected${since}${last}`;
}

/** The message after Google sent the browser back (`?wearables=connected` or `?wearables=error&msg=…`); read once. */
export function returnMessage(search: string): { kind: "ok" | "error"; text: string } | null {
  const q = new URLSearchParams(search);
  const w = q.get("wearables");
  if (w === "connected") return { kind: "ok", text: "Your Fitbit is connected. Your nights appear within the hour." };
  if (w === "error") return { kind: "error", text: q.get("msg") || "The Fitbit could not be connected." };
  return null;
}

/** My week: the person connects their Fitbit (Google Health) and chooses who may see its sleep data. Off by
 *  default; only the person decides (backend wearables.py, process/Wearables.md). */
export function WearableConnect({ profileId, initialMessage }: {
  profileId: string; initialMessage?: { kind: "ok" | "error"; text: string } | null;
}) {
  const [st, setSt] = useState<WearableStatus | null>(null);
  const [share, setShare] = useState<WearableShare>(NO_SHARE);
  const [msg, setMsg] = useState(initialMessage ?? null);
  const [busy, setBusy] = useState(false);

  const apply = (s: WearableStatus) => { setSt(s); setShare(s.share ?? NO_SHARE); };
  useEffect(() => { api.wearable(profileId).then(apply).catch(() => setSt(null)); }, [profileId]);

  if (!st || (!st.available && !st.connected)) return null;
  const saved = st.share ?? NO_SHARE;
  const dirty = st.connected && (Object.keys(share) as (keyof WearableShare)[]).some((k) => share[k] !== saved[k]);

  const run = async (f: () => Promise<void>) => {
    setBusy(true);
    try { await f(); } catch (e) { setMsg({ kind: "error", text: String((e as Error).message) }); } finally { setBusy(false); }
  };
  const connect = () => run(async () => { window.location.assign((await api.connectWearable(profileId, share)).url); });
  const save = () => run(async () => { apply(await api.shareWearable(profileId, share)); setMsg({ kind: "ok", text: "Saved." }); });
  const disconnect = () => run(async () => {
    if (!window.confirm("Disconnect your Fitbit? The access is removed at Google and all Fitbit nights stored here are deleted.")) return;
    const out = await api.disconnectWearable(profileId);
    apply(out);
    setMsg(out.revoked === false
      ? { kind: "error", text: "Your Fitbit nights were deleted here, but Google did not confirm that the access was "
          + `removed. Please remove "Meanwhile research prototype" yourself in your Google account: ${out.google_connections_url}` }
      : { kind: "ok", text: "Disconnected. Your Fitbit nights were deleted here." });
  });

  return (
    <fieldset className="fieldset" aria-labelledby="wearable-title">
      <legend id="wearable-title">Fitbit (optional)</legend>
      <p className="muted small">If you wear a Fitbit, you can connect it. Only your sleep is read (when you fell asleep
        and woke up, and the sleep stages), nothing else. It is used to check how well the time your devices were quiet
        at night matches your real sleep, and, only if you tick it below, for the comparison in the bachelor thesis
        behind this prototype. You can disconnect at any time: everything stored here is then deleted.</p>
      {msg && <p className={msg.kind === "error" ? "error" : "notice"} role="status">{msg.text}</p>}
      {st.connected && <p><b>{wearableLine(st)}</b></p>}
      {st.status === "reconnect" && <p className="error" role="status">{st.error}</p>}
      {st.status === "connected" && st.error && <p className="muted small">Last attempt: {st.error}</p>}
      <p className="muted small">Who may see it besides you:</p>
      {SHARE_TEXT.map(({ key, label }) => (
        <label key={key} className="radio">
          <input type="checkbox" checked={share[key]} disabled={busy} onChange={(e) => setShare({ ...share, [key]: e.target.checked })} />
          {label}</label>
      ))}
      <p className="muted small">Everybody who can see you in the portal sees whether a Fitbit is connected. When it was
        connected, the last night and errors only whom you allow above; your choices here only you.</p>
      <p className="muted small">Research:</p>
      <label className="radio">
        <input type="checkbox" checked={share.research} disabled={busy} onChange={(e) => setShare({ ...share, research: e.target.checked })} />
        {RESEARCH_TEXT}</label>
      <div className="row-actions">
        {(!st.connected || st.status === "reconnect") && (
          <button className="btn btn-primary" onClick={connect} disabled={busy || !st.available}>
            {st.status === "reconnect" ? "Connect again" : "Connect Fitbit"}</button>
        )}
        {st.connected && <button className="btn" onClick={save} disabled={busy || !dirty}>Save choices</button>}
        {st.connected && <button className="btn btn-quiet" onClick={disconnect} disabled={busy}>Disconnect and delete</button>}
      </div>
      {!st.connected && <p className="muted small">You will sign in on Google's page and see a warning that the app is not
        verified by Google: that is expected for this research prototype.</p>}
    </fieldset>
  );
}
