"""Gates, the M3 decision rule, and the human-readable acceptance report."""
from __future__ import annotations

import json

# Mandatory M3 gates → check-id prefixes and the gates they depend on. A gate's status is the worst of its own
# checks (INFORMATIONAL ignored) and of its dependencies: a layer is only as accepted as its inventory, licence and
# inputs. PASS_WITH_LIMITATIONS here always carries an owner approval (unapproved ones are already NOT_VERIFIED).
GATES = {
    "inventory_and_integrity": {"checks": ["inventory", "phase.inventory"], "depends": []},
    "boundaries": {"checks": ["boundaries", "phase.boundaries", "licence.geoboundaries_ken_adm1", "licence.ocha_codab_ken"], "depends": []},
    "dem_glo30": {"checks": ["rasters.copernicus_dem_glo30_public", "phase.rasters_dem", "licence.copernicus_dem_glo30_public"], "depends": []},
    "worldcover_2021": {"checks": ["rasters.esa_worldcover_2021_v200", "phase.rasters_worldcover", "licence.esa_worldcover_2021_v200"], "depends": []},
    "soilgrids_2": {"checks": ["rasters.soilgrids_2_native", "phase.rasters_soilgrids_native", "licence.soilgrids_2"], "depends": []},
    "chirps_v3": {"checks": ["rasters.chirps_v3_monthly_m3_extent", "phase.rasters_chirps", "licence.chirps_v3_monthly_m3_extent"], "depends": []},
    "hydrobasins": {"checks": ["hydrology.hydrobasins", "phase.hydrobasins", "phase.catchment_associations", "licence.hydrobasins_africa_v1c"], "depends": []},
    "hydrorivers": {"checks": ["hydrology.hydrorivers", "phase.hydrorivers", "licence.hydrorivers_africa_v10"], "depends": ["hydrobasins"]},
    "processing_extents": {"checks": ["extents", "phase.extents", "phase.extents_load"], "depends": ["boundaries", "hydrobasins"]},
    "slope_derivatives": {"checks": ["slope", "phase.slope"], "depends": ["dem_glo30", "processing_extents"]},
    "phases_ran": {"checks": ["phase"], "depends": []},
}
ORDER = ("BLOCKED", "FAIL", "NOT_VERIFIED", "PASS_WITH_LIMITATIONS", "PASS")


def worst(statuses) -> str:
    sts = list(statuses)
    return next((s for s in ORDER if s in sts), "NOT_VERIFIED")


def gates(report) -> dict:
    """{gate: {status, own_status, depends, failing_checks, approvals}}."""
    out = {}
    for g, cfg in GATES.items():
        if g == "phases_ran":
            blocked = [c.id for c in report.checks if c.id.startswith("phase.")]
            out[g] = {"status": "BLOCKED" if blocked else "PASS", "own_status": "BLOCKED" if blocked else "PASS",
                      "depends": [], "failing_checks": blocked, "approvals": []}
            continue
        sel = [c for c in report.checks if any(c.id == p or c.id.startswith(p + ".") for p in cfg["checks"]) and c.status != "INFORMATIONAL"]
        own = worst(c.status for c in sel) if sel else "NOT_VERIFIED"
        out[g] = {"status": own, "own_status": own, "depends": cfg["depends"],
                  "failing_checks": sorted(c.id for c in sel if c.status not in ("PASS", "PASS_WITH_LIMITATIONS")),
                  "approvals": sorted({c.approval_ref for c in sel if c.approval_ref})}
    for g, cfg in GATES.items():                 # dependencies (acyclic, listed before use is not required)
        seen, stack = set(), list(cfg["depends"])
        while stack:
            d = stack.pop()
            if d in seen:
                continue
            seen.add(d)
            stack += GATES[d]["depends"]
        if seen:
            out[g]["status"] = worst([out[g]["own_status"]] + [out[d]["own_status"] for d in seen])
            out[g]["depends_on_status"] = {d: out[d]["own_status"] for d in sorted(seen)}
    return out


# Check-id namespaces that are DOCUMENTED as recorded-but-not-gating. Exactly one exists: the superseded WCS SoilGrids
# subsets (spec.SUPERSEDED_DATASETS["soilgrids_2"]; rasters.soilgrids_historical), kept on record so their defect stays
# visible — 09-m3-environmental-acceptance.md §F.1: "`historical.*` checks (superseded WCS SoilGrids) are recorded but
# gate nothing". Nothing else is exempt: a check that is under no gate and not listed here is UNCOVERED, and an
# uncovered check that does not pass makes the decision INCOMPLETE (it can never be concealed by the gate table).
NON_GATING = {
    "historical.rasters.soilgrids_2": "superseded input soilgrids_2 (WCS subsets), replaced by soilgrids_2_native — "
                                      "recorded, gates nothing (09-m3-environmental-acceptance.md §F.1)",
}
NOT_PASSING = ("BLOCKED", "FAIL", "NOT_VERIFIED")
_GATE_PREFIXES = tuple(p for cfg in GATES.values() for p in cfg["checks"])


