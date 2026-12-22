"""Help sites the portal always counts, in addition to the thesis lists (team, 02.12.2026).

The thesis lists (metrics.common CRISIS_SLDS, THERAPY_SLDS, MENTAL_HEALTH_SLDS) know few Swiss sites, and a
model asked about the hostname alone misses help sites whose name does not say it: Claude Haiku filed
projuventute.ch as "other" (two of three answers). A site listed here counts like a site on the thesis lists:
in the visits per site group (shown to clinicians and parents) and as category "help", whatever a model said
(sites.fixed_lists). The thesis metrics and their lists do not change.

The visits are counted when a page is shown, from the sites of the day records (sites.group_visits), not in the
export: a change here needs a portal deploy, no recomputing, and applies to past days as well.

Rules for an entry:
- the registered domain, in any form (projuventute.ch, mind.org.uk); every host below it counts;
- the organisation's own site, checked by hand (the domain exists and is that organisation); no general
  health portal, no site for any doctor (those are "health", sites.CORRECTIONS);
- not on a thesis list already.

Groups as daily.site_visits: "crisis" (helplines and crisis chats), "therapy" (finding or getting therapy,
psychiatric clinics), "mental_health" (information, counselling, self-help, prevention).

Who sees the visits (team, 02.12.2026): clinicians see every site here. Parents do not see the sites in
PROFESSIONALS_ONLY: helplines and counselling for children and young people, and counselling on sexual or gender
identity. A child may contact them because of the parents, and a visit could tell a parent of a coming-out. A new
entry of either kind goes into PROFESSIONALS_ONLY as well, also one from the thesis lists (147.ch, Pro Juventute's
helpline). For parents these sites are left out of the visits per site group, of the crisis and therapy signals of
a day and of their flag (api.shown_site_visits); the criterion values themselves stay as the thesis computes them.
"""

from __future__ import annotations

HELP_SITES: dict[str, frozenset[str]] = {
    "crisis": frozenset({
        "elternnotruf.ch",            # Elternnotruf, 24-hour helpline for parents
        "krisenchat.de",              # crisis chat for young people (Germany)
        "nummergegenkummer.de",       # Nummer gegen Kummer, helpline for children, young people, parents
        "rataufdraht.at",             # Rat auf Draht 147 (Austria)
    }),
    "therapy": frozenset({
        "psychologie.ch",             # FSP, Swiss psychologists: find a psychotherapist
        "pukzh.ch",                   # Psychiatrische Universitätsklinik Zürich
        "upk.ch",                     # Universitäre Psychiatrische Kliniken Basel
        "upd.ch",                     # Universitäres Psychiatrisches Zentrum Bern
        "clienia.ch",                 # Clienia, psychiatry and psychotherapy
        "sanatorium-kilchberg.ch",    # private psychiatric clinic
        "talkspace.com",              # online therapy
    }),
    "mental_health": frozenset({
        "projuventute.ch",            # Pro Juventute (runs 147, counselling for young people)
        "selbsthilfeschweiz.ch",      # Selbsthilfe Schweiz, self-help groups
        "promentesana.ch",            # Pro Mente Sana
        "wie-gehts-dir.ch",           # campaign "Wie geht's dir?"
        "dureschnufe.ch",             # Swiss mental-health campaigns
        "npg-rsp.ch",                 # Netzwerk Psychische Gesundheit Schweiz
        "santepsy.ch",                # SantéPsy (Romandie)
        "stopsuicide.ch",             # Stop Suicide (Romandie)
        "ipsilon.ch",                 # Ipsilon, suicide prevention Switzerland
        "reden-kann-retten.ch",       # suicide prevention campaign (de)
        "parler-peut-sauver.ch",      # (fr)
        "parlare-puo-salvare.ch",     # (it)
        "ciao.ch",                    # information and counselling for 11 to 20 year olds (fr)
        "vask.ch",                    # relatives of people with a mental illness
        "du-bist-du.ch",              # counselling for young LGBTQ people
        "safezone.ch",                # online addiction counselling
        "suchtschweiz.ch",            # Sucht Schweiz
        "deutsche-depressionshilfe.de",
        "jugendnotmail.de",           # online counselling for young people
        "7cups.com",                  # online emotional support
        "nami.org", "mhanational.org", "afsp.org",
    }),
}

ALL: frozenset[str] = frozenset().union(*HELP_SITES.values())

# Shown to clinicians only, never to parents (see above).
PROFESSIONALS_ONLY: frozenset[str] = frozenset({
    "nummergegenkummer.de", "rataufdraht.at", "krisenchat.de", "jugendnotmail.de",   # helplines for young people
    "projuventute.ch", "ciao.ch",                                                     # counselling for young people
    "du-bist-du.ch",                                                                  # sexual and gender identity
    "147.ch",                                                                         # on the thesis crisis list
})
