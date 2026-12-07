"""Licence and source-documentation EVIDENCE for the M3 sources (Workstream A4).

`fetch` downloads the provider documents into DATA_ROOT/licences/<group>/ (new files only; an existing file is
never overwritten — a changed upstream document is stored under a new dated name) and indexes them in
DATA_ROOT/licences/licence-evidence.json (URL, retrieval time, HTTP metadata, size, SHA-256).

`TERMS` records, per source, what those documents say: licensor (the ORIGINAL provider, distinguished from any
retrieval host or mirror), licence, attribution, redistribution / derivative conditions, and the exact phrases
the validator re-finds in the stored evidence (`must_contain`) — a term is never asserted without its text.
This is a record of the source terms, NOT a legal conclusion: ADR-0008 (legal review) remains OPEN.

TWO SEPARATE STATES (owner decision, M3 final remediation brief §4):

  * INTERNAL technical readiness — the check `licence.<source>` below. It establishes that the source's terms are
    documented from the provider's own evidence and that the owner has authorised internal engineering and private
    database integration (`internal_engineering_use_authorized`). It is NOT a legal approval.
  * EXTERNAL distribution clearance — `distribution(source)`: publication, customer export or commercial
    redistribution. Every source is PENDING_LEGAL_REVIEW until the owner records the outcome of the legal review;
    nothing in this tooling can clear it.

Licence-evidence (internal readiness) status per source (licence.<source>):
  PASS                   original-provider document stored, checksum-verified, phrases found, and the licence
                         is a standard attribution-only open licence;
  PASS_WITH_LIMITATIONS  the terms carry material conditions (custom licence, redistribution limits, indemnity,
                         naming ambiguity, aggregator-only declaration): usable INTERNALLY only under the owner's
                         internal-engineering authorisation (`internal_engineering_use_authorized`); the legal
                         question stays open in `legal_review_id`;
  NOT_VERIFIED           only a third-party / aggregator statement is available;
  BLOCKED                the evidence could not be obtained.
"""
from __future__ import annotations

import hashlib
import json
import re
import urllib.request
import zlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict

INDEX = "licences/licence-evidence.json"

# group/file → URL (documents of the ORIGINAL providers unless marked as a retrieval host)
DOCUMENTS = {
    "copernicus_dem/cdse_cop_dem_collection.html":
        "https://dataspace.copernicus.eu/explore-data/data-collections/copernicus-contributing-missions/collections-description/COP-DEM",
    "copernicus_dem/cdse_ccm_cop_dem_licences.pdf":
        "https://dataspace.copernicus.eu/sites/default/files/media/files/2025-06/copernicus_contributing_mission_data_access_v2_cop_dem_licenses.pdf",
    "copernicus_dem/aws_copernicus_dem_readme.html": "https://copernicus-dem-30m.s3.amazonaws.com/readme.html",
    "copernicus_dem/aws_registry_copernicus_dem.html": "https://registry.opendata.aws/copernicus-dem/",
    "soilgrids/soilgrids_README.md": "https://files.isric.org/soilgrids/latest/data/README.md",
    "soilgrids/soilgrids_checksum.sha256.txt": "https://files.isric.org/soilgrids/latest/data/checksum.sha256.txt",
    "soilgrids/soilgrids_docs_index.html": "https://docs.isric.org/globaldata/soilgrids/index.html",
    "soilgrids/soilgrids_faq_layers.html": "https://docs.isric.org/globaldata/soilgrids/SoilGrids_faqs_01.html",
    "hydrosheds/HydroSHEDS_TechDoc_v1_4.pdf": "https://data.hydrosheds.org/file/technical-documentation/HydroSHEDS_TechDoc_v1_4.pdf",
    "hydrosheds/HydroBASINS_TechDoc_v1c.pdf": "https://data.hydrosheds.org/file/technical-documentation/HydroBASINS_TechDoc_v1c.pdf",
    "hydrosheds/HydroRIVERS_TechDoc_v10.pdf": "https://data.hydrosheds.org/file/technical-documentation/HydroRIVERS_TechDoc_v10.pdf",
    "hydrosheds/hydrosheds_hydrobasins.html": "https://www.hydrosheds.org/products/hydrobasins",
    "hydrosheds/hydrosheds_hydrorivers.html": "https://www.hydrosheds.org/products/hydrorivers",
    "chirps/chc_chirps3.html": "https://www.chc.ucsb.edu/data/chirps3",
    "ocha/hdx_cod_ab_ken_package.json": "https://data.humdata.org/api/3/action/package_show?id=2c0b7571-4bef-4347-9b81-b2174c13f9ef",
}

