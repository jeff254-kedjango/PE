"""Listing and proximity queries stay in SQLAlchemy's compiled-statement cache (models/geo.py).

GeoAlchemy2's spatial types and ST_* function classes declare themselves non-cacheable, which made
every listing query — the feed above all — recompile its SQL on every request (~15 % of the feed's
CPU). These tests pin the fix: the statements are cacheable, two requests at different points share
one cache entry (the coordinates are bound parameters, not part of the key), and the PostgreSQL SQL
is byte-identical to what GeoAlchemy2's own functions render — the fix changes no query.
"""
from __future__ import annotations

from geoalchemy2.functions import ST_Distance, ST_DWithin, ST_MakePoint, ST_SetSRID
from sqlalchemy import Float, cast, select
from sqlalchemy.dialects import postgresql

from PE.commerce.models.boost import BoostGrant
from PE.commerce.models.listing import Listing
from PE.commerce.services import boost, proximity


class _PG:
    """within_clause / _scope_contains only read the dialect name."""
    class bind:
        class dialect:
            name = "postgresql"


def _feed_stmt(lat, lng, radius):
    pred, dist = proximity.within_clause(_PG, lat, lng, radius)
    return select(Listing, dist.label("distance_m")).where(pred).order_by(cast(dist, Float).asc()).limit(500)


def test_listing_queries_are_cacheable():
    assert select(Listing)._generate_cache_key() is not None


def test_the_feed_query_is_cacheable_and_shared_across_locations():
    nairobi, garissa = _feed_stmt(-1.2864, 36.8172, 2000.0), _feed_stmt(-0.4532, 39.6461, 20000.0)
    k1, k2 = nairobi._generate_cache_key(), garissa._generate_cache_key()
    assert k1 is not None and k1 == k2
    assert [b.value for b in k1.bindparams] != [b.value for b in k2.bindparams]


def test_the_sponsored_scope_predicate_is_cacheable():
    assert select(BoostGrant.id).where(boost._scope_contains(_PG, -1.2864, 36.8172))._generate_cache_key() is not None


def test_the_sql_is_identical_to_geoalchemy2s_functions():
    d = postgresql.psycopg2.dialect()
    lat, lng, r = -4.0435, 39.6682, 5000.0
    point = cast(ST_SetSRID(ST_MakePoint(lng, lat), 4326), Listing.geog.type)
    dist, pred = ST_Distance(Listing.geog, point), ST_DWithin(Listing.geog, point, r)
    upstream = select(Listing, dist.label("distance_m")).where(pred).order_by(cast(dist, Float).asc()).limit(500)
    ours = _feed_stmt(lat, lng, r)
    a, b = upstream.compile(dialect=d), ours.compile(dialect=d)
    assert str(a) == str(b)
    assert dict(a.params) == dict(b.params)
