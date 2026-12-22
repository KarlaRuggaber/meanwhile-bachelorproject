"""Records the real assistant's answers for the demo portal (process/DemoPortal.md, section 5).

Runs the real API on the same clean environment as snapshot.py, with the assistant turned on, and asks what the
demo replays:
- the suggested questions of each role, with the Overview's focus;
- "Why is this criterion present or absent?" once per criterion C1–C9, with the focus the Details tab sends;
- the "Explain" question of every flag in the clinician view, with its focus (`flag <id>`);
- "Shorter" and "More detail" after the first suggested question of each role, sent as the panel sends them.
Each answer is saved with its sources record to frontend/demo/recordings/<login>.json, which is committed so it
can be read before it ships; snapshot.py copies it into the demo data.

With --provider anthropic (the default) this calls Claude with our key (ANTHROPIC_API_KEY, else the key saved in the
portal's assistant settings) and costs money. With --provider local it asks the local model instead (Qwen on
a MacBook over Tailscale, frontend/deploy/local-llm.md), sent the way the gateway portal sends it. Run with
--limit first, and --list to see the questions without calling anything.

    frontend/backend/.venv/bin/python frontend/demo/record_assistant.py --list
    frontend/backend/.venv/bin/python frontend/demo/record_assistant.py --limit 10
    frontend/backend/.venv/bin/python frontend/demo/record_assistant.py --provider local --limit 10
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Iterator

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import snapshot  # noqa: E402  (also puts the backend on sys.path)

from cmn_frontend import assistant  # noqa: E402
from cmn_frontend.api import create_app  # noqa: E402

OUT = HERE / "recordings"
RECORD_SEP = "\x1e"
# The panel's suggested questions and follow-up controls (web/src/components/Assistant.tsx; tests/test_demo.py
# checks they are still the same).
SUGGEST_CLINICIAN = ["What drives the recent likelihoods?", "Recent period vs. baseline?",
                     "Why is this criterion present or absent?"]
SUGGEST_PERSON = ["What does this page show?", "Which days stood out?", "How is “usual” worked out?"]
CRITERION_QUESTION = SUGGEST_CLINICIAN[2]
FOLLOW_UPS = ["Shorter", "More detail"]
CRITERIA = [f"C{i}" for i in range(1, 10)]
# v3 sends Claude's errors inside the 200 stream as text (llm.py _claude_stream), also after part of an answer:
# such an answer is retried, then left out, never saved.
FAILED_RE = re.compile(r"\(The (assistant (is busy|failed|is not set up|could not (reach|answer))|answer was cut off)")
NOT_SET_UP = "(The assistant is not set up"
TRIES = 3
RETRY_WAIT_S = 60          # a rate limit: v3 says "try again in a minute"
LOCAL_URL = "http://100.64.0.10:11434/v1"      # a MacBook in the tailnet (local-llm.md §5)
LOCAL_MODEL = "qwen4:35b-a3b"                    # local-llm.md §1
LOCAL_EXTRA_BODY = '{"reasoning_effort": "none", "keep_alive": "2m"}'   # as deploy/docker-compose.yml
LOCAL_EXTRA_BODY_THINKING = '{"keep_alive": "2m"}'   # --thinking: the model's own default (Qwen thinks)


def typical_wording(s: str) -> str:
    """web/src/lib/observed.ts typicalWording"""
    return (s.replace("than healthy people usually do", "than is typical").replace("than healthy people", "than typical")
            .replace("healthy people", "the typical range").replace("healthy reference", "typical range")
            .replace("Healthy reference", "typical range"))


def explain_question(flag: dict[str, Any]) -> str:
    """web/src/components/Overview.tsx explainQuestion"""
    title = typical_wording(flag.get("title", ""))
    if flag.get("sensitive"):
        return (f'Explain the flag "{title}": on which days, how many visits and at what times, which sites, and what '
                "else could explain it (routine, away periods, notes)?")
    basis = "compared with the typical range" if flag.get("basis") == "reference" else "compared with the usual weeks"
    return (f'Explain the flag "{title}" ({basis}): which days and values led to it, against which range, and what '
            "else could explain it (routine, away periods, notes)?")


def questions(login: str, role: str, pid: str, tl: dict[str, Any], cfg: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """What to ask for one login and profile, in the order the cost check should see them."""
    multi = role == "multi"
    overview = "overview" if multi else None
    for q in (SUGGEST_CLINICIAN if multi else SUGGEST_PERSON):
        yield {"kind": "starter", "question": q, "focus": overview}
    if multi:
        for c in CRITERIA:
            yield {"kind": "criterion", "question": CRITERION_QUESTION, "criterion": c,
                   "focus": f"{c} {cfg['criterion_names'][c]}"}
        for f in (tl.get("observed") or {}).get("flags", []):
            yield {"kind": "flag", "question": explain_question(f), "flag": f["id"], "focus": f"flag {f['id']}"}
    first = (SUGGEST_CLINICIAN if multi else SUGGEST_PERSON)[0]
    for word in FOLLOW_UPS:
        yield {"kind": "followup", "question": word, "previous": first, "focus": overview}


def selector(login: str, q: dict[str, Any]) -> str:
    """How --only names a question: login:profile:kind:key, the key being the criterion, the flag id or the
    question (e.g. demo-clinician:carl:criterion:C4, maria:maria:starter:What does this page show?)."""
    key = q.get("criterion") or q.get("flag") or q["question"]
    return f"{login}:{q['profile']}:{q['kind']}:{key}"


def chosen(only: list[str], login: str, qs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The questions --only names, plus the follow-ups of a first answer it names: they rewrite that answer, and
    asking them needs it with its signature, which only an answer recorded in this run has."""
    if not only:
        return qs
    picked = [q for q in qs if selector(login, q) in only]
    for q in picked:
        if q["kind"] == "followup" and not any(p["kind"] == "starter" and p["question"] == q["previous"]
                                                and p["profile"] == q["profile"] for p in picked):
            raise SystemExit(f"--only {selector(login, q)}: name its first answer too, the follow-up rewrites it")
    firsts = {(q["profile"], q["question"]) for q in picked if q["kind"] == "starter"}
    return [q for q in qs if q in picked or (q["kind"] == "followup" and (q["profile"], q["previous"]) in firsts)]