STANDARD_OPEN = {"CC-BY-4.0", "CC-BY-IGO-3.0", "CC-BY-4.0 / public domain dedication"}

TERMS: Dict[str, dict] = {
    "copernicus_dem_glo30_public": {
        "licensor": "European Space Agency (ESA), Copernicus programme of the European Union",
        "original_provider": "Airbus Defence and Space GmbH (WorldDEM, from TanDEM-X data © DLR e.V.) under Copernicus",
        "retrieval_host": "AWS Open Data bucket copernicus-dem-30m (managed by Sinergise) — a distribution host, not the licensor",
        "dataset": "Copernicus DEM GLO-30 Public (AWS readme/registry: 'comes from Copernicus DEM 2021 release')",
        "licence": "Licence for the use of the Copernicus WorldDEM-30 by the general public (ESA; custom licence)",
        "licence_class": "custom",
        "rights": "reproduction; distribution; communication to the general public; adaptation, modification and combination; "
                  "free of charge, worldwide, without time limit",
        "attribution": "© DLR e.V. 2010-2014 and © Airbus Defence and Space GmbH 2014-2018 provided under COPERNICUS by the "
                       "European Union and ESA; all rights reserved. Modified data: 'produced using Copernicus WorldDEM-30 © DLR "
                       "e.V. 2010-2014 and © Airbus Defence and Space GmbH 2014-2018 provided under COPERNICUS by the European "
                       "Union and ESA; all rights reserved'",
        "conditions": ["distribution must carry the liability notice 'The organisations in charge of the Copernicus programme by "
                       "law or by delegation do not incur any liability for any use of the Copernicus WorldDEM-30'",
                       "no impression of official endorsement", "subsequent users must be bound by the same obligations",
                       "provided 'as is'; the user indemnifies the licensor and provider"],
        "limitations": ["custom (non-standard) licence with mandatory notices and an indemnity",
                        "the licence names 'Copernicus WorldDEM-30', not 'GLO-30 Public'; the identification rests on the link "
                        "chain AWS registry → CDSE COP-DEM collection page → this PDF; the former licence page on "
                        "spacedata.copernicus.eu did not respond (connection timeout) on 2026-11-24"],
        "evidence": ["copernicus_dem/cdse_ccm_cop_dem_licences.pdf", "copernicus_dem/cdse_cop_dem_collection.html",
                     "copernicus_dem/aws_registry_copernicus_dem.html", "copernicus_dem/aws_copernicus_dem_readme.html"],
        "must_contain": {"copernicus_dem/cdse_ccm_cop_dem_licences.pdf": [
                             "This licence concerns the use of the Copernicus WorldDEM-30",
                             "making it available on a free basis for the general public",
                             "adaptation, modification and combination with other data and information",
                             "© DLR e.V. 2010-2014 and © Airbus Defence and Space GmbH 2014-2018 provided under COPERNICUS"],
                         "copernicus_dem/cdse_cop_dem_collection.html": ["GLO-30: 1.0\" (DGED)", "Digital Surface Model (DSM)"],
                         "copernicus_dem/aws_registry_copernicus_dem.html": ["Copernicus DEM 2021 release"]},
        "approval_id": "internal_engineering_use_authorized", "legal_review_id": "licence:copernicus_dem_glo30_public",
    },
    "soilgrids_2": {
        "licensor": "ISRIC — World Soil Information", "original_provider": "ISRIC — World Soil Information",
        "retrieval_host": "files.isric.org (ISRIC's own WebDAV) — native VRTs; maps.isric.org WCS for the historical subsets",
        "dataset": "SoilGrids 2.0 (Code_version v2.0.0; per-layer Outputs_version recorded in each file)",
        "licence": "Creative Commons Attribution 4.0 International (CC-BY 4.0)", "licence_class": "CC-BY-4.0",
        "rights": "share and adapt for any purpose, including commercially, under CC-BY 4.0",
        "attribution": "ISRIC — World Soil Information, SoilGrids 2.0; Poggio, L., de Sousa, L. M., et al. (2021): SoilGrids 2.0: "
                       "producing soil information for the globe with quantified spatial uncertainty, SOIL 7, 217–240",
        "conditions": ["attribution and indication of changes (CC-BY 4.0)"], "limitations": [],
        "evidence": ["soilgrids/soilgrids_README.md", "soilgrids/soilgrids_docs_index.html", "soilgrids/soilgrids_faq_layers.html"],
        "must_contain": {"soilgrids/soilgrids_README.md": ["The SoilGrids maps are publicly available under the [CC-BY 4.0 License]"],
                         "soilgrids/soilgrids_docs_index.html": ["CC-BY 4.0"],
                         "soilgrids/soilgrids_faq_layers.html": ["Conversion factor", "(Q0.95-Q0.05)/Q0.50"]},
        "provider_checksum": {"file": "soilgrids/soilgrids_README.md", "published_in": "soilgrids/soilgrids_checksum.sha256.txt",
                              "name": "README.md"},
    },
    "hydrobasins_africa_v1c": {
        "licensor": "World Wildlife Fund, Inc. (WWF) — HydroSHEDS version 1 License Agreement",
        "original_provider": "WWF with McGill University (HydroSHEDS)", "retrieval_host": "data.hydrosheds.org (provider)",
        "dataset": "HydroBASINS v1c, Africa, levels 01–12 (standard)",
        "licence": "HydroSHEDS version 1 License Agreement (Appendix A, HydroSHEDS Technical Documentation v1.4); HydroBASINS is "
                   "'covered by the same License Agreement'", "licence_class": "custom",
        "rights": "free for non-commercial and commercial use; development (integration into Derivative Works); distribution "
                  "only incorporated into Derivative Works to End Users under an end-user licence at least as protective",
        "attribution": "Exhibit B statement ('This product … incorporates data from the HydroSHEDS version 1 database which is © World "
                       "Wildlife Fund, Inc. (2006-2022) …'); citation Lehner & Grill (2013)",
        "conditions": ["no licensing or distribution as a stand-alone product", "no decompiling / reverse engineering",
                       "indemnification of WWF", "terminates automatically on breach or at WWF's sole discretion",
                       "required attributions (Exhibit B)"],
        "limitations": ["custom licence with redistribution restrictions: raw catchment geometries may not be published "
                        "stand-alone (relevant to M6 delivery and to committing derived geometry)", "termination at WWF's discretion"],
        "evidence": ["hydrosheds/HydroSHEDS_TechDoc_v1_4.pdf", "hydrosheds/HydroBASINS_TechDoc_v1c.pdf", "hydrosheds/hydrosheds_hydrobasins.html"],
        "must_contain": {"hydrosheds/HydroSHEDS_TechDoc_v1_4.pdf": [
                             "LICENSE AGREEMENT THE LICENSED MATERIALS (AS DEFINED BELOW) ARE PROVIDED UNDER THE TERMS OF THIS LICENSE",
                             "In no event shall Licensee license or distribute the Licensed Materials as a stand-alone product",
                             "REQUIRED ATTRIBUTIONS"],
                         "hydrosheds/hydrosheds_hydrobasins.html": ["distributed under the same license agreement as the HydroSHEDS core products"]},
        "approval_id": "internal_engineering_use_authorized", "legal_review_id": "licence:hydrosheds_v1",
    },
    "hydrorivers_africa_v10": {
        "licensor": "World Wildlife Fund, Inc. (WWF) — HydroSHEDS version 1 License Agreement",
        "original_provider": "WWF with McGill University (HydroSHEDS)", "retrieval_host": "data.hydrosheds.org (provider)",
        "dataset": "HydroRIVERS v1.0, Africa",
        "licence": "HydroSHEDS version 1 License Agreement (Appendix A, HydroSHEDS Technical Documentation v1.4); HydroRIVERS is "
                   "'covered by the same License Agreement'", "licence_class": "custom",
        "rights": "as HydroBASINS", "attribution": "Exhibit B statement; citation Lehner & Grill (2013)",
        "conditions": ["as HydroBASINS"],
        "limitations": ["custom licence with redistribution restrictions (as HydroBASINS)"],
        "evidence": ["hydrosheds/HydroSHEDS_TechDoc_v1_4.pdf", "hydrosheds/HydroRIVERS_TechDoc_v10.pdf", "hydrosheds/hydrosheds_hydrorivers.html"],
        "must_contain": {"hydrosheds/HydroRIVERS_TechDoc_v10.pdf": ["HydroRIVERS data are covered by the same License Agreement",
                                                                    "accumulated upstream catchment area exceeds 10 km2"],
                         "hydrosheds/hydrosheds_hydrorivers.html": ["distributed under the same license agreement as the HydroSHEDS core products"]},
        "approval_id": "internal_engineering_use_authorized", "legal_review_id": "licence:hydrosheds_v1",
    },
    "chirps_v3_monthly_m3_extent": {
        "licensor": "Climate Hazards Center, UC Santa Barbara", "original_provider": "Climate Hazards Center (CHC)",
        "retrieval_host": "BaobabTech data-geo mirror — a THIRD-PARTY mirror, not CHC (see the manifest provenance)",
        "dataset": "CHIRPS v3.0 monthly (final)", "licence": "CC-BY 4.0 / public domain dedication (CHC statement)",
        "licence_class": "CC-BY-4.0 / public domain dedication", "rights": "unrestricted with credit",
        "attribution": "Credit the Climate Hazards Center; cite Funk et al. (2026), Sci Data 13, 718", "conditions": ["credit CHC"],
        "limitations": [], "evidence": ["chirps/chc_chirps3.html"],
        "must_contain": {"chirps/chc_chirps3.html": ["CHIRPS3 is in the public domain", "Creative Commons Attribution 4.0"]},
    },
    "ocha_codab_ken": {
        "licensor": "UN OCHA (Field Information Services Section) on the Humanitarian Data Exchange",
        "original_provider": "OCHA; dataset source IEBC (per HDX)", "retrieval_host": "data.humdata.org (OCHA's own platform)",
        "dataset": "COD-AB Kenya (cod-ab-ken), resource ken_admin_boundaries.geojson.zip",
        "licence": "Creative Commons Attribution for Intergovernmental Organisations (CC BY-IGO 3.0)", "licence_class": "CC-BY-IGO-3.0",
        "rights": "share and adapt with attribution", "attribution": "OCHA / HDX; source IEBC",
        "conditions": ["HDX caveat: 'not an official administrative layer from the National authorities'"], "limitations": [],
        "evidence": ["ocha/hdx_cod_ab_ken_package.json"],
        "must_contain": {"ocha/hdx_cod_ab_ken_package.json": ['"license_id": "cc-by-igo"']},
    },
    "esa_worldcover_2021_v200": {
        "licensor": "ESA (WorldCover project consortium)", "original_provider": "ESA WorldCover consortium",
        "retrieval_host": "as acquired (tile metadata carries the licence)", "dataset": "ESA WorldCover 2021 v200",
        "licence": "CC-BY 4.0 (stated in the 'license' metadata item of every acquired tile)", "licence_class": "CC-BY-4.0",
        "rights": "CC-BY 4.0", "attribution": "© ESA WorldCover project 2021 / Contains modified Copernicus Sentinel data (2021) "
                                               "processed by ESA WorldCover consortium (as required by the product)",
        "conditions": ["attribution"], "limitations": [], "evidence": [], "evidence_in_rasters": True,
    },
    "geoboundaries_ken_adm1": {
        "licensor": "NOT ESTABLISHED — geoBoundaries (aggregator) declares the upstream source RCMRD GeoPortal / Africa GeoPortal",
        "original_provider": "RCMRD (per geoBoundaries metadata)", "retrieval_host": "geoBoundaries (William & Mary geoLab) GitHub release",
        "dataset": "geoBoundaries KEN ADM1 gbOpen KEN-ADM1-32016919", "licence": "'Public Domain' as declared in the geoBoundaries metadata",
        "licence_class": "aggregator-declared", "rights": "not established from the original provider",
        "attribution": "geoBoundaries (Runfola et al. 2020); RCMRD", "conditions": [],
        "limitations": ["only the aggregator's declaration is available; RCMRD's own terms were not obtained"],
        "evidence": [], "aggregator_only": True, "approval_id": "internal_engineering_use_authorized", "legal_review_id": "licence:geoboundaries_ken_adm1",
    },
}