def _under(check_id: str, prefixes) -> bool:
    return any(check_id == p or check_id.startswith(p + ".") for p in prefixes)


def relation(check_id: str) -> str:
    """'gating' (read by a mandatory gate), 'non_gating' (documented exemption, NON_GATING) or 'uncovered'."""
    if _under(check_id, _GATE_PREFIXES):
        return "gating"
    return "non_gating" if _under(check_id, NON_GATING) else "uncovered"


def accounting(report) -> dict:
    """How every check relates to the decision, traceable to check ids. The status of a check is never changed here:
    a FAIL stays a FAIL; this states whether a gate reads it. `counts[relation][status]` partitions `summary`."""
    from .report import STATUSES
    counts = {r: {s: 0 for s in STATUSES} for r in ("gating", "non_gating", "uncovered")}
    ids = {r: [] for r in counts}
    basis = {}
    for c in report.checks:
        r = relation(c.id)
        counts[r][c.status] += 1
        if c.status in NOT_PASSING:
            ids[r].append(c.id)
            if r == "non_gating":
                basis[c.id] = next(v for k, v in NON_GATING.items() if _under(c.id, [k]))
    return {"counts": counts,
            "not_passing_gating": sorted(ids["gating"]),
            "not_passing_non_gating": {i: basis[i] for i in sorted(ids["non_gating"])},
            "not_passing_uncovered": sorted(ids["uncovered"])}


def accounting_line(acct: dict) -> str:
    """One line stating the relation between the status counts and the decision."""
    n = {r: {s: acct["counts"][r][s] for s in NOT_PASSING} for r in acct["counts"]}
    part = lambda r: ", ".join(f"{s} {n[r][s]}" for s in ("FAIL", "NOT_VERIFIED", "BLOCKED"))
    ng, un = acct["not_passing_non_gating"], acct["not_passing_uncovered"]
    return (f"not passing, by relation to the decision — gating: {part('gating')}; "
            f"non-gating (superseded historical inputs, recorded only): {part('non_gating')}"
            f"{' [' + ', '.join(ng) + ']' if ng else ''}; "
            f"uncovered (under no gate, no documented exemption — decision INCOMPLETE if any): {part('uncovered')}"
            f"{' [' + ', '.join(un) + ']' if un else ''}")


def decision(g: dict, *, uncovered_not_passing) -> str:
    """TECHNICAL decision. ACCEPTED: every mandatory gate PASS. ACCEPTED_WITH_LIMITATIONS: every gate PASS or an
    owner-APPROVED PASS_WITH_LIMITATIONS (unapproved limitations are already NOT_VERIFIED). INCOMPLETE otherwise —
    including when any check that no gate reads and no documented exemption covers (`accounting`) does not pass.
    External distribution clearance is a separate status (never decided here).

    `uncovered_not_passing` is REQUIRED, by keyword, with no default: the ids `accounting(report)` returns as
    `not_passing_uncovered`. A caller cannot leave it out (TypeError) — a default of "none" would let a new caller
    decide from the gate table alone, which is exactly the concealment the accounting exists to prevent. It must be a
    list, tuple, set or frozenset of check ids (an empty one when there are none): None, a string or anything else is
    refused rather than read as "nothing uncovered"."""
    if not isinstance(uncovered_not_passing, (list, tuple, set, frozenset)) \
            or not all(isinstance(i, str) and i for i in uncovered_not_passing):
        raise TypeError("decision(): uncovered_not_passing must be the list of check ids from accounting(report)"
                        f"['not_passing_uncovered'], got {type(uncovered_not_passing).__name__}")
    if uncovered_not_passing:
        return "INCOMPLETE"
    st = {v["status"] for v in g.values()}
    if st <= {"PASS"}:
        return "ACCEPTED"
    if st <= {"PASS", "PASS_WITH_LIMITATIONS"}:
        return "ACCEPTED_WITH_LIMITATIONS"
    return "INCOMPLETE"


EXTERNAL_DISTRIBUTION = "NOT_CLEARED — PENDING OWNER LEGAL REVIEW (no publication, customer export or commercial redistribution)"