def ask(client: Any, pid: str, messages: list[dict[str, Any]], focus: str | None) -> tuple[str, dict[str, Any] | None]:
    r = client.post(f"/api/profiles/{pid}/assistant", json={"messages": messages, "focus": focus})
    if r.status_code != 200:
        raise SystemExit(f"{pid}: {r.status_code} {r.text[:300]}")
    text, _, record = r.text.partition(RECORD_SEP)
    try:
        sources = json.loads(record) if record else None
    except ValueError:
        sources = None
    return text, sources


def ask_until_ok(client: Any, pid: str, messages: list[dict[str, Any]], focus: str | None, *,
                 tries: int = TRIES, wait_s: float = RETRY_WAIT_S, sleep: Callable[[float], None] = time.sleep,
                 log: Callable[[str], None] = print) -> tuple[str, dict[str, Any] | None] | None:
    """The answer, or None when every try came back with v3's error text (busy, failed, cut off, refused)."""
    for attempt in range(1, tries + 1):
        text, sources = ask(client, pid, messages, focus)
        failed = FAILED_RE.search(text)
        if not failed:
            return text, sources
        if NOT_SET_UP in text:
            raise SystemExit(f"{pid}: {text.strip()}")
        log(f"    try {attempt}/{tries}: {failed.group(0)}…")
        if attempt < tries:
            sleep(wait_s * attempt)
    return None


def saved_sources(sources: dict[str, Any] | None) -> dict[str, Any] | None:
    """The sources record as the demo keeps it: a copy without the signature (the demo has no server to check it;
    the signed original is still needed for the follow-ups)."""
    return {k: v for k, v in sources.items() if k != "sig"} if sources else None


