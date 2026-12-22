import { useEffect, useState } from "react";
import { api, type WearableDevice, type WearableShare, type WearableStatus } from "../api";
import { fmtDay } from "../lib/format";

// The choices count for whichever wearable is connected (one at a time), so they don't name a brand.
const SHARE_TEXT: { key: keyof WearableShare; label: string }[] = [
  { key: "clinicians", label: "My clinicians may see my wearable's sleep" },
  { key: "parents", label: "My parents may see my wearable's sleep" },
  { key: "assistant", label: "The assistant may use my wearable's sleep (its answers may then be written by Anthropic's Claude in the USA)" },
];
const RESEARCH_TEXT = "My wearable's nights may be compared with the network for the bachelor thesis behind this "
  + "prototype (only totals over all nights appear in it, no single nights)";
const NO_SHARE: WearableShare = { clinicians: false, parents: false, assistant: false, research: false };
/** An older server sends no list: then the one device it had. */
const FITBIT: WearableDevice = { id: "google", name: "Fitbit", via: "Google Health", available: true, reason: "" };

/** "Wearable: Fitbit, connected since 12/12, last night 17/12" for a status, also for clinicians (Settings). */
export function wearableLine(st: WearableStatus | undefined): string {
  if (!st || !st.connected) return "Wearable: none";
  const name = st.device || "Fitbit";
  if (st.status === "reconnect") return `Wearable: ${name}, needs to be connected again`;
  if (!("last_sync" in st)) return `Wearable: ${name}, connected`;            // the person did not share the details
  const since = st.connected_at ? ` since ${fmtDay(st.connected_at.slice(0, 10))}` : "";
  const last = st.last_night ? `, last night ${fmtDay(st.last_night)}` : st.last_sync ? ", no nights yet" : ", first nights are being fetched";
  return `Wearable: ${name}, connected${since}${last}`;
}

/** The message after Google sent the browser back (`?wearables=connected` or `?wearables=error&msg=…`); read once. */
export function returnMessage(search: string): { kind: "ok" | "error"; text: string } | null {
  const q = new URLSearchParams(search);
  const w = q.get("wearables");
  if (w === "connected") return { kind: "ok", text: "Your wearable is connected. Your nights appear within the hour." };
  if (w === "error") return { kind: "error", text: q.get("msg") || "The wearable could not be connected." };
  return null;
}

/** My week, "Wearables": the person picks a wearable (for now only Fitbit, through Google Health), connects it and
 *  chooses who may see its sleep data. One at a time; off by default; only the person decides (backend
 *  wearables.py, process/Wearables.md). */