def _fmt(v, n=220) -> str:
    s = json.dumps(v, ensure_ascii=False, default=str, sort_keys=True)
    return (s[:n] + "…") if len(s) > n else s


def markdown(report, meta: dict, perf: dict) -> str:
    L = ["# M3 acceptance report (generated by dev/m3qa)", "",
         f"Generated {meta['generated_utc']} — GDAL {meta['gdal']}, PROJ {meta['proj']}, Python {meta['python']}; "
         f"hashes verified: {meta['hashes_verified']}.", "",
         f"## Technical decision: **{meta['m3_decision']}**", "",
         f"External distribution: **{meta.get('external_distribution', EXTERNAL_DISTRIBUTION)}**", "",
         "| Gate | Status | Own checks | Depends on | Not passing | Approvals |", "|---|---|---|---|---|---|"]
    L += [f"| {g} | **{s['status']}** | {s['own_status']} | {', '.join(s['depends']) or '—'} | "
          f"{', '.join('`' + x + '`' for x in s['failing_checks'][:8]) or '—'}{' …' if len(s['failing_checks']) > 8 else ''} | "
          f"{'; '.join(s['approvals']) or '—'} |" for g, s in meta["gates"].items()]
    acct = meta.get("check_accounting")
    if acct:
        L += ["", "### Checks that do not pass, by relation to the decision", "",
              "The status of a check is never altered by this table; it states which failures the gates read.", "",
              "| Relation | FAIL | NOT_VERIFIED | BLOCKED | Check ids |", "|---|---|---|---|---|"]
        for r, label, ids in (("gating", "gating (read by a mandatory gate)", acct["not_passing_gating"]),
                              ("non_gating", "non-gating (superseded historical inputs: recorded, gate nothing)", list(acct["not_passing_non_gating"])),
                              ("uncovered", "uncovered (no gate, no documented exemption → INCOMPLETE)", acct["not_passing_uncovered"])):
            k = acct["counts"][r]
            L.append(f"| {label} | {k['FAIL']} | {k['NOT_VERIFIED']} | {k['BLOCKED']} | {', '.join('`' + i + '`' for i in ids) or '—'} |")
        L += [f"- `{i}`: {b}" for i, b in acct["not_passing_non_gating"].items()]
    L += ["", f"Pixel inclusion rule: {meta['pixel_inclusion_rule']}. Areas: {meta['area_method']}.", "",
          "## Checks", "", "| Status | Check | Requirement | Threshold | Measured | Authority |", "|---|---|---|---|---|---|"]
    for c in sorted(report.checks, key=lambda c: (ORDER.index(c.status) if c.status in ORDER else 9, c.id)):
        L.append(f"| {c.status} | `{c.id}` | {c.requirement} | {_fmt(c.threshold, 80)} | {_fmt(c.measured)} | {c.authority} |")
    notes = [c for c in report.checks if c.note]
    L += ["", f"Owner decisions file: `{meta.get('owner_decisions', {}).get('file')}`; approved ids: "
              f"{meta.get('owner_decisions', {}).get('approved_ids') or 'none'}."]
    if notes:
        L += ["", "## Notes", ""] + [f"- `{c.id}`: {c.note}" for c in sorted(notes, key=lambda c: c.id)]
    if report.errors:
        L += ["", "## Phases that could not run", ""] + [f"- {e['phase']}: {e['error']}" for e in report.errors]
    L += ["", "## Performance", "", f"Total {perf['total_seconds']:.1f} s; peak RSS {perf['peak_rss_mb']:.0f} MiB; "
          f"output {perf['output_bytes'] / 1e6:.1f} MB; temporary extraction {perf['temporary_extraction_bytes']} B.", "",
          "| Phase | Seconds | Peak RSS MiB |", "|---|---|---|"]
    L += [f"| {k} | {v['seconds']:.1f} | {v['peak_rss_mb']:.0f} |" for k, v in perf["phases"].items()]
    L += ["", "| Dataset | Files | Bytes read | Seconds | MB/s |", "|---|---|---|---|---|"]
    for k, v in perf["datasets"].items():
        secs = v.get("seconds") or 0
        by = v.get("bytes_read", v.get("bytes", 0))
        L.append(f"| {k} | {v.get('files')} | {by} | {secs:.1f} | {by / 1e6 / secs:.1f} |" if secs else
                 f"| {k} | {v.get('files')} | {by} | – | {v.get('mb_per_s', 0):.1f} |")
    return "\n".join(L) + "\n"
