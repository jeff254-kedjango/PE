"""The DEVELOPMENT building-identity pathway (the "development tap" of the two-tap rule, Owner direction of
2026-12-17): permanent identities for selected genuine M4 candidate footprints read from the M6 tiles, issued by the
twin's OWN identity authority in a development / test database — so that seeded shops, building markers and
building-linked features can be built and exercised before real-data identities exist.

Nothing here is a second identity authority, and no schema is added. The operation is an orchestration of the
existing architecture, end to end:

    M6 leaf tiles ──► a development ACQUISITION (project-held GeoJSON-lines document of the selected footprints,
                      the genuine geoBoundaries ADM1 file)                              twin/urban/candidates.py
                 ──► the M4 pipeline (sources = project)                                twin/inventory/pipeline.py
                 ──► import as evidence class `artificial_test_fixture`                  twin/identity/importer.py
                 ──► registration under the development policy (scope `test_fixture`)    twin/identity/registration.py
                     = admission.admit(): decision → twin_mint_wsp_id → asset → admission record → geometry version
                 ──► one attribute assertion per identity naming the ORIGINAL candidate  (attribute_assertion)

What a development identity is — and is not
  * a `wsp:building:<ULID>` minted by `twin_mint_wsp_id` through the normal admission, recorded in the issuance
    ledger, with an admission record whose evidence class is `artificial_test_fixture` — the schema's existing
    NON-real class. The database itself then forces `asset.origin_class = 'simulated'` (0007) and refuses the policy
    for real evidence: a development identity can never be, or become, a real-data admission.
  * its geometry is the candidate's footprint AS STORED IN THE TILE (FOOTPRINT_CAVEAT: float32 tile-local positions,
    vertices within 5 mm merged, near-collinear vertices dropped; then the M4 pipeline's own normalisation, a 1e-7
    degree coordinate grid) — a genuine M4 candidate footprint, never an invented one.
  * the M4 `candidate_id` it stands for is kept as provenance (attribute `development_m4_candidate`, and the
    registration report) — never as the identity, never as a `wsp_id`.
  * every decision carries LIMITATION: "development identity for an M4 candidate footprint; not a real-data
    admission".

Idempotent and deterministic: a candidate that already has a development identity in the database is found by its
attribute assertion and is never registered again (same candidate → same identity on every rerun, no duplicates);
only candidates without one enter a new acquisition, whose content (and so its processing run id) is a function of
the selection alone.

Refusals — nothing is written:
  * application level: TWIN_ENV must be stated and must be `development` (production, and an unstated tap, refuse);
  * database level (read in the database, before the first write, and again by the database on every admission):
      - the database carries a development marker (`COMMENT ON DATABASE … IS 'pe-demo-seed:disposable…'` or
        `'pe-demo-seed:development'`) — a production database never does;
      - it holds NO real-data identity evidence: no `real_data` M4 run, no building that is not simulated;
      - the policy is scope `test_fixture`: 0007's decision trigger refuses it for any run that is not an artificial
        fixture, and 0007's admission trigger refuses any origin but `simulated` for such a run.
  * the tileset must be a complete M6 output whose files match its manifest (twin/urban/candidates.py).

    TWIN_ENV=development TWIN_DATABASE_URL=<twin_worker> TWIN_MIGRATION_DATABASE_URL=<twin_migrator> \
    python -m PE.twin.identity.development register --tileset DIR --selection SELECTION.json --work DIR \
        --actor WHO [--boundaries FILE|DIR] [--dry-run] [--out REPORT.json]
    python -m PE.twin.identity.development status

Selection (`pe-development-identity-selection/1`): {"format": …, "tileset_manifest_sha256": …,
"m4_processing_run_id": …, "candidates": [{"candidate_id": …, "county": …, "tile": "<uri in the county>"}, …]}.
The migration credential is used for ONE thing: writing the development policy row when it is missing
(`identity_policy` is reference data no runtime credential can write).
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import shutil
import sys
import time
import zipfile
from pathlib import Path
from typing import Mapping, Optional

SELECTION_FORMAT = "pe-development-identity-selection/1"
REPORT_FORMAT = "pe-development-identity-report/1"
EVIDENCE_CLASS = "artificial_test_fixture"          # the schema's existing non-real evidence class (0006)
POLICY_SCOPE = "test_fixture"                       # … and the only policy scope that may admit it (0007)
POLICY = ("development.m4-candidate-footprint", 1)
POLICY_APPROVAL = ("DEVELOPMENT PATHWAY — not an Owner approval, not an admission policy for real evidence. Scope "
                   "test_fixture: the database refuses it for every run that is not an artificial fixture (0007).")
LIMITATION = "development identity for an M4 candidate footprint; not a real-data admission"
FOOTPRINT_CAVEAT = ("geometry = the M4 representative footprint as stored in the M6 LoD1 leaf tile: float32 tile-local "
                    "positions, vertices within 5 mm (or 4 float32 steps) merged and near-collinear vertices dropped, "
                    "converted to WGS 84 through the tile's absolute transform, then normalised by the M4 pipeline "
                    "like any source footprint (coordinates on its 1e-7 degree grid, about 1 cm) — not the provider "
                    "polygon")
ATTRIBUTE = "development_m4_candidate"
# The database comment that marks a database as one where development data may be written. The same convention as
# the Commerce development-data guard (commerce/core/rls_development.py) and the seeder (dev/seed/safety.py).
DEVELOPMENT_MARKERS = ("pe-demo-seed:disposable", "pe-demo-seed:development")
PROJECT_FILE = "project/footprints/development-m6-candidates.geojsonl.gz"
BOUNDARY_NAMES = ("geoBoundaries-KEN-ADM1.geojson", "geoboundaries-kenya-adm1.geojson")
BOUNDARY_META_NAMES = ("geoBoundaries-KEN-ADM1-metadata.json", "geoBoundaries-KEN-ADM1-metaData.json",
                       "geoboundaries-kenya-adm1-metadata.json")
ADVISORY_LOCK = "twin.identity.development"


class Refused(RuntimeError):
    """The development pathway does not run here. Nothing was written."""


# ---- gates -----------------------------------------------------------------------------------------------------------
def refuse_unless_development(env: Mapping[str, str] = os.environ) -> None:
    """Application level: the tap is the service's existing environment setting, and it must be stated."""
    raw = (env.get("TWIN_ENV") or "").strip().lower()
    if not raw:
        raise Refused("TWIN_ENV is not set: the development identity pathway runs only where the tap is stated "
                      "(TWIN_ENV=development)")
    if raw != "development":
        raise Refused(f"TWIN_ENV={raw}: development identities are never issued outside a development database")


