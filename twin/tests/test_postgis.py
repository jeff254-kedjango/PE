"""C. PostGIS capabilities the twin relies on, verified on its own schema as its runtime roles:
versions, geometry and geography, SRIDs and transformations, validity, intersections, bounding
boxes, distances, and that the planner uses the GiST indexes."""
from __future__ import annotations

import json

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from PE.twin import schema_check

from .helpers import COUNTY_TEST_BBOXES, insert_assets_with_footprints, insert_observations, points, simulated_provenance


@pytest.fixture(scope="module")
def spatial(cluster, request):
    """One migrated twin database with 20,000 simulated test points and 5,000 test footprints, ANALYZEd."""
    from .conftest import TwinDB, provision
    from PE.ops.db import privileges as P
    name = "twin_spatial_module"
    provision(cluster, name)
    db = TwinDB(cluster, name, P.TWIN)
    db.migrate()
    with db.worker().begin() as c:
        prov = simulated_provenance(c, label="spatial")
        insert_observations(c, prov, points(20_000, seed=1))
        insert_assets_with_footprints(c, prov, points(5_000, seed=2))
    cluster.admin("ANALYZE", db=name)
    yield db
    cluster.admin(f'DROP DATABASE "{name}" WITH (FORCE)')


def test_versions(spatial):
    with spatial.api().connect() as c:
        f = schema_check.postgis_facts(c)
    assert f["server_version_num"] >= 140000
    assert int(f["postgis"].split(".")[0]) >= 3
    assert f["proj"] and f["geos"]


def test_required_srids_and_transformations(spatial):
    with spatial.api().connect() as c:
        have = c.execute(text("SELECT array_agg(srid ORDER BY srid) FROM spatial_ref_sys WHERE srid = ANY(:s)"),
                         {"s": list(schema_check.REQUIRED_SRIDS)}).scalar()
        assert sorted(have) == sorted(schema_check.REQUIRED_SRIDS)
        for srid in (3857, 32736, 32737, 4210, 21037):
            back = c.execute(text("""SELECT ST_Distance(ST_Transform(ST_Transform(p, :s), 4326)::geography, p::geography)
                                       FROM (SELECT ST_SetSRID(ST_MakePoint(36.0, -0.35), 4326) p) q"""),
                             {"s": srid}).scalar()
            assert back < 1e-3, srid


def test_geometry_and_geography_types(spatial):
    with spatial.api().connect() as c:
        kinds = dict(c.execute(text("""SELECT f_table_name, type FROM geometry_columns
                                        WHERE f_table_name IN ('observation','admin_boundary_version','asset_geometry_version')""")).all())
        assert kinds == {"observation": "GEOMETRY", "admin_boundary_version": "MULTIPOLYGON",
                         "asset_geometry_version": "GEOMETRY"}
        srids = {r[0] for r in c.execute(text("SELECT srid FROM geometry_columns WHERE f_table_schema = 'public'"))}
        assert srids == {4326}
        # geodesic (spheroid) vs planar distance — same pair, both available
        g, p = c.execute(text("""SELECT ST_Distance(a::geography, b::geography),
                                        ST_Distance(ST_Transform(a, 32737), ST_Transform(b, 32737))
                                   FROM (SELECT ST_SetSRID(ST_MakePoint(36.8219, -1.2921), 4326) a,
                                                ST_SetSRID(ST_MakePoint(36.8309, -1.2921), 4326) b) q""")).one()
        assert 995 < g < 1005 and abs(p - g) / g < 0.001


def test_invalid_and_wrong_srid_geometry_is_rejected(spatial):
    bowtie = "POLYGON((36.80 -1.29, 36.81 -1.28, 36.81 -1.29, 36.80 -1.28, 36.80 -1.29))"
    with spatial.worker().connect() as c:
        prov = c.execute(text("SELECT provenance_uid::text FROM provenance LIMIT 1")).scalar()
        uid = c.execute(text("SELECT asset_uid FROM asset LIMIT 1")).scalar()
        for wkt, srid, msg in ((bowtie, 4326, "check constraint"), ("POINT(500000 9850000)", 32737, "SRID")):
            with pytest.raises(DBAPIError, match=msg):
                c.execute(text("INSERT INTO asset_geometry_version (asset_uid, version, geom, provenance_uid) "
                               "VALUES (:a, 99, ST_GeomFromText(:w, :s), CAST(:p AS uuid))"),
                          {"a": uid, "w": wkt, "s": srid, "p": prov})
            c.rollback()
        assert c.execute(text("SELECT ST_IsValidReason(ST_GeomFromText(:w, 4326))"), {"w": bowtie}).scalar().startswith("Self-intersection")


def _plan(c, sql, **kw) -> str:
    return json.dumps(c.execute(text("EXPLAIN (FORMAT JSON) " + sql), kw).scalar())


