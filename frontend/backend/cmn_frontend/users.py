"""Manage logins of the results portal (stored in <CMN_HOME>/users.json, default ~/cmn-data/frontend).

    python -m cmn_frontend.users list
    python -m cmn_frontend.users invite --role multi --professional   # a clinician invite link, sent by the study team
    python -m cmn_frontend.users reset dr-meier                       # a reset link (also for clinicians)
    python -m cmn_frontend.users access dr-meier assigned             # the people assigned to them; `all`: `*`
    python -m cmn_frontend.users add anna --role single --profile ben
    python -m cmn_frontend.users add dr-meier --role multi --profiles all --professional
    python -m cmn_frontend.users add parent --role multi --profiles maria,carl
    python -m cmn_frontend.users passwd anna
    python -m cmn_frontend.users professional dr-meier on   # or off
    python -m cmn_frontend.users remove anna

Patients and parents get their invite in the portal, from the clinicians assigned to them (process/Registration.md
3.3). Invite and reset links work once and for 7 days; the link is printed once and only its hash is stored. It starts
with CMN_PORTAL_URL, which the portal's container has (docker-compose.yml).

A professional (a clinician or researcher, multi users only; not a parent) also gets, through the
assistant, the services (organisations) a person's devices reached per hour and per 5-minute slot.

The password is asked for interactively (or read from stdin with --password-stdin); a new one has at least 10
characters. `add` asks before it replaces an existing login (--replace: without asking).
"""

from __future__ import annotations

import argparse
import getpass
import sys

from . import audit as audit_mod, invites as invites_mod, notify
from .auth import MIN_PASSWORD, ROLES, UserStore, check_new_password
from .jsonfile import UnreadableFile
from .profiles import ProfileStore
from .settings import load_settings


def _password(args) -> str:
    if args.password_stdin:
        pw = sys.stdin.readline().rstrip("\n")
    else:
        pw = getpass.getpass(f"Password (at least {MIN_PASSWORD} characters): ")
        if pw != getpass.getpass("Repeat: "):
            raise SystemExit("passwords differ")
    try:
        check_new_password(pw)
    except ValueError as e:
        raise SystemExit(str(e))
    return pw


def _print_link(kind: str, token: str, expires_at: str, who: str) -> None:
    base = notify.portal_url()
    link = invites_mod.invite_link(token, base)
    print(f"{kind} link for {who}, works once until {invites_mod.expiry_text(expires_at)} (Swiss time):")
    print(link)
    if not base:
        print("CMN_PORTAL_URL is not set: put the portal's address in front of the link "
              "(https://cmn-gateway.example.ts.net).", file=sys.stderr)


def _profile_list(value: str | None) -> list[str]:
    """`--profiles` of a multi user: `all` or `*` is every person (`*`), anything else the ids it lists. An empty value
    is an empty list, never everybody: only an explicit `all` or `*` gives all, so a missing value is refused."""
    if value is None:
        raise SystemExit("--profiles is needed for --role multi: comma-separated profile ids, all (every person) or "
                         "'' (nobody yet).")
    if value.strip() in ("all", "*"):
        return ["*"]
    return [x.strip() for x in value.split(",") if x.strip()]


def _replace_ok(args, existing) -> bool:
    """Whether `add` may replace the login `existing`: --replace, or a yes on the terminal."""
    if args.replace:
        return True
    what = f"{existing.username} exists ({existing.role}{', professional' if existing.professional else ''}: " \
           f"{','.join(existing.profiles) or 'no profiles'})"
    if args.password_stdin or not sys.stdin.isatty():
        raise SystemExit(f"{what}. Nothing changed; add --replace to replace it, password included.")
    answer = input(f"{what}. Replace it, password included? [y/N] ").strip().lower()
    return answer in ("y", "yes")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m cmn_frontend.users", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    a = sub.add_parser("add")
    a.add_argument("username")
    a.add_argument("--role", choices=ROLES, required=True)
    a.add_argument("--profile", help="profile id (single-profile user)")
    a.add_argument("--profiles", help="multi-profile user, required: comma-separated profile ids, 'all' (or '*') for "
                                      "every person, '' for nobody yet")
    a.add_argument("--password-stdin", action="store_true")
    a.add_argument("--professional", action="store_true", help="a clinician or researcher (multi only)")
    a.add_argument("--replace", action="store_true", help="replace an existing login without asking")
    i = sub.add_parser("invite", help="print a clinician invite link (patients and parents: in the portal)")
    i.add_argument("--role", choices=ROLES, required=True)
    i.add_argument("--professional", action="store_true")
    rs = sub.add_parser("reset", help="print a reset link for a login, e.g. a clinician who forgot their password")
    rs.add_argument("username")
    ac = sub.add_parser("access", help="a clinician sees all people (`*`) or only those assigned to them")
    ac.add_argument("username")
    ac.add_argument("access", choices=["assigned", "all"])
    pr = sub.add_parser("professional")
    pr.add_argument("username")
    pr.add_argument("state", choices=["on", "off"])
    p = sub.add_parser("passwd")
    p.add_argument("username")
    p.add_argument("--password-stdin", action="store_true")
    r = sub.add_parser("remove")
    r.add_argument("username")
    args = ap.parse_args(argv)

    s = load_settings()
    users = UserStore(s.home_dir)
    log = audit_mod.AuditLog(s.home_dir)
    by = audit_mod.COMMAND_LINE
    try:
        return _run(args, s, users, log, by)
    except UnreadableFile as e:
        print(e, file=sys.stderr)
        return 1