def is_marked(marker: Optional[str]) -> bool:
    m = marker or ""
    return m.startswith(DEVELOPMENT_MARKERS[0]) or m == DEVELOPMENT_MARKERS[1]


DATABASE_FACTS_SQL = """
SELECT (SELECT shobj_description(d.oid, 'pg_database') FROM pg_database d WHERE d.datname = current_database()),
       (SELECT count(*) FROM m4_run r WHERE r.evidence_class = 'real_data'),
       (SELECT count(*) FROM asset a WHERE a.kind = 'building' AND a.origin_class <> 'simulated'),
       (SELECT count(*) FROM identity_admission a JOIN m4_run r ON r.run_no = a.run_no
         WHERE r.evidence_class <> 'artificial_test_fixture'),
       current_database(), session_user
"""


def database_facts(cur) -> dict:
    cur.execute(DATABASE_FACTS_SQL)
    marker, real_runs, real_buildings, real_admissions, name, login = cur.fetchone()
    return {"database": name, "login": login, "marker": marker, "real_data_runs": int(real_runs),
            "buildings_not_simulated": int(real_buildings), "admissions_of_real_evidence": int(real_admissions)}


def refuse_unless_development_database(facts: dict) -> None:
    """Database level: a positive development marker AND no real-data identity evidence."""
    if not is_marked(facts["marker"]):
        raise Refused(f"database {facts['database']} carries no development marker (COMMENT ON DATABASE … IS "
                      f"'{DEVELOPMENT_MARKERS[1]}' or '{DEVELOPMENT_MARKERS[0]}'): development identities are "
                      "issued only in a database marked for development data")
    bad = [f"{k} = {facts[k]}" for k in ("real_data_runs", "buildings_not_simulated", "admissions_of_real_evidence")
           if facts[k]]
    if bad:
        raise Refused(f"database {facts['database']} holds real-data identity evidence ({', '.join(bad)}): "
                      "development identities are never mixed into it")


