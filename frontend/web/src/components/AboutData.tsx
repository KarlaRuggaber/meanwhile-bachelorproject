import type { ReactNode } from "react";
import type { Config, CritKey, Observed, ObservedTrack } from "../api";
import { Icon, type IconName } from "./Icon";
import { ObservabilityTable } from "./ObservabilityCard";
import { TypicalRangeSources } from "./TypicalRangeSources";

type Item = { icon: IconName; title: string; text: ReactNode };

/** What the home router records. Shown on the "About the data" tab (D8). */
export const SEES: Item[] = [
  { icon: "clock", title: "When devices are in use", text: "Time stamps and amount of traffic of each registered device, per 5 minutes." },
  { icon: "moon", title: "When devices go quiet at night", text: "The longest stretch at night without active use, and when use starts again." },
  { icon: "globe", title: "Which sites and services, by name", text: "Hostnames such as “youtube.com” from DNS look-ups: the site, not the page or the video." },
  { icon: "chat", title: "Chat sessions", text: "Connections to messaging services and how long they last, not who is written to." },
  { icon: "globe", title: "Time on AI chatbots", text: "That ChatGPT, Claude or Gemini is used and when, like any other site." },
  { icon: "alert", title: "Visits to crisis and self-harm help sites", text: "By hostname only; shown to the care team as a flag, never switched off." },
];

/** What it cannot see, stated explicitly (reviewer and UZH team feedback). */
export const CANNOT_SEE: Item[] = [
  { icon: "lock", title: "No search terms", text: "What is typed into a search engine is encrypted (HTTPS) and never recorded." },
  { icon: "lock", title: "No page content", text: "No URLs or paths, no text, images or videos of a page; only the site's name." },
  { icon: "lock", title: "No message content", text: "Not what is written or said in chats, calls or e-mails, and not with whom." },
  { icon: "lock", title: "Not who someone talks to in games and forums", text: "For Roblox, Discord or forums only that the site is used and when; never who someone writes or talks to, or what is said." },
  { icon: "lock", title: "Not what is asked of AI chatbots", text: "For ChatGPT, Claude or Gemini only the time on the site; never the questions or the answers." },
  { icon: "data", title: "Home Wi-Fi, and mobile data only with the VPN", text: "On a phone with the study's VPN also on mobile data; without it, nothing on mobile data, at school, at friends' or on other networks." },
  { icon: "moon", title: "Quiet is not asleep", text: "A quiet device can mean asleep, away, reading, or the phone switched off; a phone used in bed shortens the quiet window. And the reverse: someone can sleep badly or lie awake without touching a device." },
  { icon: "person", title: "Not who is using a device", text: "A shared laptop or tablet counts for the person it is registered to." },
];

function ItemList({ items }: { items: Item[] }) {
  return (
    <ul style={{ listStyle: "none", padding: 0, margin: 0, display: "grid", gap: 10 }}>
      {items.map((it) => (
        <li key={it.title} style={{ display: "grid", gridTemplateColumns: "22px 1fr", gap: 8, alignItems: "start" }}>
          <span aria-hidden="true" style={{ paddingTop: 2 }}><Icon name={it.icon} /></span>
          <span><b>{it.title}</b><br /><span className="small muted">{it.text}</span></span>
        </li>
      ))}
    </ul>
  );
}

type Props = {
  cfg: Config;
  /** Criteria in the care plan's focus (highlighted in the observability table). */
  focus?: CritKey[];
  onAsk?: (question: string, focus: string) => void;
  /** The typical range in use for this person, and the track names (for "Where the typical range comes from"). */
  reference?: Observed["reference"];
  tracks?: ObservedTrack[];
  /** A scripted persona: compared with the other personas, not with norms or real people. */
  scripted?: boolean;
};

/**
 * "About the data" tab (clinicians and parents): what the network sees and cannot see, how well each DSM-5 criterion
 * C1–C9 can be observed from it, and where the typical range comes from. Mounted by App.tsx as its own tab (T3).
 */
export function AboutData({ cfg, focus = [], onAsk, reference, tracks, scripted }: Props) {
  return (
    <>
      <section className="card">
        <div className="card-head">
          <h2><Icon name="data" label="About the data" /> About the data</h2>
          <p className="sub">The portal only uses metadata the home router sees: when devices are online, how much traffic they
            send, and the names of the sites they connect to. These are proxies for behaviour, not measurements of mood or sleep.</p>
        </div>
        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(280px, 1fr))", gap: 20 }}>
          <div>
            <h3 style={{ marginTop: 0 }}>What the network sees</h3>
            <ItemList items={SEES} />
          </div>
          <div>
            <h3 style={{ marginTop: 0 }}>What it cannot see</h3>
            <ItemList items={CANNOT_SEE} />
          </div>
        </div>
        <details className="howto">
          <summary>A wearable next to the network</summary>
          <p>A person can connect a wearable in My week (for now a Fitbit) and choose who may see its sleep. The quiet-window
            chart then draws the sleep the wearable measured as a dashed outline over each night, with the times awake lighter,
            also on nights without network data. It shows how far "devices quiet" is from "asleep", and when the person woke up
            in the night. "Asleep" is the wearable's estimate from movement and heart rate, not a sleep lab's, and it is
            converted to Swiss time. The wearable adds no flags and no usual range, and it doesn't change the quiet window or
            any score.</p>
        </details>
        <details className="howto">
          <summary>How the numbers are made</summary>
          <p>Every day, the traffic of the person's devices becomes a set of metrics (e.g. quiet window, number of different sites).
            Each metric is compared with the range where it starts to count and turned into a score between 0 and 1; the weighted
            scores add up to a likelihood per criterion. A criterion counts as present only when the likelihood stays high on
            several days of a period. Hostnames can be hidden by DNS-over-HTTPS or iCloud Private Relay; background traffic
            (updates, backups) is filtered out before the metrics are computed.</p>
        </details>
      </section>

      {cfg.observability && (
        <section className="card">
          <div className="card-head">
            <h2>How well each criterion can be seen</h2>
            <p className="sub">Per DSM-5 criterion C1–C9, from the project's symptom–network mapping: what the network can observe,
              what it cannot, and the known caveats. Criteria that are not scored have no likelihood.</p>
          </div>
          <ObservabilityTable cfg={cfg} focus={focus} onAsk={onAsk} />
        </section>
      )}

      <TypicalRangeSources reference={reference} tracks={tracks} scripted={scripted} />
    </>
  );
}
