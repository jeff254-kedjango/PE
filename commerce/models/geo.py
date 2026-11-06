"""PostGIS geography: the column type and the proximity expressions, with SQLAlchemy's statement
cache enabled.

GeoAlchemy2 (0.14) declares `cache_ok = False` on its spatial types, and SQLAlchemy 2 then refuses
to cache the compiled SQL of ANY statement that touches one. `listings.geog` is in every listing
query, so the feed, search, storefronts, saves and the seller console were compiled from scratch
on every request — ~15 % of the feed's CPU (dev/bench/RESULTS.md, commerce profile).

* `Geography` — `cache_ok = True` is correct: the type's whole state is its constructor arguments
  (geometry_type, srid, dimension, spatial_index, use_N_D_index, use_typmod, …), hashable scalars
  stored as attributes of the same names — what SQLAlchemy builds the cache key from. Same DDL
  (`__visit_name__` and the GeoAlchemy2 base class are unchanged).
* `geog_point` / `st_distance` / `st_dwithin` — plain SQL function calls. GeoAlchemy2 registers its
  own ST_* classes in SQLAlchemy's function registry (so even `func.ST_MakePoint` resolves to them)
  and they return its non-cacheable Geometry type. Building `Function(...)` directly renders
  byte-identical SQL with identical parameters (verified against geoalchemy2.functions) and is
  cacheable.
"""
from geoalchemy2 import Geography as _Geography
from sqlalchemy import Boolean, Float, cast
from sqlalchemy.sql.functions import Function


class Geography(_Geography):
    cache_ok = True


def geog_point(lng, lat, geog_type):
    """`CAST(ST_SetSRID(ST_MakePoint(lng, lat), 4326) AS geography(...))`."""
    return cast(Function("ST_SetSRID", Function("ST_MakePoint", lng, lat), 4326), geog_type)


def st_distance(a, b):
    """`ST_Distance(a, b)` — metres between geographies."""
    return Function("ST_Distance", a, b, type_=Float())


def st_dwithin(a, b, radius_m):
    """`ST_DWithin(a, b, radius_m)` — GiST-backed radius test on geographies."""
    return Function("ST_DWithin", a, b, radius_m, type_=Boolean())
