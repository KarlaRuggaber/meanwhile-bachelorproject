"""How well does a model sort hostnames into categories? Without anybody labelling by hand.

    python -m cmn_frontend.site_eval show                       # the test hostnames; sends nothing
    python -m cmn_frontend.site_eval run --send --out r.json    # ask the model (costs money with Claude)
    ... --trackers hosts.txt                                    # plus a sample of a public ad-blocking list
    ... --repeat 2                                              # ask everything again: same answers?
    ... --provider local --model qwen3.5:4b                     # the same test with the local model

Where the right answers come from:

- **lists**: the thesis lists (metrics.common). The model does not see them, so it has to find again what
  somebody once wrote down ("hide and rediscover").
- **scripted**: the sites the simulated people use, with the category they were chosen for
  (traffic-runner/config/mixes.yaml).
- **trackers**: a public ad-blocking list, if given: everything in it should be ads_tracking.

The 146 hosts of the first two are the **development set**: the prompts and the corrections (sites.CORRECTIONS)
were changed after seeing the results on them (01.12.), so success has to be shown on other hosts.

Only public site names are sent, nothing from anybody's captures. These are mostly well-known sites, so
the result says little about small, local ones; for those there is no truth to test against. The limits
are set before the test (LIMITS) so that the result cannot move them.
"""

from __future__ import annotations

import argparse
import importlib
import json
import random
import re
import sys
from pathlib import Path
from typing import Any, Iterable

from . import orgs, site_classifier as sc, sites
from .settings import REPO_ROOT

MIXES = REPO_ROOT / "traffic-runner" / "config" / "mixes.yaml"
MIX_CATEGORY = {"messaging": "social", "social_passive": "social", "social_post": "social", "streaming": "streaming",
                "news": "news", "work": "work_study", "study": "work_study", "search": "search", "shopping": "shopping",
                "gaming": "games", "crisis_help": "help"}

# Go / no go, proposed before any run (01.12.2026): see process/AISiteCategories.md
LIMITS = {"precision": 0.90,          # of the answers given (not "unknown"), at least this share is right
          "help_recall": 0.80,        # of the help sites, at least this share is found
          "help_precision": 0.95,     # of the sites called help, at least this share is help
          "tracker_recall": 0.80,     # of the ad-blocking list, at least this share (when tested)
          "stability": 0.95}          # same answer when asked again (when tested)
# For new sites (--set, site_testset.py), agreed on 01.12.2026 before any model was asked: small and unknown
# sites are harder, and "unknown" is a valid answer.
LIMITS_NEW = {"precision": 0.85, "help_recall": 0.70, "help_precision": 0.95, "tracker_recall": 0.80, "stability": 0.95,
              "flag_recall": 0.80,        # of the sites that should have the flag
              "flag_elsewhere": 0.03}     # at most, of the sites that are neither health nor help
AT_MOST = frozenset({"flag_elsewhere"})


def truth_lists(common: Any) -> dict[str, set[str]]:
    """Host -> categories from the thesis lists, except domains that are no one kind of site (google.com
    stands for its office apps) and CDNs (cloudfront.net is in the streaming list)."""
    shared = set(getattr(common, "PRODUCTIVITY_SHARED_HOSTS", {}))
    out: dict[str, set[str]] = {}
    for name, cat in sites.LIST_CATEGORY.items():
        for dom in getattr(common, name, ()):
            if dom not in shared and dom not in orgs.INFRA_ORGS:
                out.setdefault(dom, set()).add(sites.CORRECTIONS.get(dom) or cat)
    return out


def truth_scripted(path: Path = MIXES) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    cat, inside = None, False
    for line in path.read_text(encoding="utf-8").splitlines():
        if re.match(r"^\S", line) and not line.startswith("#"):
            inside = line.startswith("categories:")
        if not inside:
            continue
        m = re.match(r"^  (\w+):\s*$", line)
        if m:
            cat = MIX_CATEGORY.get(m.group(1))
        h = re.match(r"^\s+- \{host: ([^,\s]+),", line)
        if h and cat:
            out.setdefault(h.group(1), set()).add(cat)
    return out


