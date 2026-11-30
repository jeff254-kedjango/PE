"""Suppression gate: what `# nosec` hides from the bandit ratchet, made visible and held still.

    python3 ci/scripts/nosec_gate.py <bandit.json> <bandit-ignore-nosec.json> <inventory.json> <repo-root> <report-dir>
                                     [--write-inventory]

ci/security.sh sast runs bandit twice: as the ratchet sees it, and with --ignore-nosec. The difference is every
finding a `# nosec` comment suppresses. A suppression is not a fix, and the ratchet (ci/baselines/bandit.json) cannot
see one — so new code could add findings without the gate noticing, by annotating them (M5.2 WS1: 39 such findings
entered between fe86151 and 616a882). This gate compares the suppressed findings with the recorded inventory
(ci/security/nosec-inventory.json: file, rule, count, disposition) and FAILS (exit 1) when

  * a (file, rule) pair suppresses MORE findings than the inventory records — a new suppression is added to the
    inventory by hand, with its disposition, in the change that introduces it (reviewable in the diff);
  * a HIGH-severity finding is suppressed in a pair the inventory does not mark `"high_severity_reviewed": true`;
  * a `# nosec` comment names no rule (`# nosec` alone silences every rule on its line);
  * a `# nosec` comment gives no reason — except in the files the inventory lists under `unexplained_legacy`, up to
    the count recorded there (suppressions that predate this gate; the number may only go down).

It REFUSES TO JUDGE (exit 2) when either scan is not a bandit report or the --ignore-nosec scan holds FEWER
findings than the normal one (the two scans were not of the same tree, or a scan is truncated).

The inventory is a record of what is suppressed and what was concluded about it. It is not the bandit baseline and
it accepts nothing on the owner's behalf: dispositions marked `inherited — not reviewed` are exactly that.
--write-inventory rewrites the counts from the scans and keeps existing dispositions; a new pair gets the
disposition TRIAGE, which this gate treats as not recorded.
"""
from __future__ import annotations

import collections
import json
import re
import sys
from pathlib import Path

NOSEC = re.compile(r"#\s*nosec\b(.*)")
RULES = re.compile(r"\s*:?\s*((?:B\d{3}[ ,]*)+)(.*)")
MIN_REASON = 8


class Unusable(Exception):
    pass


def load(path: Path) -> list[dict]:
    try:
        doc = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        raise Unusable(f"{path.name} cannot be read ({type(exc).__name__})") from None
    res = doc.get("results") if isinstance(doc, dict) else None
    if not isinstance(res, list) or not isinstance(doc.get("metrics"), dict) or len(doc["metrics"]) < 2:
        raise Unusable(f"{path.name} is not a bandit report of a scanned tree (no results / no file metrics)")
    for r in res:
        if not all(k in r for k in ("filename", "test_id", "line_number", "issue_severity")):
            raise Unusable(f"{path.name} holds a result without filename / test_id / line_number / issue_severity")
    return res


def rel(name: str) -> str:
    return name[2:] if name.startswith("./") else name


def suppressed(normal: list[dict], ignoring: list[dict]) -> list[dict]:
    visible = collections.Counter((rel(r["filename"]), r["test_id"], r["line_number"]) for r in normal)
    out = []
    for r in ignoring:
        k = (rel(r["filename"]), r["test_id"], r["line_number"])
        if visible[k] > 0:
            visible[k] -= 1
        else:
            out.append(r)
    if sum(visible.values()):
        raise Unusable("the normal scan holds findings the --ignore-nosec scan does not: the scans are of different trees")
    return out