# ---- the selection and the tiles -------------------------------------------------------------------------------------
def selection_from_plan(plan: dict) -> dict:
    """The selection of a seeder location plan (dev/seed/locations.py): its distinct candidates."""
    seen = {}
    for s in plan["shops"]:
        county, _, uri = s["tile_ref"].partition("/")
        seen.setdefault(s["candidate_id"], {"candidate_id": s["candidate_id"], "county": county, "tile": uri})
    return {"format": SELECTION_FORMAT, "tileset_manifest_sha256": plan["tileset"]["manifest_sha256"],
            "m4_processing_run_id": plan["tileset"]["processing_run_id"],
            "candidates": [seen[c] for c in sorted(seen)]}


def check_selection(doc) -> dict:
    if not isinstance(doc, dict) or doc.get("format") != SELECTION_FORMAT:
        raise Refused(f"not a {SELECTION_FORMAT} document")
    cands = doc.get("candidates")
    if not isinstance(cands, list) or not cands:
        raise Refused("the selection names no candidate")
    seen = set()
    for c in cands:
        if not isinstance(c, dict) or not all(isinstance(c.get(k), str) and c[k] for k in ("candidate_id", "county", "tile")):
            raise Refused("every selected candidate names its candidate_id, county and tile")
        if c["candidate_id"] in seen:
            raise Refused(f"candidate {c['candidate_id'][:60]} is selected twice")
        seen.add(c["candidate_id"])
    return doc


def _ring_json(ring) -> str:
    return "[" + ",".join(f"[{x!r},{y!r}]" for x, y in ring) + "]"


def geometry_json(polys: list) -> str:
    """A MultiPolygon as GeoJSON text with the exact doubles of the tile reader (repr: shortest round-trip)."""
    return ('{"type":"MultiPolygon","coordinates":[' +
            ",".join("[" + ",".join(_ring_json(r) for r in p) + "]" for p in polys) + "]}")


def read_footprints(tileset, selection: dict) -> tuple:
    """(candidate_id → {"county", "tile", "tile_sha256", "geometry": GeoJSON text}, provenance of the tileset).
    Every tile is checked against the manifest on the way (CandidateTiles.read_tile); a candidate that is not in the
    tile the selection names is an error of the selection — refused, never looked up elsewhere."""
    from PE.twin.urban import candidates as C
    try:
        ct = tileset if isinstance(tileset, C.CandidateTiles) else C.CandidateTiles(tileset)
    except C.SourceError as exc:
        raise Refused(f"the M6 output cannot be read: {exc}") from None
    if selection.get("tileset_manifest_sha256") not in (None, ct.manifest_sha256):
        raise Refused("the selection was made on another tileset (manifest SHA-256 differs)")
    by_tile: dict = {}
    for c in selection["candidates"]:
        by_tile.setdefault((c["county"], c["tile"]), []).append(c["candidate_id"])
    transforms = {(county, uri): m for county, uri, m in ct.leaf_tiles(None)}
    out = {}
    for (county, uri), wanted in sorted(by_tile.items()):
        abs_m = transforms.get((county, uri))
        if abs_m is None:
            raise Refused(f"{county}/{uri} is not a leaf tile of the tileset")
        try:
            t = ct.read_tile(county, uri)
            index = {cid: k for k, cid in enumerate(t.table["candidate_id"])}
            missing = [cid for cid in wanted if cid not in index]
            if missing:
                raise Refused(f"{county}/{uri} does not hold candidate {missing[0][:60]}")
            fps = C.footprints(t, abs_m, only={index[cid] for cid in wanted})
        except C.SourceError as exc:
            raise Refused(f"{county}/{uri}: {exc}") from None
        for cid in wanted:
            polys = fps.get(index[cid])
            if not polys:
                raise Refused(f"{county}/{uri}: candidate {cid[:60]} has no footprint in the tile")
            out[cid] = {"county": county, "tile": uri, "tile_sha256": ct.tiles[(county, uri)]["sha256"],
                        "geometry": geometry_json(polys)}
    return out, ct.provenance()