def truth_trackers(path: Path, n: int, seed: int = 0) -> dict[str, set[str]]:
    """A sample of an ad-blocking list (hosts file, plain domains or ||domain^ lines)."""
    hosts = set()
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = line.split("#", 1)[0].strip()
        m = re.match(r"^(?:(?:0\.0\.0\.0|127\.0\.0\.1)\s+)?(?:\|\|)?([A-Za-z0-9.-]+\.[A-Za-z]{2,})\^?$", line)
        c = sites.clean_host(m.group(1)) if m else None
        if c:
            hosts.add(c)
    pool = sorted(hosts)
    return {h: {"ads_tracking"} for h in random.Random(seed).sample(pool, min(n, len(pool)))}


def test_set(common: Any, trackers: Path | None = None, n_trackers: int = 100,
             mixes: Path = MIXES) -> tuple[dict[str, str], dict[str, str], dict[str, set[str]]]:
    """(host -> right category, host -> where it comes from, hosts with several right categories). A host
    with two different answers in the sources (or in two of them) has no one right answer: left out."""
    sources = [("lists", truth_lists(common)), ("scripted", truth_scripted(mixes) if mixes.exists() else {}),
               ("trackers", truth_trackers(trackers, n_trackers) if trackers else {})]
    cats: dict[str, set[str]] = {}
    origin: dict[str, str] = {}
    for name, t in sources:
        for h, c in t.items():
            cats.setdefault(h, set()).update(c)
            origin.setdefault(h, name)
    truth = {h: next(iter(c)) for h, c in cats.items() if len(c) == 1}
    return truth, {h: origin[h] for h in truth}, {h: c for h, c in cats.items() if len(c) > 1}


def read_set(path: Path) -> tuple[dict[str, str], dict[str, str], dict[str, bool]]:
    """A test set file (host, category, flag yes/no, source): truth, origin, hosts that should have the flag."""
    import csv
    truth, origin, flags = {}, {}, {}
    with open(path, encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f, delimiter="\t"):
            if r["category"] not in sites.CATEGORIES or r["flag"] not in ("yes", "no") or r["host"] in truth:
                raise ValueError(f"{path}: bad or double entry {r['host']}")
            truth[r["host"]], origin[r["host"]], flags[r["host"]] = r["category"], r["source"], r["flag"] == "yes"
    return truth, origin, flags


def _ratio(a: int, b: int) -> float | None:
    return round(a / b, 3) if b else None


def score(truth: dict[str, str], answers: dict[str, dict[str, Any]],
          origin: dict[str, str] | None = None, flags: dict[str, bool] | None = None) -> dict[str, Any]:
    """Precision is over the answers that are not "unknown", recall over all test hosts: a host that was
    not answered counts as missed, so leaving hosts out cannot improve the result."""
    got = {h: (answers.get(h) or {}).get("category", sites.UNKNOWN) for h in truth}
    given = [h for h in truth if got[h] != sites.UNKNOWN]
    right = [h for h in given if got[h] == truth[h]]
    per = {}
    for c in sorted(set(truth.values()) | set(got.values()) - {sites.UNKNOWN}):
        t, g = [h for h in truth if truth[h] == c], [h for h in truth if got[h] == c]
        both = sum(1 for h in t if got[h] == c)
        per[c] = {"n": len(t), "precision": _ratio(both, len(g)), "recall": _ratio(both, len(t))}
    flagged = {h for h in truth if (answers.get(h) or {}).get("may_concern")}
    should = {h for h in truth if (flags.get(h) if flags is not None else h in sites.CORRECTIONS)}
    elsewhere = [h for h in truth if truth[h] not in ("health", "help")]
    second = [h for h in given if got[h] != truth[h] and (answers[h].get("also") == truth[h])]
    out = {"n": len(truth), "answered": len(given), "right": len(right), "unknown": len(truth) - len(given),
           "no_answer": sum(1 for h in truth if h not in answers),
           "right_as_second_kind": len(second),
           "flags": {"expected": len(should), "found": len(flagged & should), "others": sorted(flagged - should),
                     "recall": _ratio(len(flagged & should), len(should)),
                     "elsewhere": _ratio(len(flagged & set(elsewhere)), len(elsewhere))},
           "precision": _ratio(len(right), len(given)), "recall": _ratio(len(right), len(truth)), "per_category": per,
           "wrong": sorted((h, truth[h], got[h]) for h in given if got[h] != truth[h]),
           "missed_help": sorted(h for h in truth if truth[h] == "help" and got[h] != "help")}
    if origin:
        out["by_source"] = {s: score({h: c for h, c in truth.items() if origin[h] == s}, answers, flags=flags)
                            for s in sorted(set(origin.values()))}
    return out


