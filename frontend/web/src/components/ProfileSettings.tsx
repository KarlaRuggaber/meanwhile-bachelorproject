import { useEffect, useMemo, useRef, useState } from "react";
import { api, type DeviceRef, type MadeInvite, type Profile, type ProfileBody, type Source, type SourceDevice, type WearableStatus } from "../api";
import { fmtNum } from "../lib/format";
import { wearableLine } from "./WearableConnect";
import { vpnNames } from "../lib/vpn";
import { EmailField, InviteLink } from "./InviteLink";

type Props = { onChanged: (id?: string) => void; onClose: () => void; professional?: boolean };

/** The confirmation for a person under 18 (process/Registration.md 3.4), in the clinician's or the parent's words. */
export const guardianText = (professional: boolean) =>
  professional ? "The parents agreed to taking part" : "I'm a parent or legal guardian and I agree";

/** A person was just added: their id for the VPN names, and the patient's invite link (or why there is none). */
type Added = { id: string; name: string; made: MadeInvite | null; inviteError: string | null };

/** A new person: only the name. No id (the server draws a pseudonymous one) and no source: source and devices are
 *  filled in when the phone's first data arrives (process/Registration.md, 3.2), and can be changed here later. */
const empty = (): ProfileBody => ({
  name: "", source: "", all_devices: true, devices: [], baseline_first: null, baseline_last: null, reference: null,
});

export { vpnNames };

/** The message after saving a profile. Devices the laptop night rule no longer applies to (removed from
 *  the profile, profiles.carry_in_use) are named, since adding them again does not switch it back on. */
export function savedMessage(res: { id?: string; name: string; pending: boolean; waiting?: boolean;
  night_isolated_dropped?: string[] }): string {
  const base = res.waiting
    ? `Saved. ${res.name} has no recording yet. Source and devices are filled in when the phone's first data arrives`
      + (res.id ? ` (study VPN: dataset ${vpnNames(res.id).dataset}, device ${vpnNames(res.id).device}).` : ".")
    : res.pending
    ? `Saved. ${res.name}'s data is prepared by the next export run (python -m cmn_frontend.export); until then the overview is empty.`
    : "Saved.";
  const dropped = res.night_isolated_dropped ?? [];
  if (!dropped.length) return base;
  return `${base} ${dropped.join(", ")} ${dropped.length === 1 ? "is" : "are"} no longer in this profile, so the night `
    + "rule for lone 5-minute slots (open tabs refreshing at night) no longer applies to "
    + `${dropped.length === 1 ? "it" : "them"}. Adding a device again does not switch the rule back on.`;
}

