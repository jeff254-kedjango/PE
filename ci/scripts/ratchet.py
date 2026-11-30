"""Static-analysis ratchet: existing findings are recorded, new ones fail.

    python3 ci/scripts/ratchet.py <eslint|bandit|ruff> <report.json> <baseline.json> <path-root> [--write]

The report is the tool's own JSON output. Findings are counted per (file, rule) — line numbers move
with every edit, so they are not part of the key. The check FAILS when any (file, rule) count is
higher than in the baseline, or appears for the first time; a parse failure always fails. Counts
that went DOWN are reported so the baseline can be tightened (`--write` regenerates it — review that
diff like code). The baseline is the documented debt: it never grows without a reviewed commit.
"""
from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path


def _rel(path: str, root: str) -> str:
    p = Path(path).resolve()
    try:
        return str(p.relative_to(Path(root).resolve()))
    except ValueError:
        return path


def _eslint(data, root):
    counts, fatal = Counter(), []
    for f in data:
        for m in f["messages"]:
            if m.get("fatal"):
                fatal.append(f"{_rel(f['filePath'], root)}:{m.get('line')}: {m['message']}")
                continue
            rule = m.get("ruleId") or ("unused-disable-directive" if "eslint-disable" in m["message"] else "eslint-core")
            counts[f"{_rel(f['filePath'], root)} :: {rule}"] += 1
    return counts, fatal


def _bandit(data, root):
    counts = Counter()
    # A document that is not bandit's report of a scanned tree (`{}`, a list, a scan of no file) has no finding
    # in it — and would otherwise read as "every recorded finding was fixed". Fatal, never a pass.
    if not isinstance(data, dict) or not isinstance(data.get("results"), list) or not isinstance(data.get("metrics"), dict) \
            or len(data["metrics"]) < 2:
        return counts, ["the report is not a bandit report of a scanned tree (no results list / no file metrics)"]
    for r in data.get("results", []):
        counts[f"{_rel(r['filename'], root)} :: {r['test_id']} ({r['issue_severity']}/{r['issue_confidence']})"] += 1
    # A file bandit cannot parse was not scanned at all. Counted (so a known-broken file can be
    # recorded in the baseline) — any NEW unparseable file fails like any other new finding.
    for e in data.get("errors", []):
        counts[f"{_rel(e.get('filename', '?'), root)} :: parse-error"] += 1
    return counts, []


def _ruff(data, root):
    counts, fatal = Counter(), []
    for r in data:
        code = r.get("code")
        if code is None:                               # a syntax error ruff could not parse past
            fatal.append(f"{_rel(r['filename'], root)}:{r['location']['row']}: {r['message']}")
            continue
        counts[f"{_rel(r['filename'], root)} :: {code}"] += 1
    return counts, fatal


ADAPTERS = {"eslint": _eslint, "bandit": _bandit, "ruff": _ruff}


def main() -> int:
    tool, report, baseline, root = sys.argv[1:5]
    write = "--write" in sys.argv[5:]
    counts, fatal = ADAPTERS[tool](json.loads(Path(report).read_text()), root)
    if write:
        Path(baseline).write_text(json.dumps(dict(sorted(counts.items())), indent=1) + "\n")
        print(f"{tool}: baseline written: {sum(counts.values())} findings in {len(counts)} (file, rule) pairs")
        return 1 if fatal else 0
    base = Counter(json.loads(Path(baseline).read_text())) if Path(baseline).exists() else Counter()
    worse = sorted((k, base.get(k, 0), n) for k, n in counts.items() if n > base.get(k, 0))
    better = sorted((k, b, counts.get(k, 0)) for k, b in base.items() if counts.get(k, 0) < b)
    print(f"{tool}: {sum(counts.values())} findings now, {sum(base.values())} in the baseline "
          f"({Path(baseline).name}); {len(worse)} (file, rule) pairs got worse, {len(better)} better")
    for line in fatal:
        print(f"  FATAL  {line}")
    for k, b, n in worse:
        print(f"  NEW    {k}: {b} -> {n}")
    for k, b, n in better:
        print(f"  fixed  {k}: {b} -> {n}   (tighten: rerun with --write)")
    return 1 if (worse or fatal) else 0


if __name__ == "__main__":
    sys.exit(main())
