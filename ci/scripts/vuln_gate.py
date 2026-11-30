"""Dependency-vulnerability gate over an OSV-Scanner report.

    python3 ci/scripts/vuln_gate.py <osv-scanner.json> <baseline.json> <repo-root> <report-dir>
                                    [--expect-lock <repo-relative lock>]... [--write-baseline]

OSV-Scanner (ci/security.sh deps) scans every lock — the Python constraint locks in ci/constraints/
and each npm package-lock.json. This compares its advisories with the recorded baseline
(ci/security/vulnerability-baseline.json: package, version, advisory, severity, locks, disposition):

  * FAILS (exit 1) on any CRITICAL or HIGH advisory that the baseline does not accept — or one whose severity
    cannot be determined (fail closed). A newly PUBLISHED advisory against an existing pin fails too: it must
    be triaged (fixed, or recorded with a disposition) before the next merge;
  * a baseline entry accepts an advisory FOR THE LOCKS IT LISTS, nowhere else: a disposition is a judgement about
    where a package is used (runtime, reachable, dev-only), so a vulnerable version brought into another lock is
    triaged again (M5.2 WS1 acceptance-gap closure: vitest 1.6.1 / tinypool 0.8.4 entered the twin web client's
    lock unnoticed this way);
  * an entry WITHOUT a usable lock list (absent, empty, not a list of paths — a record from before locks were
    recorded) accepts the advisory in NO lock: it is reported as needing re-triage and blocks at CRITICAL / HIGH.
    It is never read as "accepted everywhere" (M5.2 WS1 residual hardening);
  * an entry accepts the advisory AT THE SEVERITY IT RECORDS: an advisory that is now more severe than the entry
    says (re-scored upstream, or no longer determinable) is new again;
  * an entry accepts the advisory ONLY when its disposition is an explicit approval in the one recognised form
    (case-sensitive; `accepted_disposition()` below is the whole rule):

        ACCEPTED: <rationale>
        ACCEPTED pending upgrade: <rationale>
        ACCEPTED, no fix available: <rationale>

    — the status token ACCEPTED, optionally one of the two listed qualifiers, a colon, a space, and a rationale
    that is not empty. Everything else accepts nothing: TRIAGE, REJECTED, UNKNOWN, PENDING, an empty or missing
    value, lower case, ACCEPTED without a rationale, ACCEPTED followed by anything but a listed qualifier and
    the colon, a value that is not a string, any other word. A non-empty string is not an approval;
  * reports, without failing, new MODERATE/LOW advisories and baseline entries no longer present;
  * writes the full table to <report-dir>/vulnerabilities.md.

It REFUSES TO JUDGE (exit 2) input it cannot trust — a gate must not pass because a scanner wrote nothing:
a report that is not an OSV-Scanner result document, a baseline that is not one (or holds the same advisory
twice), and — with --expect-lock, which ci/security.sh passes for every lock it scanned with --all-packages — a
report that does not show packages for each of those locks.

--write-baseline records what the scan found; it NEVER grants an acceptance and is not an approval operation:

  * a new advisory is written with the disposition TRIAGE (which accepts nothing);
  * an entry whose advisory is now MORE SEVERE than the severity it was approved at (by the ordering below —
    UNKNOWN ranks above CRITICAL), or whose recorded severity is not a severity, is written with the severity
    now observed and the disposition TRIAGE; what it said before is kept beside it as `previous_disposition` /
    `previous_severity` for the person who triages it, and is never read by the gate;
  * an entry at the same or a lower severity keeps a VALID approval — for the locks it already listed, never for
    a lock the advisory has newly appeared in;
  * a disposition that was not an approval (TRIAGE, REJECTED, PENDING, malformed …) is not turned into one: a
    string is kept as it is, anything else becomes TRIAGE.

Severity: the GitHub-reviewed severity of the advisory (database_specific.severity of a GHSA
record), else OSV-Scanner's max CVSS score for the advisory group, else UNKNOWN.
"""
from __future__ import annotations

import json
import posixpath
import re
import sys
from pathlib import Path

