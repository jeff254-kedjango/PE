"""Placement verification (any virtualenv with SQLAlchemy + psycopg2): what the Commerce database ACTUALLY holds for
every seeded shop, checked against the location plan and the genuine ADM1 counties in the twin — read-only.

For each planned shop: the shop row (location_status 'mapped', lat / lng exactly the planned point, no wsp_id, no
building_identity_status), its dev_shop_placements row (same candidate, same point), and — in PostGIS on the twin,
read-only — the STORED point inside the stored footprint of its candidate (as derived in the plan) and inside its
ADM1 county. Plus the identity surface that must stay untouched: reviews / building events of the seeded shops, and
the twin's admitted identities.
"""
from __future__ import annotations

import json
from pathlib import Path

from PE.dev.seed import safety
from PE.dev.seed.config import COUNTIES
from PE.dev.seed.locations import COUNTY_CODES, verify_points


def placements(env, dev, layout, plan_path: str) -> dict:
    from PE.dev.seed.commerce import shop_id
    plan = json.loads(Path(plan_path).read_text(encoding="utf-8"))
    by_g = {s["g"]: s for s in plan["shops"]}
    sids = {g: shop_id(*layout.shop_of(g)) for g in by_g}
    rows, placed = {}, {}
    keys = list(sids.values())
    for lo in range(0, len(keys), 5000):
        part = {"ids": keys[lo:lo + 5000]}
        for r in dev.read("SELECT id, location_status, lat, lng, wsp_id, building_identity_status FROM shops "
                          "WHERE id = ANY(:ids)", part):
            rows[r[0]] = r
        for r in dev.read("SELECT shop_id, candidate_id, lat, lng, county_code, label FROM dev_shop_placements "
                          "WHERE shop_id = ANY(:ids)", part):
            placed[r[0]] = r
    reviews = events = 0
    for lo in range(0, len(keys), 5000):
        part = {"ids": keys[lo:lo + 5000]}
        reviews += int(dev.scalar("SELECT count(*) FROM shop_building_reviews WHERE shop_id = ANY(:ids)", part) or 0)
        events += int(dev.scalar("SELECT count(*) FROM business_identity_events WHERE shop_id = ANY(:ids) AND "
                                 "event <> 'shop_location_updated' AND event LIKE '%building%'", part) or 0)
    table = {c: {"candidate_polygons_considered": plan["verification"][c]["candidates_considered"],
                 "candidates_selected": plan["verification"][c]["candidates_selected"],
                 "points_created": plan["verification"][c]["points_created"],
                 "rejected_invalid": plan["verification"][c]["rejected_invalid_footprint"]
                 + plan["verification"][c]["rejected_unreadable"],
                 "rejected_outside_footprint": plan["verification"][c]["rejected_outside_footprint"],
                 "rejected_outside_county": plan["verification"][c]["rejected_outside_county"],
                 "candidates_shared_by_more_than_one_shop": plan["verification"][c]["candidates_shared"],
                 "shops_planned": plan["verification"][c]["shops_planned"],
                 "db_shops_mapped_at_planned_point": 0, "db_placement_rows_matching": 0,
                 "db_point_inside_footprint": 0, "db_point_inside_county": 0,
                 "db_point_outside_footprint": 0, "db_point_outside_county": 0,
                 "shops_with_valid_mapped_locations": 0, "canonical_wsp_id_created": 0,
                 "building_identity_status_set": 0} for c in COUNTIES}
    twin = safety.parse_target("twin", env.twin_url)
    items_by_county: dict = {c: [] for c in COUNTIES}
    for g, s in by_g.items():
        r = rows.get(sids[g])
        c = s["county"]
        if r is None:
            continue
        if r[4] is not None:
            table[c]["canonical_wsp_id_created"] += 1
        if r[5] is not None:
            table[c]["building_identity_status_set"] += 1
        if r[1] == "mapped" and r[2] == s["lat"] and r[3] == s["lng"]:
            table[c]["db_shops_mapped_at_planned_point"] += 1
        p = placed.get(sids[g])
        if p is not None and p[1] == s["candidate_id"] and p[2] == s["lat"] and p[3] == s["lng"] \
                and p[4] == COUNTY_CODES[c] and p[5] == "simulated_development_placement":
            table[c]["db_placement_rows_matching"] += 1
        if r[2] is not None:
            items_by_county[c].append((g, s["footprint_wkt"], r[3], r[2], r[1] == "mapped" and p is not None))
    with safety.ReadOnly(twin) as tw:
        for c in COUNTIES:
            items = items_by_county[c]
            if not items:
                continue
            res = verify_points(tw, plan["twin"]["counties"][c]["boundary_uid"],
                                [(w, lng, lat) for _g, w, lng, lat, _ok in items])
            for (g, _w, _lng, _lat, mapped_with_placement), (valid, in_fp, in_cty) in zip(items, res):
                cell = table[c]
                cell["db_point_inside_footprint" if valid and in_fp else "db_point_outside_footprint"] += 1
                cell["db_point_inside_county" if in_cty else "db_point_outside_county"] += 1
                if valid and in_fp and in_cty and mapped_with_placement:
                    cell["shops_with_valid_mapped_locations"] += 1
        admitted = tw.try_scalar(safety.ADMITTED_IDENTITIES_SQL)
        twin_counts = {t: tw.try_scalar(f"SELECT count(*) FROM {t}")  # nosec B608 — literal table names
                       for t in ("asset", "identity_admission", "wsp_identity_ledger")}
    totals = {k: sum(table[c][k] for c in COUNTIES) for k in table[COUNTIES[0]]}
    return {"by_county": table, "total": totals,
            "identity_references_created_or_changed": {"shop_building_reviews_of_seeded_shops": reviews,
                                                       "building_events_of_seeded_shops": events},
            "twin_admitted_building_identities": admitted, "twin_identity_tables": twin_counts,
            "coverage": plan["coverage"], "derivation_caveat": plan["derivation_caveat"],
            "plan": {"path": plan_path, "seconds": plan.get("seconds"), "phase_seconds": plan.get("phase_seconds"),
                     "max_rss_mb": plan.get("max_rss_mb"), "weights": plan["weights"],
                     "county_basis": plan["county_basis"]}}