# ---- the development acquisition and its M4 run ----------------------------------------------------------------------
def _boundary_bytes(boundaries: Path) -> tuple:
    """(GeoJSON bytes, metadata bytes or None) of the genuine geoBoundaries KEN ADM1 file: a .geojson file, the
    provider's zip, or a directory holding either."""
    p = Path(boundaries).expanduser()
    if p.is_dir():
        hits = [q for name in BOUNDARY_NAMES for q in (p / name,) if q.is_file()] + sorted(p.glob("*ADM1*all.zip"))
        if not hits:
            raise Refused(f"{p}: no geoBoundaries KEN ADM1 file (…ADM1.geojson or …ADM1-all.zip)")
        meta = next((q.read_bytes() for name in BOUNDARY_META_NAMES for q in (p / name,) if q.is_file()), None)
        data, zmeta = _boundary_bytes(hits[0])
        return data, meta or zmeta
    if not p.is_file():
        raise Refused(f"{p}: the county boundary file does not exist (the genuine geoBoundaries KEN ADM1)")
    if p.suffix == ".zip":
        with zipfile.ZipFile(p) as z:
            names = z.namelist()
            geo = next((n for n in names if n.endswith("ADM1.geojson")), None)
            if geo is None:
                raise Refused(f"{p}: no …ADM1.geojson in the archive")
            meta = next((n for n in names if n.lower().endswith("adm1-metadata.json")), None)
            return z.read(geo), z.read(meta) if meta else None
    meta = next((q.read_bytes() for name in BOUNDARY_META_NAMES for q in (p.parent / name,) if q.is_file()), None)
    return p.read_bytes(), meta


def default_boundaries() -> Path:
    root = Path(os.environ.get("PE_M3_DATA_ROOT", Path.home() / ".local/share/pe-m3-inputs"))
    return root / "boundaries" / "geoboundaries"


def acquisition_key(tileset_sha: str, candidate_ids) -> str:
    doc = {"tileset": tileset_sha, "candidates": sorted(candidate_ids)}
    return hashlib.sha256(json.dumps(doc, sort_keys=True).encode()).hexdigest()[:16]


def build_acquisition(raw: Path, footprints: dict, provenance: dict, boundaries: Path) -> dict:
    """Write the development acquisition under `raw` (deterministic bytes) and return {"lines": {line no:
    candidate_id}, "release"}. The document is a project-held source in the M4 contract; the acquisition manifest
    says what it is."""
    from PE.twin.inventory import raw as RAW
    geo, meta = _boundary_bytes(boundaries)
    (raw / "boundaries").mkdir(parents=True, exist_ok=True)
    (raw / RAW.BOUNDARY_FILE).write_bytes(geo)
    if meta:
        (raw / RAW.BOUNDARY_META).write_bytes(meta)
    path = raw / PROJECT_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    order = sorted(footprints)
    lines = ['{"type":"Feature","properties":{},"geometry":' + footprints[cid]["geometry"] + "}" for cid in order]
    with open(path, "wb") as fh, gzip.GzipFile(filename="", mode="wb", fileobj=fh, mtime=0) as gz:
        gz.write(("\n".join(lines) + "\n").encode())
    release = f"pe-development-identities/m6:{provenance['tileset_manifest_sha256'][:16]}"
    entry = {"source": "project", "tile_id": "development-m6-candidates",
             "counties_intersected": sorted({f["county"] for f in footprints.values()}), "source_url": None,
             "path": PROJECT_FILE, "exists": True, "bytes": path.stat().st_size,
             "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "gzip_integrity": "PASS",
             "source_release": release,
             "document": {"held_by": "the project — DEVELOPMENT identity pathway (twin/identity/development.py)",
                          "what": "footprints of selected M4 candidates as stored in the M6 LoD1 leaf tiles",
                          "m4_processing_run_id": provenance.get("m4_processing_run_id"),
                          "tileset_manifest_sha256": provenance["tileset_manifest_sha256"],
                          "footprint_caveat": FOOTPRINT_CAVEAT, "limitation": LIMITATION,
                          "licence": "internal engineering use only (owner decision D-4 open)"}}
    manifest = {"manifest_version": 1, "generated_utc": "development-pathway (deterministic; no acquisition time)",
                "sources": {"project": "development identity pathway"}, "files": [entry]}
    (raw / RAW.MANIFEST_NAME).write_text(json.dumps(manifest, indent=2, sort_keys=True))
    return {"lines": {n + 1: cid for n, cid in enumerate(order)}, "release": release,
            "file_sha256": entry["sha256"]}


