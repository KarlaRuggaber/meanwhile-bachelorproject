"""Registration, PR 4 (process/Registration.md 3.4 and 4): what the portal screens and the backend have to agree on.

The screens themselves are tested with vitest (InvitePage, PersonLogins, ProfileSettings, lib/invite).
"""

from __future__ import annotations

import re

from cmn_frontend import auth
from cmn_frontend.consent import CONSENT_VERSION

from test_registration_ids import BACKEND

WEB = BACKEND.parent / "web" / "src"
DOCS = BACKEND.parents[1] / "docs"


def test_the_invite_page_shows_the_consent_text_the_backend_records():
    """The page sends the version of the study information it showed; the server refuses another one. Both constants
    have to be raised together whenever the text in StudyInfo.tsx changes."""
    src = (WEB / "components" / "StudyInfo.tsx").read_text(encoding="utf-8")
    m = re.search(r"export const CONSENT_VERSION = (\d+);", src)
    assert m, "StudyInfo.tsx has no CONSENT_VERSION"
    assert int(m.group(1)) == CONSENT_VERSION


def test_the_invite_page_checks_usernames_as_the_backend():
    """The page checks the username while it is typed (the password length comes from check's min_password)."""
    src = (WEB / "lib" / "invite.ts").read_text(encoding="utf-8")
    m = re.search(r"export const USERNAME_RE = /(.+)/;", src)
    assert m and m.group(1) == auth.USERNAME_RE.pattern


def test_the_privacy_policy_has_the_portal_section_the_invite_page_links_to():
    html = (DOCS / "privacy.html").read_text(encoding="utf-8")
    assert 'id="portal"' in html
    src = (WEB / "components" / "StudyInfo.tsx").read_text(encoding="utf-8")
    assert 'PRIVACY_URL = "/privacy.html#portal"' in src
    for text in (html, src):                    # both say that a person's days can serve as a comparison for others
        assert "typical range that other people" in " ".join(text.split()) or "into a range that other people" in text
