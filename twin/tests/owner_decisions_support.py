"""Shared fixtures of the tests of Owner decisions D-1 and D-2 (approved 4 December 2026) and of the D-3 preparation
(twin/tests/test_identity_owner_decisions.py, test_identity_evaluation.py; dev/m5/d1_d2_demo.py).

EVERYTHING HERE IS SYNTHETIC. The footprints are invented, the runs are built by the M4 pipeline from an invented
acquisition, and no precision, recall or other quality figure derived from them says anything about real buildings.

The acquisition is the M4 / M5.1 fixture plus the scenario footprints below (Mombasa test box, metres from the fixture
origin; 10 × 10 m unless a size is given; G = Google, M = Microsoft, P = project-held — the three source categories of
D-1; every scenario is at least 80 m from every other footprint):

    G_ONLY     G (200,200)                                        one source: Google
    M_ONLY     M (400,200)                                        one source: Microsoft
    P_ONLY     P (600,200)                                        one source: a project-held document
    GM         G (200,400), M (200.5,400)                         two sources agree (IoU 0.90): one group
    GP         G (400,400), P (400.5,400)                         Google and a project-held document agree: one group
    AMB        G 20×10 (600,400), P 20×10 (604,400)               IoU 0.67, centroids 4 m apart: the review band
    ONE2MANY   G 22×10 (800,400) over P (800,400) and P (812,400) one outline over two structures: a conflict
    WRONG      G (200,600)                                        a footprint that turns out to be incorrect
    P_REPL     P 12×10 (230,600)                                  the footprint that replaces WRONG

Project-held footprints are a GeoJSON-lines file `project/footprints/doc-0001.geojsonl.gz`, listed in the acquisition
manifest with source = "project" and its release; the pipeline is run with the fourth source selected.

`release = 2` is a second acquisition: the Google file has one more row and the Microsoft file is re-written (every
Google and Microsoft source-record key changes, as with a new release of a provider), while the project-held file is
byte-identical and keeps its keys. Nothing moved: release 2 describes the SAME buildings again.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import uuid
from pathlib import Path

import pytest
from sqlalchemy import text

from PE.ops.db import privileges as P
from PE.twin.identity import importer as I
from PE.twin.identity import matching as M
from PE.twin.identity import registration as R
from PE.twin.inventory import pipeline
from PE.twin.inventory.config import RunConfig

from . import inventory_fixture as F
from .identity_support import TEST_APPROVAL, add_operation_authority, provision_existing, rows, scalar

MB = "mombasa"
SOURCES4 = ("google", "microsoft", "osm", "project")
G_BOX = {"G_ONLY": (200, 200, 10, 10), "GM": (200, 400, 10, 10), "GP": (400, 400, 10, 10), "AMB": (600, 400, 20, 10),
         "ONE2MANY": (800, 400, 22, 10), "WRONG": (200, 600, 10, 10)}
M_BOX = {"M_ONLY": (400, 200, 10, 10), "GM": (200.5, 400, 10, 10)}
P_BOX = {"P_ONLY": (600, 200, 10, 10), "GP": (400.5, 400, 10, 10), "AMB": (604, 400, 20, 10), "ONE2MANY_1": (800, 400, 10, 10),
         "ONE2MANY_2": (812, 400, 10, 10), "P_REPL": (230, 600, 12, 10)}
BOXES = {"google": G_BOX, "microsoft": M_BOX, "project": P_BOX}
PROJECT_FILE = "project/footprints/doc-0001.geojsonl.gz"
PROJECT_RELEASE = "fixture-doc-0001/2026-12-04"
ACTOR = "test-suite:m7-owner-decisions"


def _extra(release: int = 1) -> dict:
    extra = F.remediation_extra()
    g = [(f"D_{name}", f"6G5XPR00+D{i:03d}", 0.90, F.wkt(F.rect(MB, *box))) for i, (name, box) in enumerate(G_BOX.items())]
    if release == 2:
        g.append(("D_NEW_IN_RELEASE_2", "6G5XPR00+D900", 0.88, F.wkt(F.rect(MB, 1000, 200, 10, 10))))
    extra["google_185"] = list(extra.get("google_185", [])) + g
    extra["ms_202"] = list(extra.get("ms_202", [])) + [F.ms_feature(F.rect(MB, *box)) for box in M_BOX.values()]
    return extra


def add_project_source(raw: Path) -> dict:
    """Place the project-held footprint document in the acquisition and list it in the acquisition manifest — what
    an operator does with a real document. The bytes are deterministic (gzip without a timestamp)."""
    path = raw / PROJECT_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps({"type": "Feature", "properties": {"document": "ARTIFICIAL fixture document doc-0001", "name": name},
                         "geometry": F.geojson_poly(F.rect(MB, *box))}) for name, box in P_BOX.items()]
    with open(path, "wb") as fh, gzip.GzipFile(filename="", mode="wb", fileobj=fh, mtime=0) as gz:
        gz.write(("\n".join(lines) + "\n").encode())
    man_path = raw / "m4-acquisition-manifest.json"
    man = json.loads(man_path.read_text())
    entry = {"source": "project", "tile_id": "doc-0001", "counties_intersected": [MB], "source_url": None, "path": PROJECT_FILE,
             "exists": True, "bytes": path.stat().st_size, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
             "gzip_integrity": "PASS", "source_release": PROJECT_RELEASE,
             "document": {"held_by": "the project (ARTIFICIAL test fixture)", "licence": "fixture — invented geometry"}}
    man["files"].append(entry)
    man["sources"]["project"] = "fixture"
    man_path.write_text(json.dumps(man, indent=2))
    return entry


def build_run(base: Path, name: str, release: int = 1) -> Path:
    raw = base / f"raw-{name}"
    info = F.build_raw(raw, _extra(release))
    add_project_source(raw)
    return pipeline.Run(RunConfig(raw_root=raw, out_root=base / f"out-{name}", crosscheck_boundary=info["crosscheck"],
                                  memory_limit="1GB", threads=2, sources=SOURCES4)).execute()


def install_fixture_copies(db) -> None:
    """The D-1 / D-2 rows of migration 0015, copied with scope `test_fixture` (the database refuses a production
    policy on a fixture run): the SAME rules — sources, statuses, flags, the authorisation basis — under ids that
    start with `test.` and an approval reference that says what they are. And the same two promotions of the matcher
    configuration for the test scope. Written with the migration credential, like the originals."""
    # 0017 installs NO authority for split / physical merge (OD-6 / OD-16 are open) — there is nothing to copy. The
    # fixture scope states a TEST authority so that the mechanism stays exercisable on artificial evidence.
    add_operation_authority(db)
    eng = db.migration_engine()
    with eng.begin() as c:
        c.execute(text("""
            INSERT INTO match_validation (validation_id, scope, match_ruleset_id, label_set_id, metrics, criteria,
                                          independent_reference, approval_ref, approved_at, notes, basis)
            SELECT 'test.' || validation_id, 'test_fixture', match_ruleset_id, label_set_id, metrics, criteria,
                   independent_reference, :a, approved_at, 'ARTIFICIAL copy of ' || validation_id, basis
              FROM match_validation WHERE validation_id LIKE 'owner.d-2.%'"""), {"a": TEST_APPROVAL})
        c.execute(text("""
            INSERT INTO identity_policy (policy_id, policy_version, scope, title, asset_kind, actor_kinds, candidate_statuses,
                                         max_sources, source_ids, allow_review_required, min_detection_confidence,
                                         cross_source_validation_id, geometry_basis, approval_ref, approved_at, effective_from, notes)
            SELECT 'test.' || policy_id, policy_version, 'test_fixture', title, asset_kind, actor_kinds, candidate_statuses,
                   max_sources, source_ids, allow_review_required, min_detection_confidence,
                   'test.' || cross_source_validation_id, geometry_basis, :a, approved_at, effective_from,
                   'ARTIFICIAL copy of ' || policy_id
              FROM identity_policy WHERE policy_id LIKE 'owner.%'"""), {"a": TEST_APPROVAL})
        c.execute(text("""
            INSERT INTO match_config_promotion (scope, action, method_id, config_sha256, approval_ref, approved_at, reason)
            SELECT 'test_fixture', action, method_id, config_sha256, :a, approved_at, 'ARTIFICIAL copy of promotion ' || promotion_seq
              FROM match_config_promotion WHERE scope = 'production' ORDER BY promotion_seq"""), {"a": TEST_APPROVAL})
    eng.dispose()


class D:
    """A twin database with the scenario run(s) imported, and the handles the tests need."""

    def __init__(self, db, runs: dict, scope: str):
        self.db, self.runs, self.scope = db, runs, scope
        self.rid = runs["manifest_a"]["processing_run_id"]
        self.rid2 = runs["manifest_b"]["processing_run_id"]
        self.evidence_class = "real_data" if scope == "production" else "artificial_test_fixture"

    def import_run(self, key: str) -> str:
        eng = self.db.worker()
        try:
            rep = I.import_run(eng, self.runs[key], evidence_class=self.evidence_class, options=I.Options(log=lambda m: None))
        finally:
            eng.dispose()
        assert rep["status"] == "PASS", rep
        return self.runs["manifest_" + key]["processing_run_id"]

    def candidate(self, name: str, source: str, run: str | None = None, *, sources: tuple | None = None) -> str:
        """The candidate of a run that covers the centre of scenario `name` of `source`, with exactly the member
        sources given (default: that one source)."""
        x, y, w, h = BOXES[source][name]
        lon, lat = F.rect(MB, x + w / 2, y + h / 2, 0, 0)[0]
        got = self.rows("""
            SELECT c.candidate_id FROM m4_candidate c JOIN m4_run r USING (run_no)
             WHERE r.processing_run_id = :run AND ARRAY(SELECT unnest(c.member_sources) ORDER BY 1) = CAST(:src AS text[])
               AND ST_Intersects(c.geom, ST_SetSRID(ST_MakePoint(:lon, :lat), 4326))""",
                        run=run or self.rid, src=sorted(sources or (source,)), lon=lon, lat=lat)
        assert len(got) == 1, f"scenario {name}/{source}: {len(got)} candidates with sources {sources or (source,)}"
        return got[0][0]

    def policies(self) -> list:
        with self.db.worker().connect() as c:
            return R.owner_decision_policies(c, self.scope)

    def register(self, run: str | None = None, **kw) -> dict:
        eng = self.db.worker()
        try:
            return R.register_run(eng, run or self.rid, policies=self.policies(), actor=ACTOR, **kw)
        finally:
            eng.dispose()

    def match(self, run: str | None = None, **kw) -> dict:
        eng = self.db.worker()
        try:
            return M.run_matching(eng, run or self.rid, **kw)
        finally:
            eng.dispose()

    def auto_match(self, run: str | None = None, **kw) -> dict:
        eng = self.db.worker()
        try:
            return M.apply_automatic_matches(eng, run or self.rid, actor=ACTOR, **kw)
        finally:
            eng.dispose()

    def wsp(self, candidate_id: str, run: str | None = None):
        return self.scalar("""SELECT v.wsp_id FROM v_candidate_resolution v
                               WHERE v.processing_run_id = :r AND v.candidate_id = :c""", r=run or self.rid, c=candidate_id)

    def scalar(self, sql: str, **kw):
        eng = self.db.superuser()
        try:
            return scalar(eng, sql, **kw)
        finally:
            eng.dispose()

    def rows(self, sql: str, **kw):
        eng = self.db.superuser()
        try:
            return rows(eng, sql, **kw)
        finally:
            eng.dispose()

    def details(self, report: dict) -> dict:
        return {d["candidate_id"]: d for d in report["details"]}


@pytest.fixture(scope="session")
def d_runs(tmp_path_factory):
    """Two synthetic M4 runs with the four sources: A (release 1) and B (release 2 of the same buildings)."""
    base = tmp_path_factory.mktemp("m7-d1d2")
    out = {"base": base, "a": build_run(base, "a"), "b": build_run(base, "b", release=2)}
    for k in ("a", "b"):
        out["manifest_" + k] = json.loads((Path(out[k]) / "run-manifest.json").read_text())
    return out


def _template(cluster, d_runs, scope: str):
    from .conftest import TwinDB, provision
    name = f"twin_d1d2_{scope[:4]}_" + uuid.uuid4().hex[:8]
    provision(cluster, name)
    db = TwinDB(cluster, name, P.TWIN)
    db.migrate()
    d = D(db, d_runs, scope)
    d.import_run("a")
    if scope == "test_fixture":
        install_fixture_copies(db)
    return db


@pytest.fixture(scope="session")
def d_fixture_template(cluster, d_runs):
    """Run A imported as an artificial fixture, with the test-scope copies of the D-1 / D-2 rows."""
    db = _template(cluster, d_runs, "test_fixture")
    yield db
    cluster.admin(f'DROP DATABASE IF EXISTS "{db.name}" WITH (FORCE)')


@pytest.fixture(scope="session")
def d_production_template(cluster, d_runs):
    """The PRODUCTION path in a disposable database: the artificial run A is LABELLED real_data for these tests only,
    so that the rows migration 0015 installed — and nothing a test added — decide what happens."""
    db = _template(cluster, d_runs, "production")
    yield db
    cluster.admin(f'DROP DATABASE IF EXISTS "{db.name}" WITH (FORCE)')


def _clone(cluster, template, d_runs, scope):
    from .conftest import TwinDB
    name = "twin_d_" + uuid.uuid4().hex[:10]
    cluster.admin(f'CREATE DATABASE "{name}" TEMPLATE "{template.name}"')
    provision_existing(cluster, name)
    return D(TwinDB(cluster, name, P.TWIN), d_runs, scope)


@pytest.fixture
def dfix(cluster, d_fixture_template, d_runs) -> D:
    d = _clone(cluster, d_fixture_template, d_runs, "test_fixture")
    yield d
    cluster.admin(f'DROP DATABASE IF EXISTS "{d.db.name}" WITH (FORCE)')


@pytest.fixture
def dprod(cluster, d_production_template, d_runs) -> D:
    d = _clone(cluster, d_production_template, d_runs, "production")
    yield d
    cluster.admin(f'DROP DATABASE IF EXISTS "{d.db.name}" WITH (FORCE)')


__all__ = ["ACTOR", "BOXES", "D", "MB", "PROJECT_FILE", "PROJECT_RELEASE", "d_fixture_template", "d_production_template", "d_runs",
           "dfix", "dprod", "install_fixture_copies", "text"]