def build_run(work: Path, key: str, footprints: dict, provenance: dict, boundaries: Path, log=print) -> tuple:
    """The M4 run of the development acquisition `key` → (run_dir, lines). A complete run of the same key in the work
    directory is reused (the pipeline is deterministic: the same acquisition gives the same processing run)."""
    from PE.twin.inventory import pipeline
    from PE.twin.inventory.config import RunConfig
    base = Path(work) / f"development-{key}"
    index = base / "development-acquisition.json"
    if index.is_file():
        doc = json.loads(index.read_text())
        run_dir = Path(doc["run_dir"])
        if (run_dir / "run-manifest.json").is_file():
            return run_dir, {int(k): v for k, v in doc["lines"].items()}
    if base.exists():
        shutil.rmtree(base)                              # an interrupted build: start it again from the tiles
    raw = base / "raw"
    raw.mkdir(parents=True)
    acq = build_acquisition(raw, footprints, provenance, boundaries)
    log(f"development identities: M4 pipeline over {len(footprints)} candidate footprint(s)")
    run_dir = pipeline.Run(RunConfig(raw_root=raw, out_root=base / "out", sources=("project",),
                                     crosscheck_boundary=None, memory_limit="1GB", threads=2)).execute()
    tmp = index.with_suffix(".tmp")
    tmp.write_text(json.dumps({"key": key, "run_dir": str(run_dir), "lines": acq["lines"],
                               "release": acq["release"], "file_sha256": acq["file_sha256"]}, sort_keys=True))
    os.replace(tmp, index)
    return Path(run_dir), acq["lines"]


# ---- the database ----------------------------------------------------------------------------------------------------
def existing_identities(cur, m4_processing_run_id: Optional[str]) -> dict:
    """candidate_id → {"wsp_id", "status"} of the development identities already issued for candidates of the M4 run
    (the open assertion of each candidate; the newest if a candidate ever had two)."""
    cur.execute("""SELECT x.value ->> 'candidate_id', s.wsp_id, s.status
                     FROM attribute_assertion x JOIN asset s ON s.asset_uid = x.asset_uid
                    WHERE x.attribute = %s AND x.superseded_at IS NULL
                      AND (%s::text IS NULL OR x.value ->> 'm4_processing_run_id' = %s)
                    ORDER BY x.recorded_at""", (ATTRIBUTE, m4_processing_run_id, m4_processing_run_id))
    return {cid: {"wsp_id": wsp, "status": status} for cid, wsp, status in cur.fetchall()}


def ensure_policy(env: Mapping[str, str] = os.environ) -> str:
    """The development policy (scope test_fixture), written with the MIGRATION credential when it is missing —
    `identity_policy` is reference data no runtime credential can write. Returns 'present' | 'installed'."""
    from sqlalchemy import text

    from PE.twin import db
    refuse_unless_development(env)
    eng = db.migration_engine(env=env)
    try:
        with eng.begin() as c:
            raw = c.connection.cursor()
            refuse_unless_development_database(database_facts(raw))
            if c.execute(text("SELECT 1 FROM identity_policy WHERE policy_id = :p AND policy_version = :v"),
                         {"p": POLICY[0], "v": POLICY[1]}).first():
                return "present"
            c.execute(text("""
                INSERT INTO identity_policy (policy_id, policy_version, scope, title, asset_kind, actor_kinds,
                                             candidate_statuses, max_sources, source_ids, allow_review_required,
                                             min_detection_confidence, cross_source_validation_id, geometry_basis,
                                             approval_ref, approved_at, effective_from, notes)
                SELECT :p, :v, :scope, 'DEVELOPMENT identities for M4 candidate footprints read from the M6 tiles',
                       'building', ARRAY['system'], ARRAY['single_source'], 1, ARRAY['footprints.project_held'], true,
                       NULL, NULL, 'm4_representative_member_geometry', :appr, now(), now(), :notes
                 WHERE COALESCE((SELECT shobj_description(d.oid, 'pg_database') FROM pg_database d
                                  WHERE d.datname = current_database()), '') LIKE ANY (ARRAY[:m0, :m1])"""),
                      {"p": POLICY[0], "v": POLICY[1], "scope": POLICY_SCOPE, "appr": POLICY_APPROVAL,
                       "notes": LIMITATION, "m0": DEVELOPMENT_MARKERS[0] + "%", "m1": DEVELOPMENT_MARKERS[1]})
            if not c.execute(text("SELECT 1 FROM identity_policy WHERE policy_id = :p AND policy_version = :v"),
                             {"p": POLICY[0], "v": POLICY[1]}).first():
                raise Refused("the database refused the development policy (no development marker)")
        return "installed"
    finally:
        eng.dispose()


