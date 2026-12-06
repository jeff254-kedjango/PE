"""Shared fixtures of the M5.2 identity-operations tests (registration, matching, adjudication, lifecycle,
hierarchy, API).

EVERYTHING HERE IS SYNTHETIC. The runs are built by the M4 pipeline from an invented acquisition (the M4 / M5.1
fixture plus the scenario footprints below), imported as `artificial_test_fixture`, and admitted under policies of
scope `test_fixture` (the database refuses to use them on real evidence). The scenarios establish that the
implementation behaves correctly for the cases they represent; they are NOT evidence of matching quality on real
buildings and no precision, recall or stability figure is derived from them.

Scenario footprints (Nairobi test box, metres from the fixture origin; G = Google, M = Microsoft; 10 × 10 m unless
a size is given). Each scenario is at least 80 m from every other footprint:

    SPLIT     G 22×10 at (300,1450) over M (300,1450) and M (312,1450)     one footprint covering two structures
    MERGE     G (500,1450), G (512,1450) under M 22×10 at (500,1450)       two structures under one footprint
    DUP       G 20×10 at (700,1450), M 20×10 at (704,1450)                 IoU 0.67, centroids 4 m apart: review band
    SAME      G 20×10 at (900,1450), M 20×10 at (904,1450) height 6 m      as DUP; used for 'same' and 'different'
    FAR       G (1100,1450)                                                isolated; its geometry changes in release 2
    ADJACENT  G (0,1550), M (10,1550)                                      share an edge: no overlapping area
    MARGINAL  G (100,1550), M (109,1550)                                   a 1 m strip in common: distinct band

`release = 2` is a second acquisition: the Google file has new content (FAR is refined to 12×10 and one building
is added) and the Microsoft file is re-written with the same features (its bytes differ: the gzip header) — so
every Google and Microsoft source-record key changes, as with a real new release or re-download of a source —
while the OSM extract is byte-identical and keeps its keys.
"""
from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest
from sqlalchemy import text

from PE.ops.db import privileges as P
from PE.twin.identity import admission as A
from PE.twin.identity import importer as I
from PE.twin.inventory.config import Params

from . import inventory_fixture as F
from .identity_support import add_operation_authority, add_policy, add_validation, build_m4_run, provision_existing, rows, scalar

N = "nairobi"
SCENARIO = {  # name: (x, y, w, h) of the Google footprint, the anchor of the scenario
    "SPLIT": (300, 1450, 22, 10), "MERGE_A": (500, 1450, 10, 10), "MERGE_B": (512, 1450, 10, 10), "DUP": (700, 1450, 20, 10),
    "SAME": (900, 1450, 20, 10), "FAR": (1100, 1450, 10, 10), "ADJACENT": (0, 1550, 10, 10), "MARGINAL": (100, 1550, 10, 10)}
MS_SCENARIO = {"SPLIT_1": (300, 1450, 10, 10), "SPLIT_2": (312, 1450, 10, 10), "MERGE": (500, 1450, 22, 10),
               "DUP": (704, 1450, 20, 10), "SAME": (904, 1450, 20, 10), "ADJACENT": (10, 1550, 10, 10),
               "MARGINAL": (109, 1550, 10, 10)}
SYSTEM_POLICY = ("test.ws1-system", 1)        # system: single- and multi-source candidates, flagged ones included
STRICT_POLICY = ("test.ws1-strict", 1)        # system: unflagged single-source candidates only (the shape of D-1)
REVIEWER_POLICY = ("test.ws1-reviewer", 1)    # reviewer decisions only: what a successor identity is created under
REVIEWER = {"reviewer_subject": "weespas-user-0042", "reviewer_role": "staff",
            "authorization_evidence": {"authority": "TEST FIXTURE — no Weespas session was involved", "role_source": "fixture"}}


def ws1_extra(release: int = 1) -> dict:
    extra = F.remediation_extra()
    sq = lambda x, y, w=10, h=10: F.rect(N, x, y, w, h)   # noqa: E731
    g = [(f"W_{name}", f"6GCRPR00+W{i:03d}", 0.90, F.wkt(sq(*box))) for i, (name, box) in enumerate(SCENARIO.items())]
    if release == 2:
        g = [(n, pc, c, F.wkt(sq(1100, 1450, 12, 10)) if n == "W_FAR" else w) for n, pc, c, w in g]
        g.append(("W_NEW_IN_RELEASE_2", "6GCRPR00+W900", 0.88, F.wkt(sq(1300, 1450))))
    ms = [F.ms_feature(sq(*box), height=6.0 if name == "SAME" else None) for name, box in MS_SCENARIO.items()]
    extra["google_183"] = list(extra.get("google_183", [])) + g
    extra["ms_102"] = list(extra.get("ms_102", [])) + ms
    return extra


