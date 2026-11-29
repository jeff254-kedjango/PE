"""Dependency-vulnerability gate over an OSV-Scanner report.

    python3 ci/scripts/vuln_gate.py <osv-scanner.json> <baseline.json> <repo-root> <report-dir> [--write-baseline]

OSV-Scanner (ci/security.sh deps) scans every lock — the Python constraint locks in ci/constraints/
and each npm package-lock.json. This compares its advisories with the recorded baseline
(ci/security/vulnerability-baseline.json: package, version, advisory, severity, disposition):

  * FAILS on any CRITICAL or HIGH advisory not in the baseline — or one whose severity cannot be
    determined (fail closed). A newly PUBLISHED advisory against an existing pin fails too: it must
    be triaged (fixed, or recorded with a disposition) before the next merge;
  * an advisory accepted in the baseline for SOME locks is new — and blocking at CRITICAL / HIGH — in a lock the
    baseline entry does not list: a disposition is a judgement about where a package is used (runtime, reachable,
    dev-only), so a vulnerable version brought into another lock is triaged again (M5.2 WS1 acceptance-gap
    closure: vitest 1.6.1 / tinypool 0.8.4 entered the twin web client's lock unnoticed this way);
  * reports, without failing, new MODERATE/LOW advisories and baseline entries no longer present;
  * writes the full table to <report-dir>/vulnerabilities.md.

Severity: the GitHub-reviewed severity of the advisory (database_specific.severity of a GHSA
record), else OSV-Scanner's max CVSS score for the advisory group, else UNKNOWN.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ORDER = {"UNKNOWN": 5, "CRITICAL": 4, "HIGH": 3, "MODERATE": 2, "LOW": 1}
BLOCKING = {"CRITICAL", "HIGH", "UNKNOWN"}


def _bucket(score: str) -> str:
    try:
        s = float(score)
    except (TypeError, ValueError):
        return "UNKNOWN"
    return "CRITICAL" if s >= 9 else "HIGH" if s >= 7 else "MODERATE" if s >= 4 else "LOW" if s > 0 else "UNKNOWN"


def collect(report: dict, root: Path) -> dict[tuple, dict]:
    found: dict[tuple, dict] = {}
    for result in report.get("results", []):
        src = Path(result["source"]["path"])
        scope = str(src.relative_to(root)) if src.is_absolute() and root in src.parents else str(src)
        for pkg in result.get("packages", []):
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


def main() -> int:
    report, baseline_path, root, report_dir = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]).resolve(), Path(sys.argv[4])
    found = collect(json.loads(report.read_text()), root)
    base = json.loads(baseline_path.read_text()) if baseline_path.exists() else {"entries": []}
    known = {(b["ecosystem"], b["package"], b["version"], b["id"]): b for b in base["entries"]}

    if "--write-baseline" in sys.argv:
        entries = []
        for key in sorted(found):
            e, old = found[key], known.get(key, {})
            entries.append({"ecosystem": key[0], "package": key[1], "version": key[2], "id": key[3],
                            "severity": e["severity"], "summary": e["summary"][:160],
                            "aliases": sorted(e["aliases"]), "locks": sorted(e["scopes"]),
                            "dev_only": e["dev_only"], "fixed_in": sorted(e["fixed"]),
                            "disposition": old.get("disposition", "TRIAGE")})
        baseline_path.write_text(json.dumps({**{k: v for k, v in base.items() if k != "entries"},
                                             "entries": entries}, indent=1) + "\n")
        print(f"baseline written: {len(entries)} advisories")
        return 0

    new = {k: v for k, v in found.items() if k not in known}
    # the same advisory, accepted for other locks only
    new_scope = {k: sorted(set(v["scopes"]) - set(known[k].get("locks", [])))
                 for k, v in found.items() if k in known and known[k].get("locks") and set(v["scopes"]) - set(known[k]["locks"])}
    for k, scopes in new_scope.items():
        new[k] = {**found[k], "scopes": set(scopes), "new_lock_only": True}
    blocking = {k: v for k, v in new.items() if v["severity"] in BLOCKING}
    gone = sorted(k for k in known if k not in found)
    rows = ["| ecosystem | package | version | advisory | severity | dev-only | locks | fixed in | status |",
            "|---|---|---|---|---|---|---|---|---|"]
    for k in sorted(found, key=lambda k: (-ORDER[found[k]["severity"]], k)):
        e = found[k]
        status = ("baseline: " + known[k]["disposition"]) if k in known and k not in new else (
            "**NEW — BLOCKING**" if k in blocking else "new (non-blocking)")
        if k in new_scope:
            status += f" (accepted for other locks; new in {', '.join(new_scope[k])})"
        rows.append(f"| {k[0]} | {k[1]} | {k[2]} | {k[3]} | {e['severity']} | {'yes' if e['dev_only'] else 'no'} "
                    f"| {', '.join(sorted(e['scopes']))} | {', '.join(sorted(e['fixed'])) or '—'} | {status} |")
    report_dir.mkdir(parents=True, exist_ok=True)
    (report_dir / "vulnerabilities.md").write_text("\n".join(rows) + "\n")
    by_sev: dict[str, int] = {}
    for e in found.values():
        by_sev[e["severity"]] = by_sev.get(e["severity"], 0) + 1
    print(f"vulnerabilities: {len(found)} advisories "
          f"{ {s: by_sev[s] for s in sorted(by_sev, key=lambda s: -ORDER[s])} }; {len(known)} in the baseline; "
          f"{len(new)} new ({len(blocking)} blocking); {len(gone)} baseline entries no longer present")
    for k in sorted(blocking):
        b = blocking[k]
        print(f"  BLOCKING  {k[0]} {k[1]} {k[2]} {k[3]} [{b['severity']}] in {sorted(b['scopes'])} — "
              f"fixed in {sorted(b['fixed']) or 'no release yet'}: {b['summary'][:100]}")
    for k in sorted(set(new) - set(blocking)):
        where = f" — accepted elsewhere, new in {', '.join(new_scope[k])}" if k in new_scope else ""
        print(f"  new       {k[0]} {k[1]} {k[2]} {k[3]} [{new[k]['severity']}]{where}")
    for k in gone:
        print(f"  resolved  {k[0]} {k[1]} {k[2]} {k[3]} — remove it from the baseline")
    print(f"full table: {report_dir / 'vulnerabilities.md'}")
    return 1 if blocking else 0


if __name__ == "__main__":
    sys.exit(main())