def followup_messages(previous: str, first: tuple[str, dict[str, Any] | None], word: str) -> list[dict[str, Any]]:
    """A follow-up as the panel sends it: the question, the signed answer, then the word."""
    text, sources = first
    turn: dict[str, Any] = {"role": "assistant", "content": text}
    if sources and sources.get("sig"):
        turn["sig"] = sources["sig"]
    return [{"role": "user", "content": previous}, turn, {"role": "user", "content": word}]


def key_of(a: dict[str, Any]) -> tuple[Any, ...]:
    return a["profile"], a["kind"], a["question"], a.get("criterion"), a.get("flag"), a.get("previous")


def merge(old: list[dict[str, Any]], new: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """New answers replace older ones to the same question; older answers to questions not answered now stay."""
    return list(({key_of(a): a for a in old} | {key_of(a): a for a in new}).values())


def still_left_out(left_out: list[dict[str, Any]], answers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The questions taken out by hand after checking ("left_out", with why), minus those answered again now:
    a new answer has to be checked again before it ships."""
    answered = {key_of(a) for a in answers}
    return [q for q in left_out if key_of(q) not in answered]


def save(path: Path, answers: list[dict[str, Any]], meta: dict[str, Any]) -> None:
    """Write the login's file: older answers to other questions stay when they were recorded on the same data
    (meta["data"]), else they are dropped; so do the questions left out by hand that are answered again now."""
    saved = json.loads(path.read_text()) if path.exists() else {}
    same = saved.get("data") == meta["data"]
    old, left = (saved.get("answers", []), saved.get("left_out", [])) if same else ([], [])
    if saved.get("answers") and not same:
        print(f"{path.name}: older answers were recorded on other data and are dropped", flush=True)
    body = {**meta, "answers": merge(old, answers)}
    if still_left_out(left, answers):
        body["left_out"] = still_left_out(left, answers)
    path.write_text(json.dumps(body, indent=1, ensure_ascii=False) + "\n")


def api_key() -> str:
    key = os.environ.get("ANTHROPIC_API_KEY", "")
    if key:
        return key
    saved = Path("~/cmn-data/frontend/assistant.json").expanduser()
    try:
        return (json.loads(saved.read_text()).get("api_keys") or {}).get("anthropic", "") or ""
    except (OSError, ValueError):
        return ""


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", type=Path, default=Path("~/cmn-data").expanduser())
    ap.add_argument("--last-day", default=snapshot.LAST_DAY, help="last day the API sees, as in snapshot.py")
    ap.add_argument("--provider", choices=["anthropic", "local"], default="anthropic")
    ap.add_argument("--model", help="default: the portal's Claude model, or " + LOCAL_MODEL + " for local")
    ap.add_argument("--local-url", default=LOCAL_URL)
    ap.add_argument("--thinking", action="store_true", help="local: let the model think first (slower)")
    ap.add_argument("--only", action="append", default=[], metavar="LOGIN:PROFILE:KIND:KEY",
                    help="ask only this question (repeat it); see --list for the names. Other answers are kept")
    ap.add_argument("--limit", type=int, default=0, help="stop after this many answers (0: all)")
    ap.add_argument("--list", action="store_true", help="only list the questions, call nothing")
    args = ap.parse_args(argv)
    local = args.provider == "local"
    args.model = args.model or (LOCAL_MODEL if local else assistant.PROVIDERS["anthropic"]["default_model"])

    key = "" if args.list or local else api_key()
    if not args.list and not local and not key:
        raise SystemExit("no Claude key: set ANTHROPIC_API_KEY or save one under Settings → Assistant")
    snapshot.clean_environment()
    if not args.list:
        os.environ.update({"CMN_ASSISTANT": "1", "CMN_ASSISTANT_PROVIDER": args.provider,
                           "CMN_ASSISTANT_MODEL": args.model})
        if local:     # no Claude fallback: the clean environment has no key and no CMN_ASSISTANT_FALLBACK
            os.environ.update({"CMN_LOCAL_URL": args.local_url,
                               "CMN_LOCAL_EXTRA_BODY": LOCAL_EXTRA_BODY_THINKING if args.thinking else LOCAL_EXTRA_BODY})
        else:
            os.environ["ANTHROPIC_API_KEY"] = key
        print(f"asking {args.provider} / {args.model}" + (f" at {args.local_url}" if local else "")
              + (", thinking" if local and args.thinking else ""), flush=True)
    seed = json.loads(snapshot.SEED.read_text())
    done = 0
    skipped: list[str] = []
    known: set[str] = set()
    OUT.mkdir(exist_ok=True)
    meta: dict[str, Any] = {"provider": args.provider, "model": args.model, "thinking": bool(local and args.thinking)}
    with tempfile.TemporaryDirectory(prefix="cmn-demo-rec-") as tmp:
        settings = snapshot.build_settings(args.data.expanduser(), Path(tmp), args.last_day)
        passwords = snapshot.add_logins(settings, seed)
        app = create_app(settings)
        clients = {name: snapshot.login(app, name, pw) for name, pw in passwords.items()}
        snapshot.save_seed(clients["demo-clinician"], seed)
        meta["data"] = snapshot.add_timelines(snapshot.data_fingerprint(settings), clients["demo-clinician"])
        for name, client in clients.items():
            role = seed["logins"][name]["role"]
            cfg = snapshot.check(client.get("/api/config"), "config")
            answers: list[dict[str, Any]] = []
            first: dict[str, tuple[str, dict[str, Any] | None]] = {}
            for pid in seed["logins"][name]["profiles"]:
                tl = snapshot.check(client.get(f"/api/profiles/{pid}"), f"{name} timeline {pid}")
                qs = [{"profile": pid, **q} for q in questions(name, role, pid, tl, cfg)]
                known |= {selector(name, q) for q in qs}
                for q in chosen(args.only, name, qs):
                    if args.list:
                        print(selector(name, q) if q["kind"] != "flag" else f"{selector(name, q)}  ({q['question'][:50]}…)")
                        continue
                    q = {k: v for k, v in q.items() if k != "profile"}
                    if args.limit and done >= args.limit:
                        break
                    label = f"{name} {pid} {q['kind']} {q.get('criterion') or q.get('flag') or ''}"
                    if q["kind"] == "followup":
                        if pid not in first:        # the first answer failed: nothing to follow up on
                            skipped.append(label)
                            continue
                        messages = followup_messages(q["previous"], first[pid], q["question"])
                    else:
                        messages = [{"role": "user", "content": q["question"]}]
                    got = ask_until_ok(client, pid, messages, q["focus"])
                    if got is None:
                        skipped.append(label)
                        continue
                    text, sources = got
                    if q["kind"] == "starter" and q["question"] == (SUGGEST_CLINICIAN if role == "multi" else SUGGEST_PERSON)[0]:
                        first[pid] = (text, sources)
                    answers.append({"profile": pid, **{k: v for k, v in q.items() if k != "focus"},
                                    "text": text, "sources": saved_sources(sources)})
                    save(OUT / f"{name}.json", answers, meta)     # after every answer, so it can be read at once
                    done += 1
                    print(f"{done:3} {label}", flush=True)
    unknown = [o for o in args.only if o not in known]
    if unknown:     # after the run, so a typo costs no answers already recorded; --list shows the names
        raise SystemExit("--only names no question: " + ", ".join(unknown))
    if args.list:
        return 0
    print(f"{done} answers recorded in {OUT}; read them before the demo ships (section 7)")
    if skipped:
        print(f"{len(skipped)} left out after {TRIES} tries (older answers to them are kept); run again later:")
        print("\n".join(f"  {s}" for s in skipped))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
