/**
 * The study information on the invite page, which the person agrees to with the required checkbox
 * (process/Registration.md 3.4). It is on the page itself, not only behind a link.
 *
 * CONSENT_VERSION is the version of this text. Raise it here and in the backend (consent.CONSENT_VERSION) whenever the
 * text changes: the page sends the version it showed, the server refuses another one, and consent.json records it.
 * tests/test_registration_screens.py checks that both are the same. 2: 143 for adults and the optional Fitbit added.
 * 3: the assistant doesn't get the person's name (process/Registration.md 3.6). 4: the name is replaced before the
 * assistant gets the data, though not every way of writing it, and the names in clinicians' emails go through Resend.
 * 5: a person's days can become part of the typical range others are compared with (Settings, "Counts as typical").
 */
export const CONSENT_VERSION = 5;

/** Where the portal part of the privacy policy is: docs/privacy.html, served by the portal (vite.config.ts). */
export const PRIVACY_URL = "/privacy.html#portal";

const T = {
  patient: {
    together: "You and your clinician look at it together and talk about what it shows.",
    measured: "While the study VPN is on, your phone's internet traffic passes the study's computer. It records:",
    online: "when your phone is online, minute by minute;",
    notMeasured: "What you read, watch, write or search, your messages, photos and passwords: these are encrypted. "
      + "Also not who you talk to, and not where you are. It can't tell whether you sleep, only whether your phone is quiet. "
      + "If you connect a Fitbit, which is optional, the portal also gets your sleep from it; you choose who sees it.",
    own: "You see your own days in this portal.",
    others: "Your clinicians in the study see the same days, how they compare with what is typical, their notes, and "
      + "visits to crisis or self-harm sites, so they can support you quickly. A parent sees them too, but only with a "
      + "parent login for you.",
    typical: "Your days can also help to show what is typical. If this is switched on for you, a week of your usual "
      + "days goes into a range that other people in the study are compared with. Their clinicians and parents see the "
      + "range, not your days, and your name only if they can see your days anyway. If you don't want this, tell your "
      + "clinician.",
    assistant: "The portal has an assistant that explains the data when someone asks it. Its answers may be written by "
      + "Anthropic's Claude in the USA, which then gets the data the answer needs. We replace your name before that, "
      + "but we can't catch every way of writing it, so please don't write full names in the portal.",
    emails: "Clinicians can get emails about new observations. If a clinician turns names on, these emails contain the "
      + "name the portal shows for you (for example \"Lea M.\"), and they go through Resend, the service that sends "
      + "our emails.",
    stop: "You can stop at any time: switch off the study VPN and tell your clinician or the study team.",
    agree: "I have read this and I agree to take part.",
  },
  parent: {
    together: "The person taking part and their clinician look at it together and talk about what it shows.",
    measured: "While the study VPN is on, the person's phone sends its internet traffic through the study's computer. "
      + "It records:",
    online: "when the phone is online, minute by minute;",
    notMeasured: "What the person reads, watches, writes or searches, their messages, photos and passwords: these are "
      + "encrypted. Also not who they talk to, and not where they are. It can't tell whether they sleep, only whether "
      + "the phone is quiet. If the person connects a Fitbit, which is optional, the portal also gets their sleep from it; "
      + "they choose who sees it.",
    own: "The person taking part sees their own days.",
    others: "Their clinicians in the study, and you with this login, see the same days, how they compare with what is "
      + "typical, the notes, and visits to crisis or self-harm sites, so you can support them quickly. Your login "
      + "sees only this person.",
    typical: "The person's days can also help to show what is typical. If this is switched on for them, a week of their "
      + "usual days goes into a range that other people in the study are compared with. Those people's clinicians and "
      + "parents see the range, not this person's days, and the name only if they can see the days anyway. If you don't "
      + "want this, tell the clinician.",
    assistant: "The portal has an assistant that explains the data when someone asks it. Its answers may be written by "
      + "Anthropic's Claude in the USA, which then gets the data the answer needs. We replace the person's name before "
      + "that, but we can't catch every way of writing it, so please don't write full names in notes.",
    emails: "Clinicians can get emails about new observations. If a clinician turns names on, these emails contain the "
      + "name the portal shows for the person (for example \"Lea M.\"), and they go through Resend, the service that "
      + "sends our emails.",
    stop: "Taking part can be stopped at any time: tell the clinician or the study team.",
    agree: "I have read this and I agree to take part as a parent.",
  },
};

/** What Meanwhile is for, that it is used with the clinician, what is and isn't measured, and who sees what. */
export function StudyInfo({ parent }: { parent: boolean }) {
  const t = parent ? T.parent : T.patient;
  return (
    <div className="study-info">
      <h3>What Meanwhile is for</h3>
      <p>Meanwhile notices when daily routines drift, for example later nights, less time online with friends, or more
        time on the phone at night. Such changes can be an early sign that someone is not doing well. The aim is to
        support well-being, not to check up on anyone.</p>

      <h3>Used together with the clinician</h3>
      <p>{t.together} Meanwhile is a research prototype from a bachelor project at the University of St. Gallen (HSG),
        not a diagnosis. Nobody watches it around the clock: if you need help right away, call 144 (emergency), 147
        (help for young people) or 143 (Die Dargebotene Hand, for adults).</p>

      <h3>What is measured</h3>
      <p>{t.measured}</p>
      <ul>
        <li>{t.online}</li>
        <li>how much it is used: the amount of traffic, not what it contains;</li>
        <li>which sites and apps it contacts, by name (like youtube.com), not the pages or videos.</li>
      </ul>
      <h3>What is not measured</h3>
      <p>{t.notMeasured}</p>

      <h3>Who sees what</h3>
      <ul>
        <li>{t.own}</li>
        <li>{t.others}</li>
        <li>{t.typical}</li>
        <li>The study team runs the computer the data is stored on. It is only
          reachable in the study's own network, not from the open internet.</li>
        <li>{t.assistant}</li>
        <li>{t.emails}</li>
      </ul>

      <h3>Taking part is voluntary</h3>
      <p>{t.stop} To have the data deleted, write to <a href="mailto:study@example.org">study@example.org</a>.</p>
      <p><a href={PRIVACY_URL} target="_blank" rel="noopener">The privacy policy</a> says what the portal stores, where,
        and for how long.</p>
    </div>
  );
}

/** The text of the required checkbox. */
export const agreeText = (parent: boolean) => (parent ? T.parent : T.patient).agree;