def _run(args, s, users: UserStore, log: audit_mod.AuditLog, by: str) -> int:
    if args.cmd == "list":
        for u in users.all():
            seen = ",".join(u.profiles)
            if u.professional and "*" not in u.profiles:
                seen = "assigned" + (f" + {seen}" if seen else "")
            print(f"{u.username:20} {u.role:7} {'professional' if u.professional else '':13} {seen}")
        return 0
    if args.cmd == "add":
        known = {p.id for p in ProfileStore(s).all()}
        if args.role == "single":
            ids = [args.profile] if args.profile else []
        else:
            ids = _profile_list(args.profiles)
        unknown = [i for i in ids if i != "*" and i not in known]
        if unknown:
            raise SystemExit(f"unknown profile(s): {', '.join(unknown)}; known: {', '.join(sorted(known))}")
        existing = users.get(args.username)
        if existing is not None and not _replace_ok(args, existing):
            print("nothing changed")
            return 1
        try:
            users.add(args.username, _password(args), args.role, ids, professional=args.professional)
        except ValueError as e:
            raise SystemExit(str(e))
        log.add("login_replaced" if existing else "login_added", by, username=args.username, role=args.role,
                profiles=ids, professional=args.professional)
        print(f"{'replaced' if existing else 'added'} {args.username} ({args.role}"
              f"{', professional' if args.professional else ''}: {','.join(ids) or 'no profiles'})")
        return 0
    if args.cmd == "invite":
        if args.role != "multi" or not args.professional:
            raise SystemExit("only clinician invites here: --role multi --professional. Patients and parents get "
                             "their invite in the portal, from the clinicians assigned to them.")
        inv, token, _ = invites_mod.InviteStore(s.home_dir).create("clinician", None, by)
        log.add("invite_created", by, invite=inv.id, kind=inv.kind)
        _print_link("clinician invite", token, inv.expires_at, "a new clinician (multi, professional, all people)")
        return 0
    if args.cmd == "reset":
        user = users.get(args.username)
        if user is None:
            raise SystemExit(f"no user {args.username}")
        inv, token, replaced = invites_mod.InviteStore(s.home_dir).create("reset", None, by, user.username)
        for old in replaced:
            log.add("invite_revoked", by, invite=old.id, kind=old.kind, profile=old.profile, username=old.username,
                    reason="replaced by a new link")
        log.add("invite_created", by, invite=inv.id, kind=inv.kind, username=user.username)
        _print_link("reset", token, inv.expires_at, user.username)
        return 0
    if args.cmd == "access":
        try:
            u = users.set_access(args.username, args.access)
        except ValueError as e:
            raise SystemExit(str(e))
        log.add("access_changed", by, username=u.username, access=args.access)
        if args.access == "all":
            print(f"{u.username}: sees every person (*)")
        else:
            print(f"{u.username}: sees the people assigned to them (profiles assign)"
                  + (f", and still the ones in their own list: {', '.join(u.profiles)}" if u.profiles else ""))
        return 0
    if args.cmd == "professional":
        try:
            u = users.set_professional(args.username, args.state == "on")
        except ValueError as e:
            raise SystemExit(str(e))
        log.add("professional_changed", by, username=u.username, professional=u.professional)
        print(f"{u.username}: professional {'on' if u.professional else 'off'}")
        return 0
    if args.cmd == "passwd":
        try:
            users.set_password(args.username, _password(args))
        except KeyError:
            raise SystemExit(f"no user {args.username}")
        log.add("password_reset", by, username=args.username)
        print("password changed")
        return 0
    if args.cmd == "remove":
        gone = users.remove(args.username)
        if gone:
            log.add("login_removed", by, username=args.username)
        print("removed" if gone else "no such user")
        assigned = [p.id for p in ProfileStore(s).all() if args.username in p.clinicians]
        if assigned:
            print(f"still assigned as clinician to: {', '.join(assigned)} "
                  f"(python -m cmn_frontend.profiles unassign <id> {args.username})")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