ORDER = {"UNKNOWN": 5, "CRITICAL": 4, "HIGH": 3, "MODERATE": 2, "LOW": 1}
BLOCKING = {"CRITICAL", "HIGH", "UNKNOWN"}
TRIAGE = "TRIAGE"
# The whole acceptance rule. Case-sensitive. The two qualifiers are the ones the recorded baseline uses; a new
# qualifier is added here, in a reviewed change, or it does not exist.
_ACCEPTED = re.compile(r"ACCEPTED(?: pending upgrade|, no fix available)?: (?P<rationale>\S.*)", re.DOTALL)


def accepted_disposition(value) -> bool:
    """Whether a baseline entry's disposition is an explicit approval: ACCEPTED[ pending upgrade|, no fix
    available]: <non-empty rationale>. Anything else — any other word, any other shape, any other type — is not."""
    return isinstance(value, str) and _ACCEPTED.fullmatch(value) is not None


def _shown(value) -> str:
    """A disposition as it may be quoted in the gate's output (one short line, whatever it is)."""
    if not isinstance(value, str):
        return f"not a string ({type(value).__name__})"
    text = " ".join(value.split())
    return repr(text[:40] + ("…" if len(text) > 40 else "")) if text else "empty"


class Unusable(Exception):
    """The input cannot be judged — exit 2, never a pass."""


def _scope(path: str, root: Path) -> str:
    """A lock as the baseline names it: the repository-relative POSIX path. A lock outside the repository keeps
    its absolute path — which no baseline entry lists."""
    src = Path(path)
    if src.is_absolute():
        try:
            return src.resolve().relative_to(root).as_posix()
        except ValueError:
            return src.as_posix()
    return posixpath.normpath(src.as_posix())


def _accepted_locks(entry: dict) -> set:
    """The locks a baseline entry accepts its advisory for. Anything that is not a non-empty list of paths
    accepts nothing (a legacy or malformed record is re-triaged, not generalised)."""
    locks = entry.get("locks")
    if not isinstance(locks, list) or not locks or not all(isinstance(x, str) and x.strip() for x in locks):
        return set()
    return {posixpath.normpath(x.strip()) for x in locks}


def _bucket(score: str) -> str:
    try:
        s = float(score)
    except (TypeError, ValueError):
        return "UNKNOWN"
    return "CRITICAL" if s >= 9 else "HIGH" if s >= 7 else "MODERATE" if s >= 4 else "LOW" if s > 0 else "UNKNOWN"


def collect(report, root: Path, seen: dict | None = None) -> dict[tuple, dict]:
    """Advisories by (ecosystem, package, version, id). `seen` receives {lock: number of packages reported}."""
    if not isinstance(report, dict) or not isinstance(report.get("results"), list):
        raise Unusable("the scanner report is not an OSV-Scanner result document (no 'results' list)")
    found: dict[tuple, dict] = {}
    for result in report["results"]:
        try:
            scope = _scope(result["source"]["path"], root)
            packages = result.get("packages", [])
            if not isinstance(packages, list):
                raise TypeError
        except (KeyError, TypeError):
            raise Unusable("the scanner report holds a result without a source path or package list") from None
        if seen is not None:
            seen[scope] = seen.get(scope, 0) + len(packages)
        for pkg in packages:
            p = pkg["package"]
            records = {v["id"]: v for v in pkg.get("vulnerabilities", [])}
            for group in pkg.get("groups", []):
                ids = set(group.get("ids", [])) | set(group.get("aliases", []))
                ghsa = sorted(i for i in ids if i.startswith("GHSA-"))
                key = (p["ecosystem"], p["name"].lower(), p["version"], ghsa[0] if ghsa else sorted(ids)[0])
                reviewed = [((records[i].get("database_specific") or {}).get("severity") or "").upper()
                            for i in group.get("ids", []) if i in records]
                reviewed = [("MODERATE" if s == "MEDIUM" else s) for s in reviewed if s]
                severity = max(reviewed, key=ORDER.get) if reviewed else _bucket(group.get("max_severity"))
                fixed = set()
                for i in group.get("ids", []):
                    for aff in (records.get(i) or {}).get("affected", []):
                        for rng in aff.get("ranges", []):
                            fixed.update(e["fixed"] for e in rng.get("events", []) if "fixed" in e)
                e = found.setdefault(key, {"aliases": set(), "scopes": set(), "fixed": set(),
                                           "severity": severity, "dev_only": True,
                                           "summary": next((records[i].get("summary", "") for i in group.get("ids", [])
                                                            if i in records), "")})
                e["aliases"].update(ids - {key[3]})
                e["scopes"].add(scope)
                e["fixed"].update(fixed)
                e["dev_only"] &= "dev" in (pkg.get("dependency_groups") or [])
                if ORDER[severity] > ORDER[e["severity"]]:
                    e["severity"] = severity
    return found


