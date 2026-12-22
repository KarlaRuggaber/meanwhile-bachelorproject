import { useId, useRef, useState } from "react";
import type { MadeInvite } from "../api";
import { fmtWhen, fullLink } from "../lib/invite";
import { QrCode } from "./QrCode";

/** Where the link opens: the portal is only reachable in the tailnet and, for patients' phones, the study VPN. */
const WHERE: Record<string, string> = {
  patient: "The patient opens it on their phone, with the study VPN switched on: the portal only opens there.",
  parent: "The parent opens it on a phone with the study VPN switched on, or on a device in the study's tailnet.",
  reset: "It opens on a phone with the study VPN switched on, or on a device in the study's tailnet.",
};

/**
 * A link that was just made: shown once (only its hash is stored), with Copy and a QR code to scan off the screen,
 * and whether it was also sent by email.
 */
export function InviteLink({ made, title, onDone }: { made: MadeInvite; title: string; onDone?: () => void }) {
  const link = fullLink(made.link, window.location.origin);
  const field = useRef<HTMLInputElement>(null);
  const [copied, setCopied] = useState<"" | "ok" | "error">("");

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(link);
      setCopied("ok");
    } catch {       // no clipboard API (not https, or refused): the selected field and the older copy command
      field.current?.select();
      let ok = false;
      try { ok = document.execCommand("copy"); } catch { /* not supported */ }
      setCopied(ok ? "ok" : "error");
    }
  };

  return (
    <div className="invite-made" aria-live="polite">
      <h4>{title}</h4>
      <p>Works once, until {fmtWhen(made.invite.expires_at)}. It is only shown now: copy it, or scan the code with the
        phone's camera. {WHERE[made.invite.kind] ?? ""}</p>
      <div className="invite-link-row">
        <input ref={field} readOnly value={link} aria-label="Invite link" onFocus={(e) => e.target.select()} />
        <button type="button" className="btn" onClick={copy}>{copied === "ok" ? "Copied" : "Copy"}</button>
      </div>
      {copied === "error" && <p className="error">Could not copy here. The link is selected: copy it by hand.</p>}
      <QrCode text={link} label="QR code of the invite link" />
      {made.emailed && <p className="notice">Also sent by email. The address is not stored.</p>}
      {made.email_error && <p className="error">{made.email_error}</p>}
      {onDone && <div className="row-actions"><button type="button" className="btn" onClick={onDone}>Done</button></div>}
    </div>
  );
}

/** The optional email for a new link: the server sends the link there once and does not store the address. */
export function EmailField({ value, onChange, label = "Email (optional)" }: {
  value: string; onChange: (v: string) => void; label?: string;
}) {
  const id = useId();
  return (
    <div className="field">
      <label htmlFor={id}>{label}</label>
      <input id={id} type="email" inputMode="email" autoComplete="off" value={value} onChange={(e) => onChange(e.target.value)}
        aria-describedby={`${id}-hint`} />
      <span id={`${id}-hint`} className="field-hint">The link is also sent there. The address is not stored.</span>
    </div>
  );
}
