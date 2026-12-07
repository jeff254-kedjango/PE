"""Suppression audit (`sast-nosec-audit`): what `# nosec` hides from the bandit ratchet, made visible and held still.

    python3 ci/scripts/nosec_gate.py <bandit.json> <bandit-ignore-nosec.json> <inventory.json> <repo-root> <report-dir>
                                     [--write-inventory]
    <python with bandit> ci/scripts/nosec_gate.py --check-rules | --write-rules      (ci/security/bandit-rules.json)

ci/security.sh sast runs bandit twice: as the ratchet sees it, and with --ignore-nosec. The difference is every
finding a `# nosec` comment suppresses. A suppression is not a fix, and the ratchet (ci/baselines/bandit.json) cannot
see one — so new code could add findings without the gate noticing, by annotating them. This audit compares the
suppressed findings with the recorded inventory (ci/security/nosec-inventory.json: file, rule, count, disposition) and
FAILS (exit 1) when

  * a (file, rule) pair suppresses MORE findings than the inventory records — a new suppression is added to the
    inventory by hand, with its disposition, in the change that introduces it (reviewable in the diff);
  * a pair's disposition is not a recorded review: it must read `REVIEWED: <what was concluded>` (case-sensitive,
    a non-empty conclusion). TRIAGE, INHERITED, an empty value, anything else is an UNTRIAGED suppression and fails —
    a suppression nobody has looked at is not accepted because it is old;
  * a HIGH-severity finding is suppressed in a pair the inventory does not mark `"high_severity_reviewed": true`;
  * a `# nosec` comment — in ANY file the scan read, whether or not it suppresses something today — is not written in
    the one accepted form

        # nosec B608  # why this finding is a false positive here
        # nosec B603, B607  # one reason for both

    (see COMMENT GRAMMAR below): no rule named (`# nosec` alone silences every rule on its line), an id that is not a
    rule of the pinned bandit (bandit then silences EVERY rule on the line), a rule NAME instead of an id, any text
    between the id list and the second `#`, no reason or a reason too short to mean anything;
  * a finding is suppressed although no comment of its file names its rule.

COMMENT GRAMMAR — why the second `#` is mandatory. bandit (1.9.4, core/manager.py) takes everything after `nosec` up to
the next `#` as its list of tests and tries EVERY WORD of it as a rule id or a rule NAME. Verified with the installed
scanner (ci/tests/test_nosec_bandit_integration.py; M8 hardening completion, 2026-12-07):

    # nosec B608: h is md5 of the seed        suppresses B608 AND B303 — `md5` is a bandit test name
    # nosec B608: a pickle of our own blob    suppresses B608 AND B301 — so are pickle, eval, random, marshal, …
    # nosec B999  # …   /   # nosec b608  # … suppresses EVERYTHING on the line (no word is a known rule: blanket)
    # nosec B608  # h is md5 of the seed      suppresses B608 only — the `#` ends the list; the reason is never parsed

So the former `# nosec B###: reason` form let the wording of a reason silently widen a suppression. This gate accepts
only the delimited form, checks every id against the rules of the pinned bandit (ci/security/bandit-rules.json), and
recomputes — with bandit's own two patterns, held in that file and compared with the installed bandit by --check-rules
in ci/security.sh — the set of rules each comment suppresses: it must equal the ids the comment names.

It REFUSES TO JUDGE (exit 2) when either scan is not a bandit report or the --ignore-nosec scan holds FEWER
findings than the normal one (the two scans were not of the same tree, or a scan is truncated).

The inventory is the record of what is suppressed and what a source-level review concluded about it; the
finding-by-finding record of that review is ci/security/bandit-closure-ledger.json. --write-inventory rewrites the
counts from the scans and keeps existing dispositions; a new pair gets the disposition TRIAGE, which fails.
"""
from __future__ import annotations

import collections
import json
import re
import sys
from pathlib import Path