def load_baseline(path: Path) -> tuple[dict, dict]:
    if not path.exists():
        return {"entries": []}, {}
    try:
        base = json.loads(path.read_text())
    except ValueError:
        raise Unusable(f"{path} is not JSON") from None
    if not isinstance(base, dict) or not isinstance(base.get("entries"), list):
        raise Unusable(f"{path} is not a vulnerability baseline (no 'entries' list)")
    known: dict[tuple, dict] = {}
    for n, b in enumerate(base["entries"]):
        try:
            key = (b["ecosystem"], str(b["package"]).lower(), b["version"], b["id"])
        except (KeyError, TypeError):
            raise Unusable(f"{path}: entry {n} lacks ecosystem / package / version / id") from None
        if key in known:
            raise Unusable(f"{path}: {' '.join(key)} is recorded twice — one advisory, one disposition")
        known[key] = b
    return base, known


def judge(found: dict, known: dict) -> dict[tuple, dict]:
    """The advisories the baseline does not accept: {key: {..., "scopes": where, "why": text}}."""
    new: dict[tuple, dict] = {}
    for k, v in found.items():
        b = known.get(k)
        if b is None:
            new[k] = {**v, "why": "not in the baseline"}
            continue
        if not accepted_disposition(b.get("disposition")):
            new[k] = {**v, "why": "baseline disposition is not an approval — " + _shown(b.get("disposition"))
                                  + " (an approval reads `ACCEPTED: <rationale>`)"}
            continue
        recorded = str(b.get("severity", "")).upper()
        if recorded not in ORDER or ORDER[v["severity"]] > ORDER[recorded]:
            new[k] = {**v, "why": f"severity is now {v['severity']}; the baseline accepted it as {recorded or 'nothing'}"}
            continue
        accepted = _accepted_locks(b)
        if not accepted:
            new[k] = {**v, "why": "baseline entry lists no locks (legacy or malformed): re-triage per lock"}
            continue
        uncovered = set(v["scopes"]) - accepted
        if uncovered:
            new[k] = {**v, "scopes": uncovered, "why": "accepted for other locks; new in " + ", ".join(sorted(uncovered))}
    return new