def stability(first: dict[str, dict[str, Any]], again: dict[str, dict[str, Any]]) -> float | None:
    both = [h for h in first if h in again]
    same = [h for h in both if all(first[h].get(k) == again[h].get(k) for k in ("category", "may_concern"))]
    return _ratio(len(same), len(both))


def verdict(result: dict[str, Any], limits: dict[str, float] = LIMITS) -> dict[str, tuple[float | None, float, bool | None]]:
    """Per limit: (value, limit, reached); None when it was not tested."""
    per = result["per_category"]
    values = {"precision": result["precision"], "help_recall": per.get("help", {}).get("recall"),
              "help_precision": per.get("help", {}).get("precision"),
              "tracker_recall": per.get("ads_tracking", {}).get("recall"),
              "stability": result.get("stability"), "flag_recall": result["flags"]["recall"],
              "flag_elsewhere": result["flags"]["elsewhere"]}
    return {k: (values[k], lim, None if values[k] is None else (values[k] <= lim if k in AT_MOST else values[k] >= lim))
            for k, lim in limits.items()}


def report(result: dict[str, Any], limits: dict[str, float] = LIMITS, names: bool = True) -> str:
    """names=False: numbers only (a host of a new set can carry a person's name)."""
    lines = [f"{result['n']} test hosts: {result['right']} right, {len(result['wrong'])} wrong, {result['unknown']} unknown "
             f"({result['no_answer']} of them without any answer)",
             f"{'category':14} {'n':>4} {'precision':>10} {'recall':>7}"]
    f = lambda v: "-" if v is None else f"{v:.2f}"          # noqa: E731
    lines += [f"{c:14} {x['n']:>4} {f(x['precision']):>10} {f(x['recall']):>7}" for c, x in result["per_category"].items()]
    lines += [f"{s}: {r['right']} of {r['n']} right, {len(r['wrong'])} wrong, {r['unknown']} unknown"
              for s, r in result.get("by_source", {}).items()]
    lines += [f"limit {k}: {f(v)} (at {'most' if k in AT_MOST else 'least'} {lim}) "
              f"{'not tested' if ok is None else 'reached' if ok else 'NOT reached'}"
              for k, (v, lim, ok) in verdict(result, limits).items()]
    fl = result["flags"]
    lines.append(f"second kind would be right for {result['right_as_second_kind']} of the wrong ones (not counted as right)")
    lines.append(f"flag: {fl['found']} of {fl['expected']} expected, and on {len(fl['others'])} other hosts"
                 + (": " + ", ".join(fl["others"]) if fl["others"] and names else ""))
    if not names:
        kinds: dict[tuple[str, str], int] = {}
        for _, t, g in result["wrong"]:
            kinds[(t, g)] = kinds.get((t, g), 0) + 1
        lines.append("wrong (expected / answered): " + ", ".join(f"{t} / {g} {n}" for (t, g), n in
                                                                sorted(kinds.items(), key=lambda x: -x[1])))
        return "\n".join(lines)
    if result["wrong"]:
        lines.append("wrong (host, expected, answered): " + "; ".join(f"{h}: {t} / {g}" for h, t, g in result["wrong"]))
    if result["missed_help"]:
        lines.append("help sites not found: " + ", ".join(result["missed_help"]))
    return "\n".join(lines)