export function WearableConnect({ profileId, initialMessage }: {
  profileId: string; initialMessage?: { kind: "ok" | "error"; text: string } | null;
}) {
  const [st, setSt] = useState<WearableStatus | null>(null);
  const [share, setShare] = useState<WearableShare>(NO_SHARE);
  const [msg, setMsg] = useState(initialMessage ?? null);
  const [busy, setBusy] = useState(false);
  const [picked, setPicked] = useState<string | null>(null);

  const apply = (s: WearableStatus) => { setSt(s); setShare(s.share ?? NO_SHARE); };
  useEffect(() => { api.wearable(profileId).then(apply).catch(() => setSt(null)); }, [profileId]);

  if (!st || (!st.available && !st.connected)) return null;
  const saved = st.share ?? NO_SHARE;
  const devices = st.devices?.length ? st.devices : [{ ...FITBIT, available: st.available, reason: st.reason }];
  // connected (or to connect again): the device stored for the person; otherwise the one picked here
  const device = (st.connected && devices.find((d) => d.id === st.source))
    || devices.find((d) => d.id === picked) || devices.find((d) => d.available) || devices[0];
  const name = st.connected ? (st.device || device.name) : device.name;
  const dirty = st.connected && (Object.keys(share) as (keyof WearableShare)[]).some((k) => share[k] !== saved[k]);

  const run = async (f: () => Promise<void>) => {
    setBusy(true);
    try { await f(); } catch (e) { setMsg({ kind: "error", text: String((e as Error).message) }); } finally { setBusy(false); }
  };
  const connect = () => run(async () => {
    window.location.assign((await api.connectWearable(profileId, device.id, share)).url);
  });
  const save = () => run(async () => { apply(await api.shareWearable(profileId, share)); setMsg({ kind: "ok", text: "Saved." }); });
  const disconnect = () => run(async () => {
    if (!window.confirm(`Disconnect your ${name}? The access is removed at Google and all its nights stored here are deleted.`)) return;
    const out = await api.disconnectWearable(profileId);
    apply(out);
    setMsg(out.revoked === false
      ? { kind: "error", text: `Your ${name} nights were deleted here, but Google did not confirm that the access was `
          + `removed. Please remove "Meanwhile research prototype" yourself in your Google account: ${out.google_connections_url}` }
      : { kind: "ok", text: `Disconnected. Your ${name} nights were deleted here.` });
  });

  return (
    <fieldset className="fieldset" aria-labelledby="wearable-title">
      <legend id="wearable-title">Wearables (optional)</legend>
      <p className="muted small">If you wear a sleep tracker, you can connect it. Only your sleep is read (when you fell
        asleep and woke up, and the sleep stages), nothing else. It is used to check how well the time your devices were quiet
        at night matches your real sleep, and, only if you tick it below, for the comparison in the bachelor thesis
        behind this prototype. You can disconnect at any time: everything stored here is then deleted.</p>
      {msg && <p className={msg.kind === "error" ? "error" : "notice"} role="status">{msg.text}</p>}
      {!st.connected && (
        <div role="radiogroup" aria-label="Your wearable">
          <p className="muted small">Your wearable:</p>
          {devices.map((d) => (
            <label key={d.id} className="radio">
              <input type="radio" name="wearable-device" value={d.id} checked={d.id === device.id}
                disabled={busy || !d.available} onChange={() => setPicked(d.id)} />
              {d.name} <span className="muted small">(through {d.via})</span></label>
          ))}
          {st.other_wearables && <p className="muted small">Other wearables ({st.other_wearables}) can't be connected
            yet. Tell the study team which one you wear.</p>}
        </div>
      )}
      {st.connected && <p><b>{wearableLine(st)}</b></p>}
      {st.status === "reconnect" && <p className="error" role="status">{st.error}</p>}
      {st.status === "connected" && st.error && <p className="muted small">Last attempt: {st.error}</p>}
      <p className="muted small">Who may see it besides you:</p>
      {SHARE_TEXT.map(({ key, label }) => (
        <label key={key} className="radio">
          <input type="checkbox" checked={share[key]} disabled={busy} onChange={(e) => setShare({ ...share, [key]: e.target.checked })} />
          {label}</label>
      ))}
      <p className="muted small">Everybody who can see you in the portal sees whether a wearable is connected, and which.
        When it was
        connected, the last night and errors only whom you allow above; your choices here only you.</p>
      <p className="muted small">Research:</p>
      <label className="radio">
        <input type="checkbox" checked={share.research} disabled={busy} onChange={(e) => setShare({ ...share, research: e.target.checked })} />
        {RESEARCH_TEXT}</label>
      <div className="row-actions">
        {(!st.connected || st.status === "reconnect") && (
          <button className="btn btn-primary" onClick={connect} disabled={busy || !st.available || !device.available}>
            {st.status === "reconnect" ? "Connect again" : `Connect ${device.name}`}</button>
        )}
        {st.connected && <button className="btn" onClick={save} disabled={busy || !dirty}>Save choices</button>}
        {st.connected && <button className="btn btn-quiet" onClick={disconnect} disabled={busy}>Disconnect and delete</button>}
      </div>
      {!st.connected && <p className="muted small">You will sign in on Google's page and see a warning that the app is not
        verified by Google: that is expected for this research prototype.</p>}
    </fieldset>
  );
}