def policy_present(cur) -> bool:
    cur.execute("SELECT 1 FROM identity_policy WHERE policy_id = %s AND policy_version = %s AND scope = %s",
                (POLICY[0], POLICY[1], POLICY_SCOPE))
    return cur.fetchone() is not None


_MAP_SQL = """
SELECT sr.locator_value, o.record_disposition, v.candidate_id, v.candidate_state, v.wsp_id, v.asset_uid::text,
       v.asset_status, v.resolved_by
  FROM m4_source_occurrence o
  JOIN source_record sr ON sr.source_record_key = o.source_record_key
  LEFT JOIN m4_candidate_member m ON m.run_no = o.run_no AND m.footprint_id = o.footprint_id
  LEFT JOIN v_candidate_resolution v ON v.run_no = m.run_no AND v.candidate_id = m.candidate_id
 WHERE o.run_no = (SELECT run_no FROM m4_run WHERE processing_run_id = %s)
"""


def _record_candidates(engine, rid: str, lines: dict, footprints: dict, provenance: dict, actor: str,
                       details: Optional[dict] = None) -> dict:
    """After the registration: which identity each ORIGINAL candidate now has, and one attribute assertion per
    (identity, original candidate) — in one transaction per page."""
    raw = engine.raw_connection()
    out = {}
    try:
        cur = raw.cursor()
        cur.execute(_MAP_SQL, (rid,))
        rows = cur.fetchall()
        have = existing_identities(cur, provenance.get("m4_processing_run_id"))
        raw.rollback()
        page = []
        for line, disposition, cand, state, wsp, asset_uid, status, how in rows:
            cid = lines.get(int(line))
            if cid is None:
                continue
            if wsp is None:
                d = (details or {}).get(cand) or {}
                why = (f"record {disposition}" if cand is None else
                       f"{d['outcome']}: {d.get('reason')}" if d.get("outcome") else f"candidate state {state}")
                out[cid] = {"outcome": "not_registered", "development_candidate_id": cand, "reason": why}
                continue
            out[cid] = {"outcome": "registered", "wsp_id": wsp, "asset_status": status, "resolved_by": how,
                        "development_candidate_id": cand}
            if cid not in have:
                page.append((asset_uid, cid))
        for lo in range(0, len(page), 500):
            for asset_uid, cid in page[lo:lo + 500]:
                f = footprints[cid]
                value = {"candidate_id": cid, "m4_processing_run_id": provenance.get("m4_processing_run_id"),
                         "tileset_manifest_sha256": provenance["tileset_manifest_sha256"], "county": f["county"],
                         "tile": f["tile"], "tile_sha256": f["tile_sha256"], "development_processing_run_id": rid,
                         "limitation": LIMITATION, "footprint_caveat": FOOTPRINT_CAVEAT, "recorded_by": actor,
                         "note": "the candidate_id is a provenance reference of this development identity — never "
                                 "an identity and never a wsp_id"}
                cur.execute("""
                    INSERT INTO attribute_assertion (asset_uid, attribute, value, unit, provenance_uid, origin_class,
                                                     evidence_state)
                    SELECT a.asset_uid, %s, %s::jsonb, '1', p.provenance_uid, p.origin_class, 'not_applicable'
                      FROM identity_admission a JOIN provenance p ON p.provenance_uid = a.geometry_provenance_uid
                     WHERE a.asset_uid = %s::uuid""", (ATTRIBUTE, json.dumps(value, sort_keys=True), asset_uid))
            raw.commit()
    finally:
        raw.close()
    return out