def main(argv: Iterable[str] | None = None, client: Any = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m cmn_frontend.site_eval", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["show", "run"])
    ap.add_argument("--send", action="store_true", help="really ask the model (without it nothing is sent)")
    ap.add_argument("--provider")
    ap.add_argument("--model")
    ap.add_argument("--trackers", type=Path, help="a public ad-blocking list (local file)")
    ap.add_argument("--n-trackers", type=int, default=100)
    ap.add_argument("--repeat", type=int, default=1, choices=[1, 2])
    ap.add_argument("--set", type=Path, help="a file of new sites (site_testset.py) instead of the development set")
    ap.add_argument("--out", type=Path, help="write answers and scores to this JSON file")
    args = ap.parse_args(list(argv) if argv is not None else None)

    from . import daily
    from .settings import load_settings
    s = load_settings()
    daily.load_metric_code(s.app_dir)
    flags: dict[str, bool] | None = None
    if args.set:
        truth, origin, flags = read_set(args.set)
        ambiguous, limits = {}, LIMITS_NEW
    else:
        truth, origin, ambiguous = test_set(importlib.import_module("metrics.common"), args.trackers, args.n_trackers)
        limits = LIMITS
    cfg = sc.model_config(s.home_dir, args.provider, args.model)
    est = sc.estimate(sorted(truth), cfg["model"])
    usd = "" if est["usd"] is None or cfg["provider"] == "local" else f", at least ${est['usd'] * args.repeat:.2f}"
    print(f"{len(truth)} test hosts ({len(ambiguous)} with several right answers left out), "
          f"{est['requests'] * args.repeat} requests to {cfg['model']} ({cfg['provider']}){usd}", file=sys.stderr)
    if args.cmd == "show" or not args.send:
        for h in sorted(truth):
            print(f"{h}\t{truth[h]}\t{origin[h]}")
        if args.cmd == "run":
            print("nothing sent: add --send to ask the model", file=sys.stderr)
        return 0
    usage: dict[str, Any] = {}
    ask = sc.model_ask(cfg, client, usage)
    log = lambda m: print(m, file=sys.stderr)                # noqa: E731
    answers = sc.classify(truth, ask, seed=1, log=log)
    result = score(truth, answers, origin, flags)
    again = sc.classify(truth, ask, seed=2, log=log) if args.repeat == 2 else {}
    if again:
        result["stability"] = stability(answers, again)
    spent = sc.cost(cfg["model"], usage.get("input_tokens", 0), usage.get("output_tokens", 0))
    print(report(result, limits, names=not args.set))
    print(f"model {usage.get('model') or cfg['model']} ({cfg['provider']}), prompt {sc.PROMPT_VERSION}, "
          f"{usage.get('input_tokens', 0)} + {usage.get('output_tokens', 0)} tokens"
          + (f", ${spent:.2f}" if spent is not None and cfg["provider"] != "local" else ""))
    if args.out:
        args.out.write_text(json.dumps({"model": usage.get("model") or cfg["model"], "provider": cfg["provider"],
                                        "prompt": sc.PROMPT_VERSION, "usage": usage, "limits": limits, "truth": truth,
                                        "origin": origin, "answers": answers, "again": again, "result": result}, indent=1))
    return 0 if all(ok is not False for _, _, ok in verdict(result, limits).values()) else 2


if __name__ == "__main__":
    sys.exit(main())