RULES_FILE = Path(__file__).resolve().parents[1] / "security" / "bandit-rules.json"
# The one accepted form: `# nosec B608  # reason` / `# nosec B603, B607  # reason` (ids separated by a comma).
STRICT = re.compile(r"# nosec (B\d{3}(?:, B\d{3})*) +# ?(\S.*)")
MIN_REASON = 8           # characters, of which …
MIN_REASON_LETTERS = 6   # … letters: a reason is words, not punctuation or another id list


REVIEWED = re.compile(r"REVIEWED: \S.*", re.DOTALL)


def reviewed(disposition) -> bool:
    """Whether an inventory disposition records a review: `REVIEWED: <conclusion>` — nothing else does."""
    return isinstance(disposition, str) and REVIEWED.fullmatch(disposition) is not None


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


class Rules:
    """The pinned bandit's rule ids, rule names and its two comment patterns (ci/security/bandit-rules.json)."""

    def __init__(self, path: Path = RULES_FILE):
        try:
            doc = json.loads(path.read_text())
            self.version = doc["bandit_version"]
            self.ids = frozenset(doc["ids"])
            self.names = dict(doc["names"])
            self.comment = re.compile(doc["nosec_comment_pattern"])
            self.tests = re.compile(doc["nosec_tests_pattern"], re.IGNORECASE)
        except (OSError, ValueError, KeyError, TypeError, re.error) as exc:
            raise Unusable(f"{path.name} is not the pinned bandit's rule list ({type(exc).__name__})") from None
        if not self.ids or not all(isinstance(i, str) and re.fullmatch(r"B\d{3}", i) for i in self.ids):
            raise Unusable(f"{path.name} holds no rule ids")

    def effective(self, comment: str):
        """What bandit does with a comment token: None (not a suppression), an empty set (EVERY rule on the line) or
        the set of rule ids it silences — core/manager.py `_parse_nosec_comment`, reproduced."""
        m = self.comment.search(comment)
        if not m:
            return None
        out = set()
        for t in self.tests.finditer(m.group("tests") or ""):
            word = t.group(1)
            if word in self.ids:
                out.add(word)
            elif word in self.names:
                out.add(self.names[word])
        return out


def installed_rules() -> dict:
    """The rule list of the bandit importable by THIS interpreter (the tools venv in ci/security.sh)."""
    import bandit
    from bandit.core import extension_loader, manager
    ext = extension_loader.MANAGER
    names = {n: p.plugin._test_id for n, p in ext.plugins_by_name.items()}
    names.update({n: b["id"] for n, b in ext.blacklist_by_name.items()})
    return {"bandit_version": bandit.__version__,
            "ids": sorted(set(ext.plugins_by_id) | set(ext.blacklist_by_id) | set(ext.builtin)),
            "names": dict(sorted(names.items())),
            "nosec_comment_pattern": manager.NOSEC_COMMENT.pattern,
            "nosec_tests_pattern": manager.NOSEC_COMMENT_TESTS.pattern}


