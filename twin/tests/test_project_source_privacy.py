"""Project-held footprint documents (M4 source `project`, `footprints.project_held`; Owner decision D-1) and privacy.

A project-held document is whatever the project holds: besides a footprint it may carry an owner's name, a phone
number, an e-mail address, an identity number or free-text notes. The project data contract keeps the GEOMETRY and
the attributes the source record names — `height` and `confidence`, as numbers (twin/inventory/ingest.py
PROJECT_RETAINED_PROPERTIES; who holds the document, its licence and release are recorded per FILE in the acquisition
manifest). This test runs a SYNTHETIC document full of invented personal data through every place a project-held
record goes — the M4 run (every parquet, report, manifest and log file), the twin import (every table), admission,
the API, the 3D tiles and the logs — and finds none of it anywhere.

Before pipeline 1.3.1 the reader copied `properties` verbatim into source_occurrences (→ m4_source_occurrence,
source_record, v_source_record, readable by every API credential) and a rejected line verbatim (300 characters) into
rejected_records (→ m4_rejected_record): this test fails there and lists those places.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import logging
from pathlib import Path

import duckdb
import pytest
from sqlalchemy import text

from PE.twin.inventory import pipeline
from PE.twin.inventory.config import RunConfig
from PE.twin.tiles3d import builder

from . import inventory_fixture as F
from . import tiles3d_support as S
from .api_support import Api, keys  # noqa: F401
from .owner_decisions_support import (MB, P_BOX, PROJECT_FILE, PROJECT_RELEASE, SOURCES4, D, _extra, install_fixture_copies)

# Invented, and labelled so. Each value is distinctive enough that finding it anywhere is a finding.
SECRETS = {"owner name": "Synthetic Ownername Zq7xv", "phone": "+254700913377", "email": "zq7xv.owner@example.invalid",
           "national id": "NID-31415926-ZQ7XV", "notes": "SYNTHETIC private note zq7xv: tenant details",
           "nested contact": "zq7xv-nested-contact", "geometry member": "zq7xv-geometry-member",
           "unparseable line": "zq7xv-broken-line", "non-numeric height": "zq7xv-height-text"}
PERSONAL = {"owner_name": SECRETS["owner name"], "owner_phone": SECRETS["phone"], "email": SECRETS["email"],
            "national_id": SECRETS["national id"], "notes": SECRETS["notes"], "contact": {"phone": SECRETS["nested contact"]}}


def needles() -> dict:
    out = {}
    for k, v in SECRETS.items():
        out[k] = (v.encode(), v.lower().encode(), v.encode().hex().encode())   # as text, lower-cased, and hex (bytea)
    return out


def leaks(where: str, blob: bytes) -> list[tuple[str, str]]:
    low = blob.lower()
    return [(where, k) for k, forms in needles().items() if any(f.lower() in low for f in forms)]


def write_document(raw: Path) -> dict:
    """The acquisition's project-held document: every scenario footprint of the D-1 fixture with personal data in its
    properties, plus three records a reader must reject without echoing them."""
    lines = []
    for i, (name, box) in enumerate(P_BOX.items()):
        props = {"document": "ARTIFICIAL fixture document doc-0001", "name": name, **PERSONAL}
        if name == "P_ONLY":
            props.update(height=7.5, confidence=0.8)                                # the contracted attributes
        if name == "GP":
            props.update(height=SECRETS["non-numeric height"])                      # an allowed key, a value that is not a number
        geometry = F.geojson_poly(F.rect(MB, *box))
        if name == "AMB":
            geometry = {**geometry, "owner": SECRETS["geometry member"]}            # a member inside the geometry object
        lines.append(json.dumps({"type": "Feature", "properties": props, "geometry": geometry}))
    lines.append('{"type": "Feature", "properties": {"owner_name": "' + SECRETS["unparseable line"] + '", "phone": "' + SECRETS["phone"])
    lines.append(json.dumps({"type": "Feature", "properties": PERSONAL, "geometry": None}))
    lines.append(json.dumps({"type": "Feature", "properties": PERSONAL, "geometry": {"type": "Polygon", "coordinates": "x"}}))
    path = raw / PROJECT_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as fh, gzip.GzipFile(filename="", mode="wb", fileobj=fh, mtime=0) as gz:
        gz.write(("\n".join(lines) + "\n").encode())
    man_path = raw / "m4-acquisition-manifest.json"
    man = json.loads(man_path.read_text())
    man["files"].append({"source": "project", "tile_id": "doc-0001", "counties_intersected": [MB], "source_url": None,
                         "path": PROJECT_FILE, "exists": True, "bytes": path.stat().st_size,
                         "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "gzip_integrity": "PASS",
                         "source_release": PROJECT_RELEASE,
                         "document": {"held_by": "the project (ARTIFICIAL test fixture)", "licence": "fixture — invented geometry"}})
    man["sources"]["project"] = "fixture"
    man_path.write_text(json.dumps(man, indent=2))
    return {"lines": len(lines)}


def scan_tree(root: Path) -> tuple[list, int]:
    found, n = [], 0
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        n += 1
        blob = p.read_bytes()
        if p.suffix == ".parquet":
            con = duckdb.connect()
            try:
                blob += "\n".join(map(str, con.execute("SELECT * FROM read_parquet(?)", [str(p)]).fetchall())).encode()
            finally:
                con.close()
        elif p.suffix == ".gz":
            blob += gzip.decompress(blob)
        found += leaks(str(p.relative_to(root)), blob)
    return found, n


class _Ops:
    def __init__(self, db):
        self.db = db

    def worker(self):
        return self.db.worker()


def test_nothing_personal_in_a_project_held_document_reaches_any_output(tmp_path, new_twin, keys, caplog):  # noqa: F811
    caplog.set_level(logging.DEBUG)
    found: list = []
    raw, out = tmp_path / "raw", tmp_path / "m4"
    info = F.build_raw(raw, _extra(1))
    write_document(raw)
    run_dir = Path(pipeline.Run(RunConfig(raw_root=raw, out_root=out, crosscheck_boundary=info["crosscheck"], memory_limit="1GB",
                                          threads=2, sources=SOURCES4)).execute())
    manifest = json.loads((run_dir / "run-manifest.json").read_text())

    # 1. the M4 run: every file it wrote (parquet read back as values, reports, manifests, its own log)
    got, files = scan_tree(run_dir)
    found += got
    assert files > 20 and (run_dir / "logs" / "run.log").exists()

    # 2. the twin: import (every table, as the superuser reads it), D-1 admission of the project-held footprints
    db = new_twin()
    d = D(db, {"a": run_dir, "manifest_a": manifest, "manifest_b": manifest}, "test_fixture")
    d.import_run("a")
    install_fixture_copies(db)
    rep = d.register()
    su = db.superuser()
    try:
        tables = [t for (t,) in su.connect().execute(text(
            "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'public' "
            "AND c.relkind IN ('r', 'v') AND NOT EXISTS (SELECT 1 FROM pg_depend x WHERE x.objid = c.oid AND x.deptype = 'e') ORDER BY 1"))]
        for t in tables:
            with su.connect() as c:
                body = c.execute(text(f"SELECT coalesce(string_agg(to_jsonb(x)::text, E'\\n'), '') FROM {t} x")).scalar()
            found += leaks(f"twin table {t}", body.encode())
        project_wsp = [w for (w,) in su.connect().execute(text("""
            SELECT DISTINCT s.wsp_id FROM asset s JOIN asset_xref x USING (asset_uid) WHERE x.source_id = 'footprints.project_held'"""))]
        occ_props = [p for (p,) in su.connect().execute(text("""
            SELECT DISTINCT r.source_properties FROM source_record r JOIN source_file f USING (file_no)
              JOIN source_release sr USING (release_no) WHERE sr.source_id = 'footprints.project_held'"""))]
        cands = [(r, c) for r, c in su.connect().execute(text("""
            SELECT r.processing_run_id, c.candidate_id FROM m4_candidate c JOIN m4_run r USING (run_no)
             WHERE 'project' = ANY (c.member_sources)"""))]
    finally:
        su.dispose()

    # 3. the API, as a reviewer (who sees the most): every route of a project-held building and its candidates
    api = Api(_Ops(db), keys)
    try:
        bodies = []
        for w in project_wsp:
            for path in ("", "/xrefs", "/geometry-versions", "/lineage", "/attributes", "/hierarchy", "/observations", "/adjudications"):
                r = api.client.get(f"/v1/assets/{w}{path}", headers=api.staff())
                assert r.status_code == 200, (path, r.text)
                bodies.append((f"API {path or '/'} of {w}", r.content))
        for run_id, cand in cands:
            r = api.client.get(f"/v1/candidates/{run_id}/{cand}", headers=api.staff())
            assert r.status_code == 200, r.text
            bodies.append((f"API candidate {cand}", r.content))
        lon, lat = F.rect(MB, 600, 200, 0, 0)[0]
        bodies.append(("API spatial", api.client.get("/v1/assets", headers=api.user(), params={"lon": lon, "lat": lat, "radius_m": 900}).content))
        for where, body in bodies:
            found += leaks(where, body)
    finally:
        api.close()

    # 4. the 3D tiles of the run (glTF + EXT_structural_metadata, tilesets, manifests) and the builder's log
    tile_log: list = []
    builder.build(run_dir, tmp_path / "tiles", S.write_grids(tmp_path / "elevation"), counties=(MB,), workers=1, max_per_tile=6,
                  parent_keep=3, geoid_dir=S.write_geoid(tmp_path / "geoid"), log=tile_log.append)
    got, tiles = scan_tree(tmp_path / "tiles")
    found += got + leaks("3D tiles builder log", "\n".join(map(str, tile_log)).encode())
    assert tiles > 3

    # 4b. (M7 post-checkpoint) the downstream boundaries steps 3 – 4 did not reach: the identity map exported from the
    #     registry, the 3D output built WITH the admitted project-held identities (wsp_id / building_ref metadata,
    #     manifest, journal, build report), that output AS THE API SERVES IT (scene description, every tileset, every
    #     tile as GLB and in its wire form), and the API routes of step 3's buildings that were not read there:
    #     the GeoJSON search, reference resolution, match proposals and the review queue
    d.match()
    eng = db.api()
    try:
        with eng.connect() as conn:
            from PE.twin.tiles3d import identity as tile_identity
            map_doc, map_stats = tile_identity.export_from_registry(conn, d.rid, "test", "disposable test registry (SYNTHETIC)")
            conn.rollback()
            xref_keys = [tuple(r) for r in conn.exec_driver_sql(
                "SELECT source_id, external_id FROM asset_xref WHERE source_id = 'footprints.project_held' ORDER BY 2")]
    finally:
        eng.dispose()
    (tmp_path / "identity-map.json").write_text(json.dumps(map_doc))
    found += leaks("3D identity map", json.dumps(map_doc).encode())
    id_log: list = []
    builder.build(run_dir, tmp_path / "tiles-id", S.write_grids(tmp_path / "elevation-id"), counties=(MB,), workers=1,
                  max_per_tile=6, parent_keep=3, subtree_max_tiles=3, identity_map=tmp_path / "identity-map.json",
                  geoid_dir=S.write_geoid(tmp_path / "geoid-id"), log=id_log.append)
    got, id_files = scan_tree(tmp_path / "tiles-id")
    found += got + leaks("3D tiles (with identities) builder log", "\n".join(map(str, id_log)).encode())
    id_rows = S.table_rows(tmp_path / "tiles-id")
    project_in_tiles = {r["wsp_id"] for r in id_rows.values() if r.get("wsp_id") and r["canonical_source"] == "project"}
    api = Api(_Ops(db), keys, env={"TWIN_TILES3D_ROOT": str(tmp_path / "tiles-id")})
    try:
        from PE.twin.tiles3d import wire
        user, staff = api.user(), api.staff()
        served = [("API /v1/3d", api.client.get("/v1/3d", headers=user))]
        tile_manifest = S.manifest(tmp_path / "tiles-id")
        paths = ["tileset.json"]
        for county, cm in sorted(tile_manifest["counties"].items()):
            if cm["tiles"]:
                paths += [f"{county}/tileset.json"] + [f"{county}/{t['uri']}" for t in cm["tilesets"] + cm["tiles"]]
        for path in paths:
            served.append((f"API 3D {path}", api.client.get(f"/v1/3d/tiles/{path}", headers=user)))
            if path.endswith(".glb"):
                r = api.client.get(f"/v1/3d/tiles/{path}", headers={**user, "Accept-Encoding": "gzip", "Accept": wire.MEDIA_TYPE})
                assert r.status_code == 200, (path, r.text)
                found += leaks(f"API 3D {path} (wire form, decoded)",
                               wire.decode(r.content) if r.headers["content-type"] == wire.MEDIA_TYPE else r.content)
        lon, lat = F.rect(MB, 605, 205, 0, 0)[0]                                      # inside P_ONLY
        served.append(("API search", api.client.post("/v1/assets/search", headers=user, json={
            "geometry": {"type": "Point", "coordinates": [lon, lat]}, "radius_m": 400, "status": "any"})))
        for source_id, external_id in xref_keys:
            served.append((f"API xref resolve {external_id}", api.client.get(
                "/v1/xrefs/resolve", headers=staff, params={"source_id": source_id, "external_id": external_id})))
        proposals = api.client.get("/v1/match-proposals", headers=staff, params={"state": "any"})
        served += [("API match proposals", proposals), ("API review queue", api.client.get("/v1/review-queue", headers=staff))]
        for p in proposals.json()["items"]:
            served.append((f"API proposal {p['proposal_uid']}", api.client.get(f"/v1/match-proposals/{p['proposal_uid']}", headers=staff)))
        for where, r in served:
            assert r.status_code == 200, (where, r.text)
            found += leaks(where, r.content) + leaks(where + " (headers)", "\n".join(f"{k}: {v}" for k, v in r.headers.items()).encode())
    finally:
        api.close()
    # the coverage is real: project-held buildings ARE in those tiles under their identities, and were resolved
    assert id_files > 3 and map_stats["pairs"] >= 1 and project_in_tiles and project_in_tiles <= set(project_wsp)
    assert xref_keys and proposals.json()["count"] >= 1 and len(served) > len(paths) + 3 + len(xref_keys)

    # 5. every log record of the whole test (pipeline, importer, registration, API, audit events)
    found += leaks("log records", "\n".join(r.getMessage() for r in caplog.records).encode())

    assert found == [], "personal data of a project-held document found in: " + "; ".join(f"{w} [{k}]" for w, k in found)

    # what the contract keeps is kept: the geometry (admitted identities), the height and the confidence as numbers
    assert project_wsp and rep["identities_created"] >= 1 and cands
    assert '{"height":7.5,"confidence":0.8}' in occ_props
    assert all(set(json.loads(p)) == {"height", "confidence"} for p in occ_props if p), occ_props
    con = duckdb.connect()
    try:
        rej = con.execute("SELECT exclusion_reason, raw_excerpt FROM read_parquet(?) WHERE source_key = 'project' ORDER BY 1",
                          [str(run_dir / "diagnostics" / "rejected_records.parquet")]).fetchall()
        occ = con.execute("SELECT count(*) FROM read_parquet(?)",
                          [str(run_dir / "inventory" / "source_occurrences" / "source=project" / "occurrences.parquet")]).fetchone()[0]
    finally:
        con.close()
    assert len(rej) == 3 and all("not retained" in (x or "") for _, x in rej), rej      # rejected, and said so — not echoed
    assert occ == len(P_BOX) + 3
    assert pytest.approx(7.5) in [r[0] for r in duckdb.connect().execute(
        "SELECT source_height_m FROM read_parquet(?) WHERE source_height_m IS NOT NULL",
        [str(run_dir / "inventory" / "source_occurrences" / "source=project" / "occurrences.parquet")]).fetchall()]