def register(engine, *, tileset, selection: dict, work: Path, actor: str, boundaries: Optional[Path] = None,
             env: Mapping[str, str] = os.environ, dry_run: bool = False, log=print) -> dict:
    """Give every selected candidate a development identity (see the module docstring). `engine`: the twin runtime
    engine (twin_worker), past the readiness gate. Returns the report; raises Refused (nothing written)."""
    from PE.twin.identity import admission as A
    from PE.twin.identity import importer as I
    from PE.twin.identity import registration as R
    refuse_unless_development(env)
    if not isinstance(actor, str) or not actor.strip():
        raise Refused("the registration names no actor")
    check_selection(selection)
    started = time.monotonic()
    timings: dict = {}
    lock = engine.raw_connection()
    try:
        lcur = lock.cursor()
        facts = database_facts(lcur)
        refuse_unless_development_database(facts)
        lcur.execute("SELECT pg_try_advisory_lock(hashtextextended(%s, 0))", (ADVISORY_LOCK,))
        if not lcur.fetchone()[0]:
            raise Refused("another development registration is in progress in this database")
        lock.commit()
        try:
            t0 = time.monotonic()
            footprints, provenance = read_footprints(tileset, selection)
            timings["read_tiles_s"] = round(time.monotonic() - t0, 2)
            have = existing_identities(lcur, provenance.get("m4_processing_run_id"))
            lock.rollback()
            new = {cid: f for cid, f in footprints.items() if cid not in have}
            results = {cid: {"outcome": "already_registered", "wsp_id": have[cid]["wsp_id"],
                             "asset_status": have[cid]["status"]} for cid in footprints if cid in have}
            report = {"format": REPORT_FORMAT, "dry_run": dry_run, "actor": actor.strip(),
                      "database": {k: facts[k] for k in ("database", "login", "marker")},
                      "tileset": provenance, "evidence_class": EVIDENCE_CLASS, "policy": f"{POLICY[0]}/{POLICY[1]}",
                      "policy_scope": POLICY_SCOPE, "origin_class": "simulated", "limitation": LIMITATION,
                      "footprint_caveat": FOOTPRINT_CAVEAT, "selected": len(footprints),
                      "already_registered": len(results), "to_register": len(new)}
            if new and not dry_run:
                key = acquisition_key(provenance["tileset_manifest_sha256"], new)
                t0 = time.monotonic()
                run_dir, lines = build_run(Path(work), key, new, provenance, boundaries or default_boundaries(), log)
                timings["m4_pipeline_s"] = round(time.monotonic() - t0, 2)
                rid = json.loads((run_dir / "run-manifest.json").read_text())["processing_run_id"]
                t0 = time.monotonic()
                imp = I.import_run(engine, run_dir, evidence_class=EVIDENCE_CLASS, options=I.Options(log=lambda m: None))
                timings["import_s"] = round(time.monotonic() - t0, 2)
                if imp.get("status") != "PASS":
                    raise RuntimeError(f"the development run did not import: {imp.get('status')} {imp.get('outcome')}")
                if not policy_present(lcur):
                    lock.rollback()
                    report["policy_state"] = ensure_policy(env)
                else:
                    lock.rollback()
                    report["policy_state"] = "present"
                t0 = time.monotonic()
                reg = R.register_run(engine, rid, policy_id=POLICY[0], policy_version=POLICY[1], actor=actor.strip(),
                                     detail_limit=len(new) + 10,
                                     reason=f"{LIMITATION} ({provenance.get('m4_processing_run_id')}; "
                                            f"tileset {provenance['tileset_manifest_sha256'][:16]})")
                timings["register_s"] = round(time.monotonic() - t0, 2)
                t0 = time.monotonic()
                results.update(_record_candidates(engine, rid, lines, new, provenance, actor.strip(),
                                                  {d["candidate_id"]: d for d in reg["details"]}))
                timings["record_candidates_s"] = round(time.monotonic() - t0, 2)
                report["development_run"] = {"processing_run_id": rid, "acquisition_key": key,
                                             "import_outcome": imp.get("outcome"),
                                             "registration": {k: reg[k] for k in ("candidates_examined", "outcomes",
                                                                                  "reasons", "by_county",
                                                                                  "identities_created")}}
            for cid in footprints:
                results.setdefault(cid, {"outcome": "would_register" if dry_run else "not_registered",
                                         "reason": None if dry_run else "no source record of the candidate was read"})
            by_county: dict = {}
            for cid, r in results.items():
                cell = by_county.setdefault(footprints[cid]["county"], {})
                cell[r["outcome"]] = cell.get(r["outcome"], 0) + 1
            outcomes: dict = {}
            for r in results.values():
                outcomes[r["outcome"]] = outcomes.get(r["outcome"], 0) + 1
            report.update(outcomes=dict(sorted(outcomes.items())),
                          by_county={k: dict(sorted(v.items())) for k, v in sorted(by_county.items())},
                          candidates={cid: {**results[cid], "county": footprints[cid]["county"],
                                            "tile": footprints[cid]["tile"]} for cid in sorted(results)})
            with engine.connect() as conn:
                report["registry_integrity"] = R.registry_integrity(conn)
                after = database_facts(conn.connection.cursor())
                report["admissions_by_evidence_class"] = {
                    o["evidence_class"]: o["admitted"] for o in A.outcomes(conn)} if not dry_run else None
            report["real_data_admissions"] = after["admissions_of_real_evidence"]
            report["buildings_not_simulated"] = after["buildings_not_simulated"]
            report["seconds"] = round(time.monotonic() - started, 2)
            report["timings"] = timings
            return report
        finally:
            lock.rollback()
            lcur.execute("SELECT pg_advisory_unlock(hashtextextended(%s, 0))", (ADVISORY_LOCK,))
            lock.commit()
    finally:
        lock.close()