def rules_command(flag: str) -> int:
    try:
        have = installed_rules()
    except Exception as exc:  # noqa: BLE001 — no bandit, or a bandit whose internals moved: the grammar is unverified
        print(f"suppression gate: CANNOT JUDGE — bandit's rules cannot be read from this interpreter ({type(exc).__name__}: {exc})")
        return 2
    if flag == "--write-rules":
        about = ("The rule ids, rule names and `# nosec` comment patterns of the pinned bandit, read from the installed package by "
                 "`<tools venv python> ci/scripts/nosec_gate.py --write-rules`. nosec_gate.py judges every suppression comment "
                 "against them without importing bandit; ci/security.sh sast (step sast-nosec-grammar) fails when the installed "
                 "bandit differs — a bandit upgrade must re-verify the comment grammar (ci/tests/test_nosec_bandit_integration.py) "
                 "before this file is rewritten.")
        RULES_FILE.write_text(json.dumps({"_about": about, **have}, indent=1) + "\n")
        print(f"written: {RULES_FILE.name} — bandit {have['bandit_version']}, {len(have['ids'])} ids, {len(have['names'])} names")
        return 0
    try:
        pinned = json.loads(RULES_FILE.read_text())
    except (OSError, ValueError) as exc:
        print(f"suppression gate: CANNOT JUDGE — {RULES_FILE.name} cannot be read ({type(exc).__name__})")
        return 2
    diff = [k for k in have if pinned.get(k) != have[k]]
    if diff:
        print(f"suppression grammar: FAIL — the installed bandit ({have['bandit_version']}) differs from {RULES_FILE.name} "
              f"({pinned.get('bandit_version')}) in: {', '.join(diff)}. The `# nosec` comment grammar must be re-verified "
              "against this bandit (ci/tests/test_nosec_bandit_integration.py) before the file is rewritten (--write-rules).")
        return 1
    print(f"suppression grammar: bandit {have['bandit_version']} — {len(have['ids'])} rule ids, {len(have['names'])} rule names and both "
          f"comment patterns equal {RULES_FILE.name}")
    return 0


def comment_tokens(text: str):
    """(line, comment) for every COMMENT token — what bandit reads; on a tokenizer error, every `#…` tail line by line
    (stricter than bandit: nothing after the error may go unjudged)."""
    import io
    import tokenize
    out = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type == tokenize.COMMENT:
                out.append((tok.start[0], tok.string))
        return out
    except (tokenize.TokenError, SyntaxError, IndentationError):
        return [(n, line[line.index("#"):]) for n, line in enumerate(text.splitlines(), 1) if "#" in line]


def judge(comment: str, rules: Rules):
    """None when the comment is no suppression; else (ids it names, problem or None)."""
    effective = rules.effective(comment)
    if effective is None:
        return None
    text = comment[rules.comment.search(comment).start():]
    m = STRICT.fullmatch(text.rstrip())
    if not m:
        named = re.findall(r"B\d{3}", text.split("#", 2)[1]) if text.count("#") >= 1 else []
        if not effective and not named:
            return (), "names no rule — it silences EVERY rule on its line"
        if text.count("#") < 2:
            return tuple(named), ("has no `#` between the rule list and the reason — bandit reads every word of the reason as a "
                                  "rule id or rule name")
        return tuple(named), "is not in the form `# nosec B###[, B###]  # reason` (ids only, comma-separated, before the second `#`)"
    ids, reason = m.group(1).split(", "), m.group(2).strip()
    unknown = [i for i in ids if i not in rules.ids]
    if unknown:
        return tuple(ids), (f"names {', '.join(unknown)}, not a rule of bandit {rules.version} — bandit silences EVERY rule on the "
                            "line when it knows none of the ids")
    if len(set(ids)) != len(ids):
        return tuple(ids), "names a rule twice"
    if effective != set(ids):
        return tuple(ids), (f"would suppress {sorted(effective) or 'EVERY rule'} in bandit {rules.version}, not the "
                            f"{sorted(ids)} it names")
    if len(reason) < MIN_REASON or sum(ch.isalpha() for ch in reason) < MIN_REASON_LETTERS or not STRICT_REASON.search(reason):
        return tuple(ids), "gives no reason (write why the finding is a false positive on this line)"
    return tuple(ids), None


STRICT_REASON = re.compile(r"[^\W\d_]{3}")     # at least one word of three letters


def comments(root: Path, files, rules: Rules = None) -> tuple[list, dict]:
    """([(file, line, problem)] for every `# nosec` comment not in the accepted form, {file: {rule ids its comments name}})."""
    rules = rules or Rules()
    bad, named = [], collections.defaultdict(set)
    for f in sorted(files):
        try:
            text = (root / f).read_text(errors="replace")
        except OSError:
            continue
        for n, comment in comment_tokens(text):
            verdict = judge(comment, rules)
            if verdict is None:
                continue
            ids, problem = verdict
            named[f].update(ids)
            if problem:
                bad.append((f, n, problem))
    return bad, named