def point(box) -> tuple[float, float]:
    """lon, lat of the centre of a scenario box."""
    x, y, w, h = box
    ring = F.rect(N, x + w / 2, y + h / 2, 0, 0)
    return ring[0]


class Ops:
    """A twin database with the scenario run(s) imported, and the handles the tests need."""

    def __init__(self, db, runs: dict):
        self.db, self.runs = db, runs
        self.rid = runs["manifest_a"]["processing_run_id"]

    def worker(self):
        return self.db.worker()

    def import_run(self, key: str) -> str:
        eng = self.db.worker()
        try:
            rep = I.import_run(eng, self.runs[key], evidence_class="artificial_test_fixture", options=I.Options(log=lambda m: None))
        finally:
            eng.dispose()
        assert rep["status"] == "PASS", rep
        return self.runs["manifest_" + key]["processing_run_id"]

    def candidate(self, name: str, source: str = "google", run: str | None = None) -> str:
        """The candidate of a run whose only source is `source` and whose geometry covers the scenario's centre."""
        box = (SCENARIO if source == "google" else MS_SCENARIO)[name]
        lon, lat = point(box)
        eng = self.db.worker()
        try:
            got = rows(eng, """
                SELECT c.candidate_id FROM m4_candidate c JOIN m4_run r USING (run_no)
                 WHERE r.processing_run_id = :run AND c.member_sources = ARRAY[:src]
                   AND ST_Intersects(c.geom, ST_SetSRID(ST_MakePoint(:lon, :lat), 4326))""",
                       run=run or self.rid, src=source, lon=lon, lat=lat)
        finally:
            eng.dispose()
        assert len(got) == 1, f"scenario {name}/{source}: {len(got)} candidates"
        return got[0][0]

    def admit(self, candidate_id: str, *, run: str | None = None, policy=SYSTEM_POLICY, actor_kind: str = "system"):
        eng = self.db.worker()
        try:
            return A.admit(eng, processing_run_id=run or self.rid, candidate_id=candidate_id, policy_id=policy[0],
                           policy_version=policy[1], idempotency_key=f"test:{run or self.rid}:{candidate_id}", actor="test",
                           actor_kind=actor_kind, reason="synthetic scenario")
        finally:
            eng.dispose()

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

    def proposal(self, *, candidate_id: str | None = None, a_wsp: str | None = None, b_wsp: str | None = None) -> dict:
        """The latest proposal of a candidate and an asset, or of two assets (in either order)."""
        got = self.rows("""
            SELECT to_jsonb(p) || jsonb_build_object('state', v.state, 'b_wsp_id', sb.wsp_id, 'a_wsp_id', sa.wsp_id)
              FROM match_proposal p JOIN v_match_proposal_state v USING (proposal_uid)
              JOIN asset sb ON sb.asset_uid = p.b_asset_uid LEFT JOIN asset sa ON sa.asset_uid = p.a_asset_uid
             WHERE (CAST(:c AS text) IS NULL OR p.candidate_id = :c)
               AND (CAST(:a AS text) IS NULL OR :a IN (sa.wsp_id, sb.wsp_id))
               AND (CAST(:b AS text) IS NULL OR :b IN (sa.wsp_id, sb.wsp_id))
             ORDER BY p.proposal_seq DESC LIMIT 1""", c=candidate_id, a=a_wsp, b=b_wsp)
        assert got, f"no proposal for candidate {candidate_id} / assets {a_wsp}, {b_wsp}"
        return got[0][0]


def install_policies(db, *, destructive_authority: bool = True) -> None:
    """The TEST policies (scope test_fixture). `destructive_authority`: also a test-scope authority for split and
    physical merge (twin 0017) — without it both are refused, as they are for production evidence."""
    if destructive_authority:
        add_operation_authority(db)
    add_validation(db, "test.ws1-validation")
    add_policy(db, *SYSTEM_POLICY, actor_kinds=("system",), statuses=("single_source", "multi_source_consistent"),
               max_sources=3, allow_review_required=True, validation_id="test.ws1-validation")
    add_policy(db, *STRICT_POLICY, actor_kinds=("system",), statuses=("single_source",), max_sources=1)
    add_policy(db, *REVIEWER_POLICY, actor_kinds=("reviewer",),
               statuses=("single_source", "multi_source_consistent", "ambiguous", "within_source_duplicate"), max_sources=3,
               allow_review_required=True)