def main() -> int:
    args = sys.argv[1:]
    expect = [posixpath.normpath(args[i + 1]) for i, a in enumerate(args) if a == "--expect-lock" and i + 1 < len(args)]
    write = "--write-baseline" in args
    positional, skip = [], False
    for a in args:
        if skip:
            skip = False
        elif a == "--expect-lock":
            skip = True
        elif not a.startswith("--"):
            positional.append(a)
    if len(positional) != 4:
        print(__doc__)
        return 2
    report, baseline_path, root, report_dir = Path(positional[0]), Path(positional[1]), Path(positional[2]).resolve(), Path(positional[3])
    try:
        try:
            document = json.loads(report.read_text())
        except (OSError, ValueError) as exc:
            raise Unusable(f"the scanner report cannot be read ({type(exc).__name__})") from None
        seen: dict[str, int] = {}
        try:
            found = collect(document, root, seen)
        except (KeyError, TypeError, AttributeError, IndexError) as exc:
            raise Unusable(f"the scanner report is malformed ({type(exc).__name__}: {exc})") from None
        missing = sorted(lock for lock in expect if not seen.get(lock))
        if missing:
            raise Unusable("the scanner report shows no packages for " + ", ".join(missing)
                           + " — the scan is incomplete (every lock is scanned with --all-packages)")
        base, known = load_baseline(baseline_path)
    except Unusable as exc:
        print(f"vulnerability gate: CANNOT JUDGE — {exc}")
        return 2

    if write:
        entries, reset, unapproved, withheld = [], 0, 0, 0
        for key in sorted(found):
            e, old = found[key], known.get(key)
            entry = {"ecosystem": key[0], "package": key[1], "version": key[2], "id": key[3],
                     "severity": e["severity"], "summary": e["summary"][:160], "aliases": sorted(e["aliases"]),
                     "locks": sorted(e["scopes"]), "dev_only": e["dev_only"], "fixed_in": sorted(e["fixed"]),
                     "disposition": TRIAGE}
            if old is not None:
                was, recorded = old.get("disposition"), str(old.get("severity", "")).upper()
                if not accepted_disposition(was):
                    # never an approval, and not made one: a string stays what it was, anything else is TRIAGE
                    entry["disposition"] = was if isinstance(was, str) and was.strip() else TRIAGE
                    unapproved += 1
                elif recorded not in ORDER or ORDER[e["severity"]] > ORDER[recorded]:
                    # approved at a lower severity than is observed now: that approval does not carry over
                    entry["previous_disposition"], entry["previous_severity"] = was, old.get("severity")
                    entry["triage_reason"] = (f"severity rose from {recorded or 'an unrecorded value'} to "
                                              f"{e['severity']}: approve again or fix")
                    reset += 1
                else:
                    kept = sorted(_accepted_locks(old) & set(e["scopes"]))
                    withheld += len(set(e["scopes"]) - set(kept))
                    entry["locks"], entry["disposition"] = kept, was       # no lock is gained by a refresh
            entries.append(entry)
        baseline_path.write_text(json.dumps({**{k: v for k, v in base.items() if k != "entries"},
                                             "entries": entries}, indent=1) + "\n")
        fresh = sum(1 for k in found if k not in known)
        print(f"baseline written: {len(entries)} advisories — {fresh} new as TRIAGE; {reset} reset to TRIAGE because "
              f"their severity rose; {unapproved} kept unapproved; {withheld} lock(s) not added to an existing "
              "approval. A refresh approves nothing: TRIAGE and unapproved entries block until a person decides.")
        return 0

    new = judge(found, known)
    blocking = {k: v for k, v in new.items() if v["severity"] in BLOCKING}
    gone = sorted(k for k in known if k not in found)
    rows = ["| ecosystem | package | version | advisory | severity | dev-only | locks | fixed in | status |",
            "|---|---|---|---|---|---|---|---|---|"]
    for k in sorted(found, key=lambda k: (-ORDER[found[k]["severity"]], k)):
        e = found[k]
        status = ("baseline: " + known[k]["disposition"]) if k not in new else (
            ("**NEW — BLOCKING**" if k in blocking else "new (non-blocking)") + f" ({new[k]['why']})")
        rows.append(f"| {k[0]} | {k[1]} | {k[2]} | {k[3]} | {e['severity']} | {'yes' if e['dev_only'] else 'no'} "
                    f"| {', '.join(sorted(e['scopes']))} | {', '.join(sorted(e['fixed'])) or '—'} | {status} |")
    report_dir.mkdir(parents=True, exist_ok=True)
    (report_dir / "vulnerabilities.md").write_text("\n".join(rows) + "\n")
    by_sev: dict[str, int] = {}
    for e in found.values():
        by_sev[e["severity"]] = by_sev.get(e["severity"], 0) + 1
    print(f"vulnerabilities: {len(found)} advisories "
          f"{ {s: by_sev[s] for s in sorted(by_sev, key=lambda s: -ORDER[s])} }; {len(known)} in the baseline; "
          f"{len(new)} new ({len(blocking)} blocking); {len(gone)} baseline entries no longer present"
          + (f"; {len(expect)} locks verified as scanned" if expect else ""))
    for k in sorted(blocking):
        b = blocking[k]
        print(f"  BLOCKING  {k[0]} {k[1]} {k[2]} {k[3]} [{b['severity']}] in {sorted(b['scopes'])} — {b['why']} — "
              f"fixed in {sorted(found[k]['fixed']) or 'no release yet'}: {b['summary'][:100]}")
    for k in sorted(set(new) - set(blocking)):
        print(f"  new       {k[0]} {k[1]} {k[2]} {k[3]} [{new[k]['severity']}] — {new[k]['why']}")
    for k in gone:
        print(f"  resolved  {k[0]} {k[1]} {k[2]} {k[3]} — remove it from the baseline")
    print(f"full table: {report_dir / 'vulnerabilities.md'}")
    return 1 if blocking else 0


if __name__ == "__main__":
    sys.exit(main())