def status(conn) -> dict:
    """What the database holds of the development pathway (read-only)."""
    cur = conn.connection.cursor()
    facts = database_facts(cur)
    cur.execute("""SELECT count(DISTINCT x.asset_uid), count(*) FILTER (WHERE s.status = 'active'),
                          count(DISTINCT x.value ->> 'candidate_id')
                     FROM attribute_assertion x JOIN asset s ON s.asset_uid = x.asset_uid
                    WHERE x.attribute = %s AND x.superseded_at IS NULL""", (ATTRIBUTE,))
    n, active, cands = cur.fetchone()
    cur.execute("SELECT count(*) FROM asset_xref x WHERE x.source_id = 'commerce.shop' AND x.valid_to IS NULL "
                "AND EXISTS (SELECT 1 FROM attribute_assertion a WHERE a.asset_uid = x.asset_uid AND a.attribute = %s)",
                (ATTRIBUTE,))
    shops = cur.fetchone()[0]
    return {**facts, "development_marker": is_marked(facts["marker"]), "policy_installed": policy_present(cur),
            "development_identities": int(n), "active": int(active), "candidates_with_identity": int(cands),
            "open_shop_references_on_development_identities": int(shops), "limitation": LIMITATION}


def write_private(path: Path, doc: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=1, sort_keys=True, default=str)
        fh.write("\n")
    os.chmod(path, 0o600)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m PE.twin.identity.development", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    p = sub.add_parser("register", help="issue development identities for the selected M4 candidate footprints")
    p.add_argument("--tileset", required=True, type=Path, help="the complete M6 tile output")
    p.add_argument("--selection", required=True, type=Path, help=f"a {SELECTION_FORMAT} file")
    p.add_argument("--work", required=True, type=Path, help="work directory (the development acquisition and M4 run)")
    p.add_argument("--actor", required=True)
    p.add_argument("--boundaries", type=Path, default=None, help="the genuine geoBoundaries KEN ADM1 file / zip / dir")
    p.add_argument("--dry-run", action="store_true", help="read the tiles and the database; write nothing")
    p.add_argument("--out", type=Path, default=None, help="write the full report (0600) here")
    sub.add_parser("status", help="development identities in the database (read-only)")
    a = ap.parse_args(argv)
    try:
        refuse_unless_development()
        from PE.twin import db
        eng = db.runtime_engine(verify=True, application_name="twin-development-identity")
        try:
            if a.command == "status":
                with eng.connect() as conn:
                    print(json.dumps(status(conn), indent=1, sort_keys=True, default=str))
                return 0
            try:
                selection = json.loads(a.selection.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise Refused(f"selection unreadable: {exc}") from None
            rep = register(eng, tileset=a.tileset, selection=selection, work=a.work, actor=a.actor,
                           boundaries=a.boundaries, dry_run=a.dry_run,
                           log=lambda m: print(m, file=sys.stderr, flush=True))
        finally:
            eng.dispose()
    except Refused as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 3
    if a.out:
        write_private(a.out, rep)
    print(json.dumps({k: v for k, v in rep.items() if k != "candidates"} | ({"out": str(a.out)} if a.out else {}),
                     indent=1, sort_keys=True, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