@pytest.fixture(scope="session")
def ws1_runs(tmp_path_factory):
    """Three synthetic M4 runs: A (release 1), B (the SAME acquisition, another matching parameter: the same source
    records, another run, other candidate ids) and C (release 2: re-issued Google and Microsoft files)."""
    base = tmp_path_factory.mktemp("m5-2-ws1")
    info = F.build_raw(base / "raw", ws1_extra())
    run_a, raw, info = build_m4_run(base, raw=base / "raw", info=info)
    run_b, _, _ = build_m4_run(base, out="out-b", params=Params(match_centroid_m=1.0), raw=raw, info=info)
    info2 = F.build_raw(base / "raw2", ws1_extra(release=2))
    run_c, _, _ = build_m4_run(base, out="out-c", raw=base / "raw2", info=info2)
    out = {"base": base, "a": run_a, "b": run_b, "c": run_c}
    for k in ("a", "b", "c"):
        out["manifest_" + k] = json.loads((Path(out[k]) / "run-manifest.json").read_text())
    return out


@pytest.fixture(scope="session")
def ws1_template(cluster, ws1_runs):
    """A migrated twin database with run A imported and the test policies installed — cloned per test."""
    from .conftest import TwinDB, provision
    name = "twin_ws1_tmpl_" + uuid.uuid4().hex[:8]
    provision(cluster, name)
    db = TwinDB(cluster, name, P.TWIN)
    db.migrate()
    Ops(db, ws1_runs).import_run("a")
    install_policies(db, destructive_authority=False)      # per clone: `ops` adds it, `ops_unauthorised` does not
    yield db
    cluster.admin(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


@pytest.fixture
def ops(cluster, ws1_template, ws1_runs) -> Ops:
    """A private copy of the template: run A imported, policies installed, nothing registered."""
    from .conftest import TwinDB
    name = "twin_ws1_" + uuid.uuid4().hex[:10]
    cluster.admin(f'CREATE DATABASE "{name}" TEMPLATE "{ws1_template.name}"')
    provision_existing(cluster, name)
    db = TwinDB(cluster, name, P.TWIN)
    add_operation_authority(db)            # a TEST authority, so that the split / merge mechanism can be exercised
    yield Ops(db, ws1_runs)
    cluster.admin(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


@pytest.fixture
def ops_unauthorised(cluster, ws1_template, ws1_runs) -> Ops:
    """As `ops`, WITHOUT an authority for destructive operations — the state of every real database (twin 0017
    installs none: OD-6 / OD-16 are open). The reviewer admission policy IS installed, as migration 0015 does for
    production."""
    from .conftest import TwinDB
    name = "twin_ws1_" + uuid.uuid4().hex[:10]
    cluster.admin(f'CREATE DATABASE "{name}" TEMPLATE "{ws1_template.name}"')
    provision_existing(cluster, name)
    yield Ops(TwinDB(cluster, name, P.TWIN), ws1_runs)
    cluster.admin(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def reviewer_engine(db):
    """The API's write credential: twin_reviewer (INSERT on adjudication_request / restricted_access_audit only)."""
    return db.engine(db.model.submitter_roles[0])


def designate_reviewers(db, *subjects: str) -> None:
    """TEST FIXTURE (twin 0021): designate further SYNTHETIC accounts as identity reviewers, in a disposable test
    database only, with the migration credential (twin_operator_designation is migration-only) — as the harness does
    for conftest.TEST_REVIEWERS. A test that needs a SECOND reviewer names it here; without a designation the
    database refuses the account's request when it is filed."""
    eng = db.migration_engine()
    try:
        with eng.begin() as c:
            for subject in subjects:
                c.execute(text("INSERT INTO twin_operator_designation (subject, capability, action, designated_by, "
                               "approval_reference) VALUES (:s, 'identity_review', 'designate', "
                               "'TEST FIXTURE (synthetic)', 'TEST-ONLY')"), {"s": subject})
    finally:
        eng.dispose()


def simulated_provenance(db, label: str = "ws1-hierarchy") -> str:
    """A provenance record that rests on simulation (test fixtures only): what a synthetic unit is registered with."""
    from .helpers import simulated_provenance as sp
    eng = db.worker()
    try:
        with eng.begin() as c:
            return sp(c, label=label, layer="synthetic_units")
    finally:
        eng.dispose()


__all__ = ["MS_SCENARIO", "Ops", "REVIEWER", "REVIEWER_POLICY", "SCENARIO", "STRICT_POLICY", "SYSTEM_POLICY", "designate_reviewers", "ops",
           "ops_unauthorised", "reviewer_engine", "simulated_provenance", "text", "ws1_runs", "ws1_template"]