def main() -> int:
    for flag in ("--check-rules", "--write-rules"):
        if flag in sys.argv[1:]:
            return rules_command(flag)
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if len(args) != 5:
        print(__doc__)
        return 2
    normal_p, ignoring_p, inv_p, root, report_dir = Path(args[0]), Path(args[1]), Path(args[2]), Path(args[3]), Path(args[4])
    try:
        rules = Rules()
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
            if inv.get("unexplained_legacy"):
                raise Unusable(f"{inv_p.name} still lists `unexplained_legacy` comments: that allowance no longer exists")
        except (ValueError, KeyError, TypeError) as exc:
            raise Unusable(f"{inv_p.name} is not a suppression inventory ({type(exc).__name__})") from None
    except Unusable as exc:
        print(f"suppression gate: CANNOT JUDGE — {exc}")
        return 2

    now = collections.Counter((rel(r["filename"]), r["test_id"]) for r in supp)
    high = collections.Counter((rel(r["filename"]), r["test_id"]) for r in supp if r["issue_severity"] == "HIGH")
    # every file the scan read (the report's per-file metrics), not only the files with a finding today: a comment that
    # suppresses nothing yet is judged too — it would act on the first finding its line gains
    scanned = ({rel(k) for k in json.loads(ignoring_p.read_text())["metrics"] if k != "_totals"}
               | {rel(r["filename"]) for r in ignoring} | {f for f, _ in recorded})
    bad, named = comments(root, scanned, rules)

    if "--write-inventory" in sys.argv:
        entries = [{"file": f, "rule": r, "count": n, **{k: v for k, v in recorded.get((f, r), {}).items()
                                                         if k not in ("file", "rule", "count")}} for (f, r), n in sorted(now.items())]
        for e in entries:
            e.setdefault("disposition", "TRIAGE")
        inv_p.write_text(json.dumps({**{k: v for k, v in inv.items() if k not in ("entries", "unexplained_legacy")},
                                     "entries": entries}, indent=1, ensure_ascii=False) + "\n")
        print(f"inventory written: {len(entries)} (file, rule) pairs, {sum(now.values())} suppressed findings "
              "(new pairs as TRIAGE — not recorded until a disposition is written)")
        return 0

    problems = []
    for key, n in sorted(now.items()):
        e = recorded.get(key)
        if e is not None and not reviewed(e.get("disposition")):
            problems.append(f"{key[0]}: {key[1]} suppressed {n}× — UNTRIAGED: its inventory disposition is not "
                            "`REVIEWED: <conclusion>`")
            continue
        have = e["count"] if e else 0
        if n > have:
            problems.append(f"{key[0]}: {key[1]} suppressed {n}× — the inventory records {have}")
        if high[key] and not (e and e.get("high_severity_reviewed") is True):
            problems.append(f"{key[0]}: {key[1]} suppresses a HIGH-severity finding that the inventory does not mark as reviewed")
    for f, n, problem in bad:
        problems.append(f"{f}:{n}: `# nosec` comment {problem} — write `# nosec B###  # reason`")
    for (f, r), n in sorted(now.items()):
        if r not in named.get(f, ()):
            problems.append(f"{f}: {r} suppressed {n}× but no `# nosec` comment of the file names {r} — a comment is "
                            "suppressing more than it says")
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
          f"{len(scanned)} files read, {len(bad)} `# nosec` comment(s) not in the form `# nosec B###  # reason`; "
          f"{len(problems)} problem(s)")
    for p in problems:
        print(f"  FAIL  {p}")
    for line in fewer:
        print(f"  fewer {line} — lower the count in the inventory")
    print(f"full table: {report_dir / 'bandit-suppressed.md'}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