def comments(root: Path, files) -> tuple[list, dict]:
    """(`# nosec` comments without a rule, {file: [lines whose comment has no reason]})."""
    bare, unexplained = [], collections.defaultdict(list)
    for f in sorted(files):
        try:
            lines = (root / f).read_text(errors="replace").splitlines()
        except OSError:
            continue
        for n, line in enumerate(lines, 1):
            m = NOSEC.search(line)
            if not m:
                continue
            ids = RULES.match(m.group(1))
            if not ids:
                bare.append((f, n))
            elif len(ids.group(2).strip(" :—-")) < MIN_REASON:
                unexplained[f].append(n)
    return bare, unexplained


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if len(args) != 5:
        print(__doc__)
        return 2
    normal_p, ignoring_p, inv_p, root, report_dir = Path(args[0]), Path(args[1]), Path(args[2]), Path(args[3]), Path(args[4])
    try:
        normal, ignoring = load(normal_p), load(ignoring_p)
        if len(ignoring) < len(normal):
            raise Unusable("the --ignore-nosec scan holds fewer findings than the normal scan")
        supp = suppressed(normal, ignoring)
        try:
            inv = json.loads(inv_p.read_text()) if inv_p.exists() else {"entries": [], "unexplained_legacy": {}}
            recorded = {}
            for e in inv["entries"]:
                key = (e["file"], e["rule"])
                if key in recorded:
                    raise Unusable(f"{inv_p.name}: {e['file']} {e['rule']} is recorded twice")
                recorded[key] = e
            legacy = dict(inv.get("unexplained_legacy") or {})
        except (ValueError, KeyError, TypeError) as exc:
            raise Unusable(f"{inv_p.name} is not a suppression inventory ({type(exc).__name__})") from None
    except Unusable as exc:
        print(f"suppression gate: CANNOT JUDGE — {exc}")
        return 2

    now = collections.Counter((rel(r["filename"]), r["test_id"]) for r in supp)
    high = collections.Counter((rel(r["filename"]), r["test_id"]) for r in supp if r["issue_severity"] == "HIGH")
    scanned = {rel(r["filename"]) for r in ignoring} | {f for f, _ in recorded} | set(legacy)
    bare, unexplained = comments(root, scanned)

    if "--write-inventory" in sys.argv:
        entries = [{"file": f, "rule": r, "count": n, **{k: v for k, v in recorded.get((f, r), {}).items()
                                                         if k not in ("file", "rule", "count")}} for (f, r), n in sorted(now.items())]
        for e in entries:
            e.setdefault("disposition", "TRIAGE")
        inv_p.write_text(json.dumps({**{k: v for k, v in inv.items() if k not in ("entries", "unexplained_legacy")},
                                     "unexplained_legacy": {f: len(v) for f, v in sorted(unexplained.items())},
                                     "entries": entries}, indent=1, ensure_ascii=False) + "\n")
        print(f"inventory written: {len(entries)} (file, rule) pairs, {sum(now.values())} suppressed findings "
              "(new pairs as TRIAGE — not recorded until a disposition is written)")
        return 0

    problems = []
    for key, n in sorted(now.items()):
        e = recorded.get(key)
        have = e["count"] if e and str(e.get("disposition", "")).strip() not in ("", "TRIAGE") else 0
        if n > have:
            problems.append(f"{key[0]}: {key[1]} suppressed {n}× — the inventory records {have}")
        if high[key] and not (e and e.get("high_severity_reviewed") is True):
            problems.append(f"{key[0]}: {key[1]} suppresses a HIGH-severity finding that the inventory does not mark as reviewed")
    for f, n in bare:
        problems.append(f"{f}:{n}: `# nosec` names no rule (write `# nosec B###: reason`)")
    for f, lines in sorted(unexplained.items()):
        if len(lines) > int(legacy.get(f, 0)):
            problems.append(f"{f}: {len(lines)} `# nosec` comment(s) without a reason (lines {', '.join(map(str, lines[:8]))}) — "
                            f"{legacy.get(f, 0)} recorded as legacy")
    fewer = [f"{f} {r}: {recorded[(f, r)]['count']} → {now.get((f, r), 0)}" for (f, r) in sorted(recorded)
             if now.get((f, r), 0) < recorded[(f, r)]["count"]]
    by_rule = collections.Counter(r["test_id"] for r in supp)
    report_dir.mkdir(parents=True, exist_ok=True)
    (report_dir / "bandit-suppressed.md").write_text("\n".join(
        ["| file | rule | suppressed | recorded | disposition |", "|---|---|---:|---:|---|"] +
        [f"| {f} | {r} | {n} | {recorded.get((f, r), {}).get('count', 0)} | {recorded.get((f, r), {}).get('disposition', 'NOT RECORDED')} |"
         for (f, r), n in sorted(now.items())]) + "\n")
    print(f"suppressions: {len(supp)} findings hidden by `# nosec` in {len(now)} (file, rule) pairs "
          f"{dict(sorted(by_rule.items()))}; {sum(e['count'] for e in recorded.values())} recorded; "
          f"{sum(len(v) for v in unexplained.values())} comment(s) without a reason ({sum(int(v) for v in legacy.values())} legacy); "
          f"{len(problems)} problem(s)")
    for p in problems:
        print(f"  FAIL  {p}")
    for line in fewer:
        print(f"  fewer {line} — lower the count in the inventory")
    print(f"full table: {report_dir / 'bandit-suppressed.md'}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
