"""A building the satellite did not measure is never shown as "Stable" (M7 hardening, 2026-12-05).

The InSAR dataset lists every footprint of an AOI. A footprint with no coherent pixel has no velocity and no
uncertainty, and its stored `danger_level` is only what a structural flag made it — 0 when there is none. Until this
change the resolver read that 0 as a tier: coverage `monitored`, `danger_level` 0, and the listing's risk pill said
"Stable" (green) about a building nobody measured — the collapse of "unknown" into "safe" that
`insar_resolver`'s first paragraph forbids.

Under test, over the FAKE DuckDB connection of test_resolver_disambiguation.py:
  * the tier is read through an expression that yields NULL for (no measured pixel AND tier 0);
  * a listing that resolves to such a building is `not_monitored` — by containment, as a clear winner, as an
    already-linked building, in a cluster, and as a land neighbour;
  * a FLAGGED unmeasured building keeps its elevated tier (a warning is not a claim of safety);
  * measured buildings, and a dataset that predates the column, behave as before.
"""
from PE.weespas.services import insar_resolver as R

from .test_resolver_disambiguation import _FakeCon, _grow


def _install(monkeypatch, con):
    monkeypatch.setattr(R, "_connect", lambda: con)
    return con


def test_the_tier_expression_never_reads_an_unmeasured_unflagged_row_as_tier_zero():
    con = _FakeCon()
    tier, measured = R._tier_fragments(con)
    assert "velocity_sigma_mm_yr IS NULL AND danger_level = 0 THEN NULL" in tier and "velocity_sigma_mm_yr IS NOT NULL" in measured
    gather = R._sql(R._GATHER_SQL, con)
    assert tier in gather and measured in gather and "__TIER__" not in gather and "__MEASURED__" not in gather
    linked = R._sql(R._LINKED_SQL, con)
    assert tier in linked and measured in linked
    # a dataset whose `buildings` relation has no such column cannot tell measured from unmeasured: read as before
    legacy = _FakeCon(has_sigma_column=False)
    assert R._tier_fragments(legacy) == ("danger_level", "TRUE")
    assert "velocity_sigma_mm_yr" not in R._sql(R._GATHER_SQL, legacy)


def test_the_pin_on_an_unmeasured_building_is_not_monitored_and_never_stable(monkeypatch):
    # the pin is INSIDE footprint 7, which has no measured pixel and no flag; a measured, stable neighbour is 9 m away
    _install(monkeypatch, _FakeCon(gather_rows=[_grow(7, None, 6, 0.0, contains=True, measured=False), _grow(8, 0, 6, 9)]))
    res = R.resolve_point(-1.0, 36.0, category="apartment", title="flat")
    assert res.coverage == R.COVERAGE_NOT_MONITORED
    assert res.danger_level is None and res.insar_building_id is None     # the neighbour's reading is not this building's


def test_a_clear_winner_without_a_measurement_is_not_monitored(monkeypatch):
    _install(monkeypatch, _FakeCon(gather_rows=[_grow(1, None, 6, 1, measured=False), _grow(2, 0, 6, 14)]))
    res = R.resolve_point(-1.0, 36.0, category="apartment")
    assert res.coverage == R.COVERAGE_NOT_MONITORED and res.danger_level is None


def test_a_flagged_unmeasured_building_keeps_its_warning(monkeypatch):
    # no pixel, but a structural flag raised it to tier 3: shown — elevated, never green
    _install(monkeypatch, _FakeCon(gather_rows=[_grow(7, 3, 6, 0.0, contains=True, measured=False)]))
    res = R.resolve_point(-1.0, 36.0, category="apartment")
    assert (res.coverage, res.danger_level, res.insar_building_id) == (R.COVERAGE_MONITORED, 3, 7)


def test_a_linked_building_that_has_no_measurement_now_is_not_monitored(monkeypatch):
    con = _install(monkeypatch, _FakeCon(tier_rows=[(None, False)]))
    res = R.tier_for_building("huruma", 7)
    assert res.coverage == R.COVERAGE_NOT_MONITORED and res.danger_level is None
    assert any("velocity_sigma_mm_yr" in s and "LIMIT 1" in s for s in con.statements)      # read through the tier expression
    # measured and stable: tier 0 IS a reading
    _install(monkeypatch, _FakeCon(tier_rows=[(0, True)]))
    res = R.tier_for_building("huruma", 7)
    assert (res.coverage, res.danger_level) == (R.COVERAGE_MONITORED, 0)
    # unmeasured but flagged
    _install(monkeypatch, _FakeCon(tier_rows=[(4, False)]))
    assert R.tier_for_building("huruma", 7).danger_level == 4


def test_a_cluster_shows_the_worst_reading_and_unmeasured_footprints_add_none(monkeypatch):
    # two near-equal candidates: one unmeasured (no tier), one measured at tier 2 → provisional worst case 2
    _install(monkeypatch, _FakeCon(gather_rows=[_grow(1, None, 6, 5, measured=False), _grow(2, 2, 6, 5)]))
    res = R.resolve_point(-1.0, 36.0, category="apartment")
    assert (res.coverage, res.provisional, res.danger_level) == (R.COVERAGE_NEEDS_CONFIRMATION, True, 2)
    # a cluster in which nothing was measured and nothing is flagged: there is no reading to confirm
    _install(monkeypatch, _FakeCon(gather_rows=[_grow(1, None, 6, 5, measured=False), _grow(2, None, 6, 5, measured=False)]))
    res = R.resolve_point(-1.0, 36.0, category="apartment")
    assert res.coverage == R.COVERAGE_NOT_MONITORED and res.danger_level is None


def test_land_is_estimated_from_neighbours_with_a_reading_only(monkeypatch):
    _install(monkeypatch, _FakeCon(gather_rows=[_grow(1, None, 2, 10, measured=False), _grow(2, 1, 5, 20), _grow(3, None, 3, 25, measured=False)]))
    res = R.resolve_point(-1.0, 36.0, category="land")
    assert (res.coverage, res.land_ground_band, res.land_neighbor_count) == (R.COVERAGE_MONITORED_LAND, 1, 1)
    _install(monkeypatch, _FakeCon(gather_rows=[_grow(1, None, 2, 10, measured=False)]))
    assert R.resolve_point(-1.0, 36.0, category="land").coverage == R.COVERAGE_NOT_MONITORED


def test_measured_buildings_and_a_dataset_without_the_column_resolve_as_before(monkeypatch):
    _install(monkeypatch, _FakeCon(gather_rows=[_grow(7, 0, 6, 0.0, contains=True)]))
    res = R.resolve_point(-1.0, 36.0, category="apartment")
    assert (res.coverage, res.danger_level) == (R.COVERAGE_MONITORED, 0)             # measured and stable
    legacy = _install(monkeypatch, _FakeCon(gather_rows=[_grow(7, 0, 6, 0.0, contains=True)], has_sigma_column=False))
    res = R.resolve_point(-1.0, 36.0, category="apartment")
    assert (res.coverage, res.danger_level) == (R.COVERAGE_MONITORED, 0)
    assert not any("velocity_sigma_mm_yr IS NULL" in s for s in legacy.statements)
