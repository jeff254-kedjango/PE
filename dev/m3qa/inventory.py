"""Inventory and integrity of the acquired M3 inputs against their manifest. Read-only: nothing in
the data root is created, changed or repaired."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Dict, List

from . import spec
from .report import Report, gate

_SHA = re.compile(r"^[0-9a-f]{64}$")
REQUIRED_FIELDS = ("dataset_id", "source_url", "source_version", "bytes", "sha256", "verified_utc", "validation")


def sha256_file(path: Path, chunk: int = 8 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


def load_manifest(root: Path) -> dict:
    with open(root / "manifest.json", encoding="utf-8") as f:
        return json.load(f)


def chirps_months(first=None, last=None) -> List[str]:
    first, last = first or spec.CHIRPS_FIRST, last or spec.CHIRPS_LAST
    out, (y, m) = [], first
    while (y, m) <= last:
        out.append(f"{y:04d}.{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def run(root: Path, report: Report, *, verify_hashes: bool = True, perf=None) -> Dict:
    """Checks the manifest and the files. Returns {'manifest': ..., 'hashed_bytes': n, 'files': n}."""
    try:
        manifest = load_manifest(root)
    except (OSError, ValueError) as exc:
        report.add(id="inventory.manifest.readable", requirement="manifest.json is readable JSON", threshold="readable",
                   authority="PRODUCT (acquisition manifest)", measured=f"{type(exc).__name__}", status="BLOCKED",
                   dataset="manifest", scope=str(root), method="json.load", note=str(exc))
        return {"manifest": None, "hashed_bytes": 0, "files": 0}
    report.add(id="inventory.manifest.schema", requirement="manifest schema_version 1 with datasets and files",
               threshold=1, authority="PRODUCT (acquisition manifest)", measured=manifest.get("schema_version"),
               status=gate(manifest.get("schema_version") == 1 and isinstance(manifest.get("files"), dict)
                           and isinstance(manifest.get("datasets"), dict)),
               dataset="manifest", scope="manifest.json", method="schema keys")
    files, datasets = manifest.get("files", {}), manifest.get("datasets", {})
    hashed_bytes, hashed_files = 0, 0
    known_paths = set()
    section = {}
    for ds_id, cfg in spec.DATASETS.items():
        ds = datasets.get(ds_id)
        items = list(ds.get("items", [])) if isinstance(ds, dict) else []
        recs = {p: r for p, r in files.items() if isinstance(r, dict) and r.get("dataset_id") == ds_id}
        base = root / cfg["dir"]
        pat = re.compile(cfg["pattern"])
        on_disk = sorted(p.relative_to(root).as_posix() for p in base.rglob("*")
                         if p.is_file() and pat.match(p.relative_to(base).as_posix())) if base.is_dir() else []
        known_paths.update(on_disk)
        dup_items = sorted({p for p in items if items.count(p) > 1})
        report.add(id=f"inventory.{ds_id}.count", requirement=f"{ds_id}: {cfg['count']} files recorded and present",
                   threshold=cfg["count"], authority="APPROVED (acquired inventory, M3 brief §3)",
                   measured={"items": len(items), "file_records": len(recs), "on_disk": len(on_disk)},
                   status=gate(len(items) == len(recs) == len(on_disk) == cfg["count"]),
                   dataset=ds_id, scope=cfg["dir"], method="manifest items / file records / directory scan")
        missing = sorted(set(items) - set(on_disk))
        unexpected = sorted(set(on_disk) - set(items))
        orphan_recs = sorted(set(recs) - set(items))
        unrecorded = sorted(set(items) - set(recs))
        report.add(id=f"inventory.{ds_id}.relationships",
                   requirement="every item has a file record and a file; every file is an item; no duplicates",
                   threshold="0 missing / unexpected / orphan / duplicate", authority="PRODUCT (manifest integrity)",
                   measured={"missing_files": len(missing), "unexpected_files": len(unexpected),
                             "records_not_in_items": len(orphan_recs), "items_without_record": len(unrecorded),
                             "duplicate_items": len(dup_items)},
                   status=gate(not (missing or unexpected or orphan_recs or unrecorded or dup_items)),
                   dataset=ds_id, scope=cfg["dir"], method="set comparison",
                   note="; ".join(f"{k}: {v[:5]}" for k, v in (("missing", missing), ("unexpected", unexpected),
                                                                ("orphan", orphan_recs), ("unrecorded", unrecorded),
                                                                ("duplicate", dup_items)) if v))
        bad_fields = sorted(p for p, r in recs.items()
                            if any(k not in r for k in REQUIRED_FIELDS) or not _SHA.match(str(r.get("sha256", "")))
                            or not isinstance(r.get("bytes"), int) or r.get("bytes", 0) <= 0)
        report.add(id=f"inventory.{ds_id}.record_fields", requirement="file records carry identity, version, size, SHA-256, validation",
                   threshold="100 %", authority="PRODUCT (manifest integrity)",
                   measured={"records": len(recs), "incomplete": len(bad_fields)},
                   status=gate(not bad_fields), dataset=ds_id, scope=cfg["dir"], method="field presence + formats",
                   note=", ".join(bad_fields[:5]))
        size_bad, hash_bad = [], []
        for p in sorted(set(recs) & set(on_disk)):
            f = root / p
            if f.stat().st_size != recs[p].get("bytes"):
                size_bad.append(p)
                continue
            if verify_hashes:
                if sha256_file(f) != recs[p].get("sha256"):
                    hash_bad.append(p)
                hashed_bytes += f.stat().st_size
                hashed_files += 1
        report.add(id=f"inventory.{ds_id}.size", requirement="file sizes equal the manifest", threshold="100 %",
                   authority="PRODUCT (manifest integrity)", measured={"checked": len(set(recs) & set(on_disk)),
                                                                       "mismatched": len(size_bad)},
                   status=gate(not size_bad), dataset=ds_id, scope=cfg["dir"], method="os.stat",
                   note=", ".join(size_bad[:5]))
        report.add(id=f"inventory.{ds_id}.sha256",
                   requirement="locally computed SHA-256 equals the manifest's local integrity record", threshold="100 %",
                   authority="PRODUCT (manifest integrity)",
                   measured={"checked": len(set(recs) & set(on_disk)) - len(size_bad) if verify_hashes else 0,
                             "mismatched": len(hash_bad)},
                   status=gate(not hash_bad) if verify_hashes else "NOT_VERIFIED", dataset=ds_id, scope=cfg["dir"],
                   method="streaming SHA-256 of every file" if verify_hashes else "skipped (--skip-hashes)",
                   note=", ".join(hash_bad[:5]))
        dup_hash = {}
        for p, r in recs.items():
            dup_hash.setdefault(r.get("sha256"), []).append(p)
        dups = [v for v in dup_hash.values() if len(v) > 1]
        report.add(id=f"inventory.{ds_id}.duplicate_content", requirement="no two records describe byte-identical files",
                   threshold=0, authority="PROPOSED (duplicate acquisitions)", measured=len(dups),
                   status=gate(not dups), dataset=ds_id, scope=cfg["dir"], method="SHA-256 grouping",
                   note=str(dups[:3]) if dups else "")
        if ds_id not in spec.RECORD_DATASETS:
            prov = ds.get("provenance") if isinstance(ds, dict) else None
            need = spec.PROVENANCE_KEYS_DERIVED if ds_id in spec.DERIVED_DATASETS else spec.PROVENANCE_KEYS_ACQUIRED
            miss = [k for k in need if not (isinstance(prov, dict) and prov.get(k))]
            report.add(id=f"inventory.{ds_id}.dataset_provenance",
                       requirement="dataset-level provenance: provider, retrieval host, source versions, acquisition, licence and its evidence reference",
                       threshold="all present", authority="APPROVED (M3 remediation A1; ADR-0004 provenance)",
                       measured={"missing": miss}, status=gate(not miss), dataset=ds_id, scope="manifest dataset record",
                       method="keys of datasets[<id>].provenance")
        section[ds_id] = {"items": len(items), "records": len(recs), "on_disk": len(on_disk),
                          "bytes": sum(r.get("bytes", 0) for r in recs.values()),
                          "source_versions": sorted({str(r.get("source_version")) for r in recs.values()})[:6]}

    dangling = sorted({str(r.get("dataset_id")) for r in files.values() if isinstance(r, dict) and r.get("dataset_id") not in datasets})
    unknown = sorted(set(datasets) - set(spec.DATASETS))
    report.add(id="inventory.manifest.dataset_references", requirement="every file record names a registered dataset; every "
               "registered dataset is known to the validator", threshold="0 / 0", authority="PRODUCT (manifest integrity)",
               measured={"file_records_with_unregistered_dataset": dangling, "datasets_unknown_to_validator": unknown},
               status=gate(not dangling and not unknown), dataset="manifest", scope="manifest.json", method="set comparison")
    _chirps(manifest, report, section)
    if spec.CHIRPS_DATASET in datasets:
        _chirps(manifest, report, section, spec.CHIRPS_DATASET)
    _soil_combinations(manifest, report)
    _metadata_consistency(manifest, report)
    _sources(root, manifest, report, section)
    _unexpected(root, known_paths, report, section)
    report.sections["inventory"] = section
    return {"manifest": manifest, "hashed_bytes": hashed_bytes, "files": hashed_files}


def _chirps(manifest, report, section, ds_id="chirps_v3_monthly_m3_extent"):
    recs = {p: r for p, r in manifest.get("files", {}).items() if r.get("dataset_id") == ds_id}
    months = [re.search(r"(\d{4}\.\d{2})\.tif$", p).group(1) for p in recs if re.search(r"(\d{4}\.\d{2})\.tif$", p)]
    want = chirps_months()
    missing = sorted(set(want) - set(months))
    dups = sorted({m for m in months if months.count(m) > 1})
    extra = sorted(set(months) - set(want))
    report.add(id=f"inventory.{ds_id}.periods.missing", requirement="no missing monthly period 1981.01–2026.10",
               threshold=0, authority=spec.THRESHOLDS["missing_chirps_months"]["authority"],
               measured={"expected": len(want), "present": len(set(months)), "missing": len(missing), "outside_range": len(extra)},
               status=gate(not missing and not extra), dataset=ds_id, scope="1981.01–2026.10",
               method="month keys of the file records", note=", ".join(missing[:12]))
    report.add(id=f"inventory.{ds_id}.periods.duplicate", requirement="no duplicate monthly period", threshold=0,
               authority=spec.THRESHOLDS["duplicate_chirps_months"]["authority"], measured=len(dups),
               status=gate(not dups), dataset=ds_id, scope="1981.01–2026.10", method="month keys", note=", ".join(dups))
    need = ("upstream_dataset", "upstream_provider", "upstream_url", "retrieval_provider", "retrieval_url",
            "mirror_published_source_sha256", "mirror_published_source_bytes", "source_sha256_verification", "extraction")
    incomplete = sorted(p for p, r in recs.items() if not isinstance(r.get("chirps"), dict) or any(k not in r["chirps"] for k in need))
    misclaimed = sorted(p for p, r in recs.items()
                        if isinstance(r.get("chirps"), dict)
                        and not str(r["chirps"].get("source_sha256_verification", "")).startswith("MIRROR_PUBLISHED_NOT_LOCALLY_VERIFIED"))
    not_mirror = sorted(p for p, r in recs.items() if "BaobabTech" not in str((r.get("chirps") or {}).get("retrieval_provider", "")))
    report.add(id=f"inventory.{ds_id}.provenance", requirement="every month records upstream + retrieval provenance; "
               "the retrieval provider is identified as the third-party mirror; full-source hashes are NOT claimed as locally verified",
               threshold="100 % / 0 misclaimed", authority="APPROVED (M3 brief §5.B CHIRPS provenance)",
               measured={"records": len(recs), "incomplete": len(incomplete), "full_source_hash_claimed_local": len(misclaimed),
                         "retrieval_provider_not_mirror": len(not_mirror)},
               status=gate(not incomplete and not misclaimed and not not_mirror), dataset=ds_id, scope="550 months",
               method="provenance block fields",
               note="Only 1981.01 has a separately downloaded, locally SHA-256-verified complete source file (acquisition evidence); "
                    "all other full-source hashes are mirror-published.")
    section[f"chirps_periods:{ds_id}"] = {"first": min(months) if months else None, "last": max(months) if months else None,
                                 "count": len(months)}


def _soil_combinations(manifest, report):
    ds_id = "soilgrids_2"
    have = [p for p, r in manifest.get("files", {}).items() if r.get("dataset_id") == ds_id]
    want = {f"soil/soilgrids_2/{spec.COUNTY_SLUG[c]}/{p}_{d}_{s}.tif"
            for c in spec.COUNTIES for p in spec.SOIL_PROPERTIES for d in spec.SOIL_DEPTHS for s in spec.SOIL_STATS}
    missing, extra = sorted(want - set(have)), sorted(set(have) - want)
    report.add(id=f"inventory.{ds_id}.combinations", requirement="3 counties × 7 properties × 6 depths × 2 statistics, complete and unique",
               threshold="252 / 0 missing", authority=spec.THRESHOLDS["missing_soil_combinations"]["authority"],
               measured={"expected": len(want), "present": len(set(have) & want), "missing": len(missing),
                         "unexpected": len(extra), "duplicates": len(have) - len(set(have))},
               status=gate(not missing and not extra and len(have) == len(set(have))), dataset=ds_id,
               scope="Nairobi, Mombasa, Nakuru", method="expected path set", note=", ".join((missing + extra)[:8]))


def _metadata_consistency(manifest, report):
    """Manifest labels that contradict the product. Reported, never repaired by the validator."""
    recs = [r for r in manifest.get("files", {}).values() if r.get("dataset_id") == "copernicus_dem_glo30_public"]
    labels = sorted({str(r.get("source_version")) for r in recs})
    wrong = [l for l in labels if "10 arc-second" in l]
    report.add(id="inventory.copernicus_dem_glo30_public.metadata.resolution_label",
               requirement="manifest source_version states the product's actual resolution (GLO-30: 1 arc-second)",
               threshold="consistent", authority="PRODUCT (GLO-30 = 1 arc-second; the '10' in COG_10 is 1.0 arcsec ×10)",
               measured=labels, status=gate(not wrong), dataset="copernicus_dem_glo30_public", scope="11 file records",
               method="label vs raster pixel size (rasters check: 1/3600°)",
               note="Manifest says '10 arc-second'; the rasters are 1 arc-second. Correct by a reviewed manifest annotation "
                    "(the validator never edits the manifest)." if wrong else "")


def _sources(root: Path, manifest, report, section):
    out = {}
    try:
        gb = json.loads((root / spec.GEOBOUNDARIES_METADATA).read_text())
        out["geoboundaries_ken_adm1"] = {"licence": gb.get("boundaryLicense"), "source": gb.get("boundarySource"),
                                         "boundary_id": gb.get("boundaryID"), "year_represented": gb.get("boundaryYearRepresented"),
                                         "source_update": gb.get("sourceDataUpdateDate"), "build_date": gb.get("buildDate"),
                                         "unit_count": gb.get("admUnitCount")}
    except (OSError, ValueError) as exc:
        report.error("sources.geoboundaries", exc)
    try:
        oc = json.loads((root / spec.OCHA_METADATA).read_text())
        out["ocha_codab_ken"] = {k: oc.get(k) for k in ("provider", "licence", "resource_url", "original_boundary_source_date",
                                                        "boundary_accuracy_review", "resource_last_modified", "local_sha256",
                                                        "resource_size_bytes")}
        arch = root / spec.OCHA_ARCHIVE
        actual = sha256_file(arch) if arch.exists() else None
        report.add(id="inventory.ocha_codab_ken.source_metadata_sha256", requirement="OCHA archive matches the SHA-256 and size in its source_metadata.json",
                   threshold="equal", authority="PRODUCT (acquisition metadata)",
                   measured={"recorded": oc.get("local_sha256"), "actual": actual,
                             "size_recorded": oc.get("resource_size_bytes"), "size_actual": arch.stat().st_size if arch.exists() else None},
                   status=gate(actual == oc.get("local_sha256") and arch.stat().st_size == oc.get("resource_size_bytes")),
                   dataset="ocha_codab_ken", scope=spec.OCHA_ARCHIVE, method="streaming SHA-256")
    except (OSError, ValueError) as exc:
        report.error("sources.ocha", exc)
    has_ocha_record = spec.OCHA_ARCHIVE in manifest.get("files", {})
    report.add(id="inventory.ocha_codab_ken.manifest_record", requirement="the OCHA reference boundary has a manifest record",
               threshold="present", authority="PRODUCT (every acquired input is recorded)", measured=has_ocha_record,
               status=gate(has_ocha_record), dataset="ocha_codab_ken", scope=spec.OCHA_ARCHIVE,
               method="manifest file records",
               note="" if has_ocha_record else "Acquired with source_metadata.json but never registered in manifest.json; "
                    "register it through the acquisition tooling (the validator does not modify the manifest).")
    for ds_id, meta in spec.SOURCES.items():
        o = out.setdefault(ds_id, {})
        o["provider"] = meta["provider"]
        if "licence" in meta and "licence" not in o:
            o["licence"] = meta["licence"]
        if "licence_from_manifest_dataset" in meta:
            o["licence"] = (manifest.get("datasets", {}).get(ds_id) or {}).get(meta["licence_from_manifest_dataset"])
            o["licence_statement"] = (manifest.get("datasets", {}).get(ds_id) or {}).get("licence_statement")
    try:      # WorldCover states its licence in the raster metadata of every tile
        from osgeo import gdal
        tiles = sorted((root / spec.DATASETS["esa_worldcover_2021_v200"]["dir"]).glob("*.tif"))
        lic = sorted({gdal.Open(str(t)).GetMetadataItem("license") or "" for t in tiles})
        out["esa_worldcover_2021_v200"]["licence"] = "; ".join(l for l in lic if l) or None
    except Exception as exc:  # noqa: BLE001
        report.error("sources.worldcover_licence", exc)
    licences_dir = root / "licences"
    out["licences_directory_files"] = sorted(p.relative_to(licences_dir).as_posix() for p in licences_dir.rglob("*")
                                             if p.is_file()) if licences_dir.is_dir() else None
    from . import licences
    wc = out.get("esa_worldcover_2021_v200", {}).get("licence")
    for src in licences.TERMS:
        a = licences.assess(root, src, raster_licences=(wc or "").split("; ") if wc else [])
        out.setdefault(src, {})["licence_assessment"] = a
        report.add(id=f"licence.{src}", requirement="INTERNAL readiness: licence, attribution and usage conditions documented from the "
                   "original provider's terms (stored, checksummed, cited phrases present) and internal engineering use authorised",
                   threshold="evidence complete; standard open licence, or the owner's internal-engineering authorisation for "
                             "material conditions (not a legal approval)", authority="APPROVED (M3 remediation A4; ADR-0008; owner brief §4)",
                   measured={k: a[k] for k in ("licence", "licence_class", "licensor", "retrieval_host", "problems")}
                   | {"evidence_files": len([e for e in a["evidence"] if e.get("file")]),
                      "legal_review": "PENDING", "external_distribution": "PENDING_LEGAL_REVIEW"},
                   status=a["status"], approval_id=a.get("approval_id") or "", dataset=src, scope="licence (internal use)",
                   method="stored provider documents (licences/licence-evidence.json): SHA-256 + phrase check",
                   note="; ".join(a["limitations"] + a["problems"]) + (f" Attribution: {a['attribution']}" if a.get("attribution") else ""))
    report.sections["distribution_clearance"] = {
        "status": "NOT_CLEARED — PENDING_LEGAL_REVIEW",
        "statement": "M3 technical acceptance is not approval for publication, customer export or commercial redistribution of third-party "
                     "source data or derivatives. The owner-handled legal review (ADR-0008) is pending.",
        "sources": {src: licences.distribution(src) for src in licences.TERMS}}
    section["sources"] = out


def _unexpected(root: Path, known: set, report, section):
    """Files in the data root that belong to no expected dataset (classified, not judged)."""
    allowed = {"manifest.json"} | {f"{c['dir']}/{f}" for c in spec.UNMANIFESTED_EXPECTED.values() for f in c["files"]}
    other = []
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(root).as_posix()
        if rel in known or rel in allowed:
            continue
        kind = ("log" if rel.startswith("logs/") else
                "acquisition lock file" if rel.endswith(".lock") and "/" not in rel else
                "provenance copy" if "/_provenance/" in rel else
                "incomplete download (.part) — not an accepted source" if rel.endswith(".part") else
                "documentation" if rel.endswith(".md") else
                "manifest history (preserved original / change record)" if rel.startswith("manifest-history/") else "unclassified")
        other.append({"path": rel, "bytes": p.stat().st_size, "kind": kind})
    empty_dirs = sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_dir() and not any(p.iterdir()))
    unclassified = [o for o in other if o["kind"] == "unclassified"]
    report.add(id="inventory.unexpected_files", requirement="no unclassified file in the data root", threshold=0,
               authority="PRODUCT (inventory hygiene)", measured={"other_files": len(other), "unclassified": len(unclassified),
                                                                  "empty_directories": len(empty_dirs)},
               status=gate(not unclassified), dataset="all", scope="data root", method="directory scan",
               note=f"empty legacy directories: {empty_dirs}" if empty_dirs else "")
    section["other_files"] = other
    section["empty_directories"] = empty_dirs