def test_bbox_query_uses_gist_index_and_is_correct(spatial):
    w, s, e, n = 36.80, -1.30, 36.81, -1.29          # ~1.1 km × 1.1 km in Nairobi
    q = ("SELECT count(*) FROM observation WHERE geom && ST_MakeEnvelope(:w, :s, :e, :n, 4326)")
    with spatial.api().connect() as c:
        assert "ix_observation_geom" in _plan(c, q, w=w, s=s, e=e, n=n)
        got = c.execute(text(q), {"w": w, "s": s, "e": e, "n": n}).scalar()
        brute = c.execute(text("""SELECT count(*) FROM observation
                                   WHERE ST_X(geom) BETWEEN :w AND :e AND ST_Y(geom) BETWEEN :s AND :n"""),
                          {"w": w, "s": s, "e": e, "n": n}).scalar()
        assert got == brute


def test_intersection_and_point_identification_use_gist(spatial):
    # twin 0018: asset_geometry_version has row-level security. A caller's condition is an index condition below a
    # row-security qualifier only if its operator is LEAKPROOF — provisioning marks PostGIS's bounding-box `&&` so,
    # not ST_Intersects (GEOS may raise errors that quote coordinates). So: the worker (no qualifier) uses the index
    # for ST_Intersects alone, exactly as before; the read credential (the API) uses it with the `&&` it states.
    poly = "ST_Buffer(ST_SetSRID(ST_MakePoint(:x, :y), 4326)::geography, 500)::geometry"
    q = "SELECT asset_uid FROM asset_geometry_version WHERE ST_Intersects(geom, ST_SetSRID(ST_MakePoint(:x, :y), 4326))"
    q2 = f"SELECT count(*) FROM asset_geometry_version WHERE ST_Intersects(geom, {poly})"
    with spatial.worker().connect() as c:
        lon, lat = c.execute(text("SELECT ST_X(ST_Centroid(geom)), ST_Y(ST_Centroid(geom)) FROM asset_geometry_version LIMIT 1")).one()
        assert "ix_asset_geometry_geom" in _plan(c, q, x=lon, y=lat)
        assert len(c.execute(text(q), {"x": lon, "y": lat}).all()) >= 1
        assert "ix_asset_geometry_geom" in _plan(c, q2, x=lon, y=lat)
    with spatial.api().connect() as c:
        qa = ("SELECT asset_uid FROM asset_geometry_version WHERE geom && ST_SetSRID(ST_MakePoint(:x, :y), 4326) "
              "AND ST_Intersects(geom, ST_SetSRID(ST_MakePoint(:x, :y), 4326))")
        assert "ix_asset_geometry_geom" in _plan(c, qa, x=lon, y=lat)
        assert len(c.execute(text(qa), {"x": lon, "y": lat}).all()) >= 1
        qa2 = f"SELECT count(*) FROM asset_geometry_version WHERE geom && {poly} AND ST_Intersects(geom, {poly})"
        assert "ix_asset_geometry_geom" in _plan(c, qa2, x=lon, y=lat)


def test_distance_queries_use_gist_and_agree_with_geodesic(spatial):
    with spatial.api().connect() as c:
        q = """SELECT observation_uid, ST_Distance(geom::geography, ST_SetSRID(ST_MakePoint(:x, :y), 4326)::geography) d
                 FROM observation
                WHERE ST_DWithin(geom, ST_SetSRID(ST_MakePoint(:x, :y), 4326), :deg)
                  AND ST_DWithin(geom::geography, ST_SetSRID(ST_MakePoint(:x, :y), 4326)::geography, :m)
                ORDER BY d"""
        args = {"x": 36.82, "y": -1.29, "deg": 0.02, "m": 2000.0}
        assert "ix_observation_geom" in _plan(c, q, **args)
        rows = c.execute(text(q), args).all()
        assert rows and all(d <= 2000.0 for _, d in rows)
        knn = c.execute(text("""SELECT count(*) FROM (SELECT 1 FROM observation
                                   ORDER BY geom <-> ST_SetSRID(ST_MakePoint(:x, :y), 4326) LIMIT 10) k"""),
                        {"x": 36.82, "y": -1.29}).scalar()
        assert knn == 10


def test_test_geometry_stays_inside_its_placement_boxes(spatial):
    """The synthetic test data is where the tests think it is (guards against silent CRS mix-ups)."""
    with spatial.api().connect() as c:
        ext = c.execute(text("SELECT ST_XMin(e), ST_YMin(e), ST_XMax(e), ST_YMax(e) FROM "
                             "(SELECT ST_Extent(geom)::geometry e FROM observation) q")).one()
    w = min(b[0] for b in COUNTY_TEST_BBOXES.values())
    e = max(b[2] for b in COUNTY_TEST_BBOXES.values())
    assert w <= ext[0] and ext[2] <= e