def pdf_text(data: bytes) -> str:
    """Text of a PDF's Flate content streams (Tj / TJ operators). Enough to re-find quoted licence phrases."""
    out = []
    for m in re.finditer(rb"stream\r?\n(.*?)\r?\nendstream", data, re.S):
        try:
            d = zlib.decompress(m.group(1))
        except zlib.error:
            continue
        for blk in re.findall(rb"\[(.*?)\]\s*TJ|\((.*?)\)\s*Tj", d, re.S):
            s = b"".join(re.findall(rb"\(((?:\\.|[^\\)])*)\)", blk[0])) if blk[0] else blk[1]
            out.append(s.decode("latin-1"))
        out.append(" ")
    return re.sub(r"\s+", " ", re.sub(r"\\([()\\])", r"\1", "".join(out)))


def html_text(data: bytes) -> str:
    import html
    t = data.decode("utf-8", errors="replace")
    t = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", t)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", t)))


def text_of(path: Path) -> str:
    data = path.read_bytes()
    if path.suffix == ".pdf":
        return pdf_text(data)
    if path.suffix in (".html", ".htm"):
        return html_text(data)
    return re.sub(r"\s+", " ", data.decode("utf-8", errors="replace"))


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def fetch(root: Path) -> dict:
    """Download every document of DOCUMENTS not yet stored. Never overwrites: if a stored file exists it is kept."""
    idx_path = root / INDEX
    idx = json.loads(idx_path.read_text()) if idx_path.exists() else {"format": "pe-m3-licence-evidence/1", "files": {}}
    fetched, kept, errors = [], [], {}
    for rel, url in DOCUMENTS.items():
        p = root / "licences" / rel
        if p.exists() and rel in idx["files"]:
            kept.append(rel)
            continue
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "pe-m3qa/1 (licence evidence)"})
            with urllib.request.urlopen(req, timeout=120) as r:  # nosec B310  # url is a value of the module dict DOCUMENTS above, all https literals; nothing external names it
                data = r.read()
                meta = {"http_status": r.status, "content_type": r.headers.get("Content-Type"),
                        "last_modified": r.headers.get("Last-Modified"), "etag": r.headers.get("ETag"), "final_url": r.geturl()}
        except Exception as exc:     # noqa: BLE001 — recorded as BLOCKED evidence
            errors[rel] = f"{type(exc).__name__}: {exc}"
            continue
        p.parent.mkdir(parents=True, exist_ok=True)
        if p.exists():
            raise RuntimeError(f"{p} exists without an index record: refusing to overwrite")
        p.write_bytes(data)
        idx["files"][rel] = {"url": url, "retrieved_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                             "bytes": len(data), "sha256": _sha(data), **meta}
        fetched.append(rel)
    idx_path.parent.mkdir(parents=True, exist_ok=True)
    idx_path.write_text(json.dumps(idx, indent=1, sort_keys=True) + "\n")
    return {"command": "fetch-licences", "fetched": fetched, "kept": kept, "errors": errors,
            "status": "OK" if not errors else "INCOMPLETE", "summary": {"fetched": len(fetched), "kept": len(kept), "errors": len(errors)}}


def assess(root: Path, source: str, raster_licences=None) -> dict:
    """Licence-evidence status of one source (see module docstring). Pure function of the stored files."""
    t = TERMS[source]
    idx_path = root / INDEX
    idx = json.loads(idx_path.read_text()) if idx_path.exists() else {"files": {}}
    res = {"source": source, **{k: t.get(k) for k in ("licensor", "original_provider", "retrieval_host", "dataset", "licence",
                                                      "licence_class", "rights", "attribution", "conditions", "limitations")},
           "evidence": [], "problems": [], "approval_id": t.get("approval_id")}
    for rel in t.get("evidence", []):
        rec = idx["files"].get(rel)
        p = root / "licences" / rel
        ev = {"file": f"licences/{rel}", "url": rec and rec.get("url"), "retrieved_utc": rec and rec.get("retrieved_utc"),
              "sha256": rec and rec.get("sha256"), "present": p.is_file()}
        if not p.is_file() or not rec:
            res["problems"].append(f"evidence missing: {rel}")
        elif _sha(p.read_bytes()) != rec["sha256"]:
            res["problems"].append(f"evidence checksum mismatch: {rel}")
        else:
            txt = text_of(p)
            missing = [s for s in t.get("must_contain", {}).get(rel, []) if s not in txt]
            ev["phrases_found"] = len(t.get("must_contain", {}).get(rel, [])) - len(missing)
            if missing:
                res["problems"].append(f"{rel}: cited phrase not found: {missing}")
        res["evidence"].append(ev)
    pc = t.get("provider_checksum")
    if pc and not res["problems"]:
        pub = (root / "licences" / pc["published_in"]).read_text().split()
        want = pub[pub.index(pc["name"]) - 1] if pc["name"] in pub else None
        got = _sha((root / "licences" / pc["file"]).read_bytes())
        res["provider_published_checksum"] = {"file": pc["file"], "published": want, "actual": got, "match": want == got}
        if want != got:
            res["problems"].append(f"{pc['file']}: SHA-256 differs from the provider-published checksum")
    if t.get("evidence_in_rasters"):
        lic = sorted(set(raster_licences or []))
        res["evidence"].append({"raster_metadata_license": lic})
        if len(lic) != 1 or not lic[0].startswith("CC-BY 4.0"):
            res["problems"].append(f"raster licence metadata {lic} is not one uniform CC-BY 4.0 statement")
    if t.get("aggregator_only"):
        status = "PASS_WITH_LIMITATIONS"      # usable only if the owner accepts the aggregator's declaration
        res["problems"].append("only an aggregator's licence declaration is available (original provider's terms not obtained)")
    elif any("missing" in p and "evidence" in p for p in res["problems"]):
        status = "BLOCKED"
    elif res["problems"]:
        status = "FAIL"
    elif t["licence_class"] in STANDARD_OPEN or t["licence_class"].startswith("CC-BY"):
        status = "PASS"
    else:
        status = "PASS_WITH_LIMITATIONS"
    res["status"] = status
    return res


# ---- internal use vs external distribution (recorded source wording; no legal determination) -------------------

INTERNAL_USE = {
    "copernicus_dem_glo30_public": {"supporting_clause": "Article 4: 'reproduction; distribution; communication to the General Public; "
                                    "adaptation, modification and combination with other data and information'",
                                    "open_questions": ["whether the 'Copernicus WorldDEM-30' licence text governs the acquired 'GLO-30 Public' tiles "
                                                       "(identification via AWS registry → CDSE page)"]},
    "hydrobasins_africa_v1c": {"supporting_clause": "2.1.1 Development: 'use, reproduce, display, and perform the Licensed Materials to the extent "
                                                    "necessary to integrate the Licensed Materials with Derivative Works'",
                               "open_questions": ["whether storing the catchment polygons in the twin database and deriving processing extents is "
                                                  "'integration with Derivative Works' within 2.1.1",
                                                  "2.1.2 forbids licensing or distributing the Licensed Materials 'as a stand-alone product': any "
                                                  "export of catchment geometry needs legal review"]},
    "hydrorivers_africa_v10": {"supporting_clause": "as HydroBASINS (same HydroSHEDS v1 License Agreement, 2.1.1)",
                               "open_questions": ["as HydroBASINS; reach geometries must not be exported stand-alone"]},
    "geoboundaries_ken_adm1": {"supporting_clause": "geoBoundaries metadata: boundaryLicense 'Public Domain' (aggregator declaration)",
                               "open_questions": ["RCMRD's own terms for the source data were not obtained"]},
}
DISTRIBUTION_NOTES = {
    "copernicus_dem_glo30_public": ["mandatory copyright notice and liability disclaimer on distribution; subsequent users bound; no implied endorsement"],
    "hydrobasins_africa_v1c": ["no stand-alone redistribution; distribution only incorporated in Derivative Works under an EULA at least as "
                               "protective; Exhibit B attribution; indemnity; termination at WWF's discretion"],
    "hydrorivers_africa_v10": ["as HydroBASINS"],
    "soilgrids_2": ["CC-BY 4.0 attribution and indication of changes; ISRIC advises against local / farm-level use"],
    "chirps_v3_monthly_m3_extent": ["credit CHC; retrieved from a third-party mirror (provider terms are CHC's)"],
    "ocha_codab_ken": ["CC BY-IGO 3.0 attribution; HDX caveat: not an official administrative layer"],
    "esa_worldcover_2021_v200": ["CC-BY 4.0 attribution as required by the product"],
    "geoboundaries_ken_adm1": ["licence established only from the aggregator's declaration"],
}


def distribution(source: str) -> dict:
    """External distribution clearance: always PENDING_LEGAL_REVIEW here — only the owner's recorded legal review clears it."""
    t = TERMS[source]
    return {"source": source, "clearance": "PENDING_LEGAL_REVIEW", "legal_review": "pending (owner-handled, ADR-0008)",
            "licence_as_stated": t.get("licence"), "attribution": t.get("attribution"),
            "conditions": t.get("conditions", []), "restrictions": DISTRIBUTION_NOTES.get(source, []),
            "internal_use": INTERNAL_USE.get(source, {"supporting_clause": t.get("rights"), "open_questions": []}),
            "legal_review_id": t.get("legal_review_id", "adr0008_legal_review"),
            "authorised": "internal engineering and private database integration only (internal_engineering_use_authorized); "
                          "no publication, customer export or commercial redistribution"}