/** Multi-profile users: people, their traffic source, which devices belong to them, baseline period. */
export function ProfileSettings({ onChanged, onClose, professional = false }: Props) {
  const [profiles, setProfiles] = useState<Profile[] | null>(null);
  const [sources, setSources] = useState<Source[]>([]);
  const [editing, setEditing] = useState<string | "new" | null>(null);
  const [form, setForm] = useState<ProfileBody | null>(null);
  const [devices, setDevices] = useState<SourceDevice[] | null>(null);
  const [msg, setMsg] = useState<{ kind: "ok" | "error"; text: string } | null>(null);
  const [onlyFree, setOnlyFree] = useState(false);
  // adding a person: under 18 needs the confirmation; the email only goes with the invite link, it is not stored
  const [under18, setUnder18] = useState(false);
  const [guardian, setGuardian] = useState(false);
  const [email, setEmail] = useState("");
  const [added, setAdded] = useState<Added | null>(null);
  // a save runs once at a time: a double click on "Add the person" would add two people, each with an open link
  // (review of PR 97). The ref stops the second click even before the disabled button is drawn.
  const [busy, setBusy] = useState(false);
  const running = useRef(false);
  // the wearable per person: the status only; the person connects it and chooses who sees it (My week)
  const [wear, setWear] = useState<{ available: boolean; profiles: Record<string, WearableStatus> } | null>(null);

  const load = async () => {
    const [list, srcs] = await Promise.all([api.profiles(), api.sources()]);
    setSources(srcs);
    setProfiles(list.map((p) => p.config));
    api.wearables().then(setWear).catch(() => setWear(null));
  };
  useEffect(() => { load().catch((e) => setMsg({ kind: "error", text: String(e.message ?? e) })); }, []);

  useEffect(() => {
    if (!form?.source) return;
    setDevices(null);
    api.sourceDevices(form.source).then(setDevices).catch(() => setDevices([]));
  }, [form?.source]);

  const source = sources.find((s) => s.source === form?.source);
  const chosen = useMemo(() => new Set(form?.devices.map((d) => d.ip) ?? []), [form]);
  const editingName = profiles?.find((p) => p.id === editing)?.name;
  // "None yet" only for a person still waiting: a source, once there, is never emptied (review of PR 94). A new person
  // starts without one (the form has only the name)
  const canWait = !profiles?.find((p) => p.id === editing)?.source;

  const startEdit = (p: Profile) => {
    setEditing(p.id); setMsg(null);
    setForm({ name: p.name, source: p.source, all_devices: p.all_devices, devices: p.devices,
      baseline_first: p.baseline_first, baseline_last: p.baseline_last, reference: p.reference ?? p.reference_mode });
  };
  const startNew = () => {
    setEditing("new"); setMsg(null); setForm(empty()); setAdded(null);
    setUnder18(false); setGuardian(false); setEmail("");
  };

  const toggleDevice = (d: SourceDevice) => {
    if (!form) return;
    const devs: DeviceRef[] = chosen.has(d.ip)
      ? form.devices.filter((x) => x.ip !== d.ip)
      : [...form.devices, { ip: d.ip, label: d.label }];
    setForm({ ...form, devices: devs });
  };
  const setLabel = (ip: string, label: string) =>
    form && setForm({ ...form, devices: form.devices.map((d) => (d.ip === ip ? { ...d, label } : d)) });

  /** A new person: the profile, then the patient's invite link (with the email, if given). */
  const add = async () => {
    if (!form) return;
    let res: Profile;
    try {
      res = await api.createProfile({ ...form, name: form.name.trim(), under_18: under18, guardian_agreed: under18 && guardian });
    } catch (e) {
      setMsg({ kind: "error", text: String((e as Error).message) });
      return;
    }
    let made: MadeInvite | null = null;
    let inviteError: string | null = null;
    try {
      made = await api.makeInvite(res.id, { kind: "patient", ...(email.trim() ? { email: email.trim() } : {}) });
    } catch (e) {
      inviteError = String((e as Error).message);
    }
    setAdded({ id: res.id, name: res.name, made, inviteError });
    setEditing(null); setForm(null); setMsg(null);
    try {
      await load();
    } catch (e) {
      setMsg({ kind: "error", text: `${res.name} was added, but the list could not be loaded again: ${(e as Error).message}` });
    }
    onChanged(res.id);
  };

  const update = async () => {
    try {
      const res = await api.updateProfile(editing!, form!);
      setMsg({ kind: "ok", text: savedMessage(res) });
      setEditing(null); setForm(null);
      await load();
      onChanged(res.id);
    } catch (e) {
      setMsg({ kind: "error", text: String((e as Error).message) });
    }
  };

  const save = async () => {
    if (!form || running.current) return;
    running.current = true;
    setBusy(true);
    try {
      await (editing === "new" ? add() : update());
    } finally {
      running.current = false;
      setBusy(false);
    }
  };

  const remove = async (p: Profile) => {
    if (!window.confirm(`Delete the profile ${p.name}? Its computed data stays on disk. A connected wearable is `
      + `disconnected: its access is removed at Google and all its nights are deleted. Only ${p.name} can `
      + "connect it again.")) return;
    const out = await api.deleteProfile(p.id);
    if (out.wearable_revoked === false) setMsg({ kind: "error", text: `${p.name}'s wearable nights were deleted, but `
      + "Google did not confirm that the access was removed. Please ask them to remove \"Meanwhile research "
      + "prototype\" in their Google account (myaccount.google.com/connections)." });
    await load();
    onChanged();
  };

  const shown = (devices ?? []).filter((d) => !onlyFree || chosen.has(d.ip) || d.assigned_to.filter((n) => n !== editingName).length === 0);

  return (
    <section className="card">
      <div className="card-head row-between">
        <div>
          <h2>People and devices</h2>
          <p className="sub">Who is monitored, from which traffic source, and which devices belong to whom.
            A person's metrics are computed on their own devices only.</p>
        </div>
        <button className="btn" onClick={onClose}>Back to overview</button>
      </div>

      {msg && <p className={msg.kind === "error" ? "error" : "notice"}>{msg.text}</p>}
      {!profiles && <p className="muted">Loading…</p>}

      {added && !form && (
        <div className="person-added" aria-live="polite">
          <h3 className="login-sub">{added.name} was added</h3>
          <p><b>For the study team:</b> add the phone to the study VPN with <code>add-phone.sh</code> as
            device <code>{vpnNames(added.id).device}</code>, dataset <code>{vpnNames(added.id).dataset}</code>. Source and
            devices are filled in with the first data. The invite only opens on a phone in the VPN, so this comes first.</p>
          {added.made && <InviteLink made={added.made} title="The patient's invite link" />}
          {added.inviteError && <p className="error">The invite link could not be made: {added.inviteError} You can make
            it later in the care plan, under Login.</p>}
          <div className="row-actions"><button className="btn" onClick={() => setAdded(null)}>Done</button></div>
        </div>
      )}

      {profiles && !form && !added && (
        <>
          <div className="profile-list">
            {profiles.map((p) => (
              <div key={p.id} className="profile-row">
                <div>
                  <div className="p-name">{p.name}</div>
                  <div className="muted small">
                    {p.source
                      ? <><code>{p.source}</code>, {p.all_devices ? "all devices of the source" : `${p.devices.length} device${p.devices.length === 1 ? "" : "s"}: ${p.devices.map((d) => d.label || d.ip).join(", ")}`}</>
                      : <>waiting for the first data (<code>{vpnNames(p.id).dataset}</code>)</>}
                  </div>
                  {wear && (wear.available || wear.profiles[p.id]?.connected) && !p.persona && (
                    <div className="muted small" title="The person connects a wearable in My week and chooses who may see its sleep data.">
                      {wearableLine(wear.profiles[p.id])}
                      {wear.profiles[p.id]?.connected && !("last_sync" in wear.profiles[p.id]) && " (sleep not shared with you)"}
                    </div>
                  )}
                </div>
                <div className="row-actions">
                  <button className="btn" onClick={() => startEdit(p)}>Edit</button>
                  <button className="btn btn-quiet" onClick={() => remove(p)}>Delete</button>
                </div>
              </div>
            ))}
          </div>
          <button className="btn btn-primary" onClick={startNew}>+ Add a person</button>
        </>
      )}

      {form && editing === "new" && (
        <div className="editor add-person">
          <h3>New person</h3>
          <div className="field">
            <label htmlFor="new-person-name">Display name</label>
            <input id="new-person-name" autoFocus value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })}
              placeholder="e.g. Lea M." aria-describedby="new-person-name-hint" />
            <span id="new-person-name-hint" className="field-hint">First name and initial. It stays on this server; the id is random.</span>
          </div>
          <label className="check-line">
            <input type="checkbox" checked={under18} onChange={(e) => { setUnder18(e.target.checked); setGuardian(false); }} />
            <span>Under 18?</span>
          </label>
          {under18 && (
            <label className="check-line check-indent">
              <input type="checkbox" checked={guardian} onChange={(e) => setGuardian(e.target.checked)} />
              <span>{guardianText(professional)}</span>
            </label>
          )}
          <EmailField label="Patient's email (optional)" value={email} onChange={setEmail} />
          <p className="field-hint">After adding, you get the names for the study VPN and the patient's invite link with a QR
            code. Source and devices are filled in when the phone's first data arrives; you can change them here later.</p>
          <div className="row-actions">
            <button className="btn btn-primary" onClick={save} disabled={busy || !form.name.trim() || (under18 && !guardian)}>
              {busy ? "Adding…" : "Add the person"}</button>
            <button className="btn btn-quiet" onClick={() => { setForm(null); setEditing(null); }}>Cancel</button>
          </div>
        </div>
      )}

      {form && editing !== "new" && (
        <div className="editor">
          <h3>{`Edit ${editingName}`}</h3>
          <div className="form-grid">
            <label className="field">Name
              <input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} placeholder="e.g. Lea M." />
              <span className="muted small">First name and initial. It stays on this server; the id is random.</span>
            </label>
            <label className="field">Traffic source
              <select value={form.source} onChange={(e) => setForm({ ...form, source: e.target.value, devices: [] })}>
                {canWait && <option value="">None yet: filled in with the first data</option>}
                {sources.map((s) => (
                  <option key={s.source} value={s.source}>
                    {s.source} {s.has_plan ? "(scripted)" : "(live)"}, {s.n_days} days
                  </option>
                ))}
              </select>
            </label>
          </div>

          {!form.source && (
            <p className="muted small">Source and devices are filled in when the phone's first data arrives: the study
              team adds the phone to the study VPN as dataset <code>{vpnNames(editing!).dataset}</code>, device{" "}
              <code>{vpnNames(editing!).device}</code>. You can change them here afterwards.</p>
          )}

          {form.source && <fieldset className="fieldset">
            <legend>Devices</legend>
            <label className="radio"><input type="radio" checked={form.all_devices} onChange={() => setForm({ ...form, all_devices: true })} />
              All devices of this source <span className="muted small">(one person per router; for the scripted runs this keeps the evaluation's numbers)</span></label>
            <label className="radio"><input type="radio" checked={!form.all_devices} onChange={() => setForm({ ...form, all_devices: false })} />
              Only the devices selected below</label>
            {!form.all_devices && (
              <>
                <div className="row-between">
                  <span className="muted small">Local addresses seen in this source, most traffic first.</span>
                  <label className="toggle"><input type="checkbox" checked={onlyFree} onChange={(e) => setOnlyFree(e.target.checked)} /> hide devices of other people</label>
                </div>
                {!devices && <p className="muted">Loading devices…</p>}
                {devices && devices.length === 0 && <p className="muted">No devices found yet. They appear after the export has processed this source.</p>}
                {devices && devices.length > 0 && (
                  <div className="table-wrap scroll-y">
                    <table className="device-table">
                      <thead><tr><th /><th>Address</th><th>Name</th><th className="num">Packets</th><th className="num">Days</th><th>Belongs to</th></tr></thead>
                      <tbody>
                        {shown.map((d) => {
                          const on = chosen.has(d.ip);
                          const others = d.assigned_to.filter((n) => n !== editingName);
                          return (
                            <tr key={d.ip} className={on ? "selected" : ""}>
                              <td><input type="checkbox" checked={on} onChange={() => toggleDevice(d)} aria-label={`Use ${d.ip}`} /></td>
                              <td><code>{d.ip}</code></td>
                              <td>{on
                                ? <input className="inline-input" value={form.devices.find((x) => x.ip === d.ip)?.label ?? ""} placeholder="e.g. Anna's phone"
                                    onChange={(e) => setLabel(d.ip, e.target.value)} />
                                : <span className="muted">{d.label || "–"}</span>}</td>
                              <td className="num">{fmtNum(d.packets)}</td>
                              <td className="num">{d.days}</td>
                              <td>{others.length ? <span className="pill pill-beige">{others.join(", ")}</span> : <span className="muted small">nobody</span>}</td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                )}
              </>
            )}
          </fieldset>}

          <fieldset className="fieldset">
            <legend>Baseline period</legend>
            {source?.has_plan
              ? <p className="muted small">This is a scripted run: baseline and clinical phase come from its plan.</p>
              : (
                <>
                  <p className="muted small">The days that show this person's usual behaviour; later days are compared with them.
                    Leave empty to use the first 14 days with data.</p>
                  <div className="form-grid">
                    <label className="field">From <input type="date" value={form.baseline_first ?? ""} min={source?.first_day ?? undefined} max={source?.last_day ?? undefined}
                      onChange={(e) => setForm({ ...form, baseline_first: e.target.value || null })} /></label>
                    <label className="field">To <input type="date" value={form.baseline_last ?? ""} min={form.baseline_first ?? source?.first_day ?? undefined} max={source?.last_day ?? undefined}
                      onChange={(e) => setForm({ ...form, baseline_last: e.target.value || null })} /></label>
                  </div>
                </>
              )}
          </fieldset>

          <fieldset className="fieldset">
            <legend>Healthy reference</legend>
            {profiles?.find((p) => p.id === editing)?.persona
              ? <p className="muted small">Whether this person's days count as "typical" (the reference group) when the others are compared.
                Scripted personas count with their baseline weeks (a typical everyday profile); add reference volunteers with all their days.</p>
              : <p className="muted small">Whether this person's days count as "typical" when other real people are compared. Until enough
                people count, they are compared with published norms (About the data). Choose "All days" only for a volunteer without
                symptoms. The scripted personas are compared with each other only.</p>}
            <label className="field">Counts as typical reference
              <select value={form.reference ?? (profiles?.find((p) => p.id === editing)?.persona ? "baseline" : "none")}
                onChange={(e) => setForm({ ...form, reference: e.target.value as "none" | "baseline" | "all" })}>
                <option value="none">Not used</option>
                <option value="baseline">Baseline days only</option>
                <option value="all">All days (reference volunteer)</option>
              </select>
            </label>
          </fieldset>

          <div className="row-actions">
            <button className="btn btn-primary" onClick={save}
              disabled={busy || !form.name.trim() || (!!form.source && !form.all_devices && form.devices.length === 0)}>Save</button>
            <button className="btn btn-quiet" onClick={() => { setForm(null); setEditing(null); }}>Cancel</button>
          </div>
        </div>
      )}
    </section>
  );
}
