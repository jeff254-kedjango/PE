"""M12 ↔ M7: InSAR building summaries as remote-sensing condition assertions.

What M7 publishes into the twin (twin/publish_insar.py): per AOI and generation, building-level summary OBSERVATIONS
(quantity ``vertical_velocity`` in ``mm/yr`` with its σ, and mean coherence) under a provenance whose origin is read from
the generation's validated manifest — ``simulated`` (seed_synthetic) or ``satellite_derived`` (Sentinel-1). An
observation reaches a permanent identity only through an OPEN ``insar.building_id`` cross-reference that names the same
subject and the same generation (twin/api/queries.insar_observations).

The rule here:
  * a MEASURED (satellite_derived, not resting on simulation) velocity becomes an assertion of the vocabulary attribute
    ``insar_vertical_velocity`` — origin ``satellite_derived`` (precedence tier 3), evidence_state ``not_applicable``,
    confidence NULL (UNKNOWN: σ is the observation's, it is not a confidence), provenance = the observation's own;
  * a SIMULATED velocity is NEVER genuine condition evidence. In production it is refused. In development it is recorded
    with origin ``simulated`` (tier 5, source category "simulated", labelled) so the pathway can be exercised;
  * nothing is inferred: a building without a linked observation gets no assertion (no observation ≠ stable).

Idempotent: one assertion per (building, observation provenance); a rerun writes nothing new.

    TWIN_ENV=development TWIN_DATABASE_URL=<twin_worker> python -m PE.twin.condition.insar derive
    TWIN_DATABASE_URL=<twin_api or twin_worker> python -m PE.twin.condition.insar status
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Optional

ATTRIBUTE = "insar_vertical_velocity"
QUANTITY = "vertical_velocity"
UNIT = "mm/yr"
DEPENDENCY = ("M7 real products: a FINALIZED InSAR generation whose velocity layer is classified measured "
              "(satellite_derived: Sentinel-1 stack with ≥ 24 epochs), published into the twin "
              "(python -m PE.twin.publish_insar --expect-origin satellite_derived --activate), AND open "
              "insar.building_id cross-references from its building records to admitted permanent identities (M5.2).")

_LINKED = """
    SELECT s.asset_uid::text, s.wsp_id, s.origin_class::text, o.observation_uid::text, o.value, o.unit, o.uncertainty,
           o.observed_at, lower(o.observed_range), upper(o.observed_range), o.origin_class::text, o.provenance_uid::text,
           p.rests_on_simulation, g.external_generation_id
      FROM asset_xref x
      JOIN asset s ON s.asset_uid = x.asset_uid AND s.kind = 'building' AND s.status = 'active'
      JOIN observation o ON o.subject_ref = x.external_id AND o.quantity = %(q)s
      JOIN provenance p ON p.provenance_uid = o.provenance_uid
      JOIN dataset_generation g ON g.generation_uid = p.generation_uid
     WHERE x.source_id = 'insar.building_id' AND x.valid_to IS NULL
       AND g.source_system = 'insar' AND g.external_generation_id = x.source_version
       AND o.value IS NOT NULL
       AND NOT EXISTS (SELECT 1 FROM observation n WHERE n.supersedes_observation_uid = o.observation_uid)
"""


def building_state(cur, asset_uid: str) -> dict:
    """What InSAR evidence exists for ONE building, for a payload: counts by origin, never a value judgement."""
    cur.execute(_LINKED + " AND s.asset_uid = %(u)s LIMIT 200", {"q": QUANTITY, "u": asset_uid})
    rows = cur.fetchall()
    measured = [r for r in rows if r[10] == "satellite_derived" and not r[12]]
    synthetic = [r for r in rows if not (r[10] == "satellite_derived" and not r[12])]
    if measured:
        state = "measured"
        detail = "a measured InSAR velocity is linked to this building; see the assertion and its provenance"
    elif synthetic:
        state = "synthetic_only"
        detail = ("only SIMULATED InSAR values are linked to this building: they are not observations of the real world "
                  "and are not condition evidence")
    else:
        state = "no_linked_measurement"
        detail = "no InSAR observation is linked to this building — not observed is never 'stable' or 'safe'"
    return {"state": state, "detail": detail, "measured_observations": len(measured), "simulated_observations": len(synthetic),
            "generations": sorted({r[13] for r in rows}), "dependency": DEPENDENCY, "quantity": QUANTITY, "unit": UNIT}


def database_state(cur) -> dict:
    """Which M7 outputs this twin database holds at all (the precise dependency report)."""
    cur.execute("""SELECT count(*), count(*) FILTER (WHERE NOT g.contains_simulated)
                     FROM dataset_generation g WHERE g.source_system = 'insar'""")
    generations, measured_generations = cur.fetchone()
    cur.execute("""SELECT o.origin_class::text, count(*) FROM observation o JOIN provenance p ON p.provenance_uid = o.provenance_uid
                     JOIN dataset_generation g ON g.generation_uid = p.generation_uid
                    WHERE g.source_system = 'insar' AND o.quantity = %s GROUP BY 1""", (QUANTITY,))
    by_origin = dict(cur.fetchall())
    cur.execute("SELECT count(*) FROM asset_xref x WHERE x.source_id = 'insar.building_id' AND x.valid_to IS NULL")
    links = cur.fetchone()[0]
    return {"insar_generations": generations, "insar_generations_without_simulation": measured_generations,
            "velocity_observations_by_origin": by_origin, "open_identity_links": links, "dependency": DEPENDENCY,
            "real_products_present": bool(by_origin.get("satellite_derived")), "identity_links_present": links > 0}


def derive(engine, *, production: bool, limit: Optional[int] = None) -> dict:
    """Record remote-sensing assertions from linked InSAR velocities (the worker credential). See the module rule."""
    report = {"attribute": ATTRIBUTE, "environment": "production" if production else "development", "linked": 0,
              "recorded_measured": 0, "recorded_simulated_development": 0, "already_recorded": 0,
              "refused_simulated_in_production": 0, "refused_unit": 0, "dependency": DEPENDENCY}
    with engine.begin() as conn:
        cur = conn.connection.cursor()
        cur.execute(_LINKED + " ORDER BY s.wsp_id, o.observation_uid" + (" LIMIT %(n)s" if limit else ""),
                    {"q": QUANTITY, "n": limit})
        for (asset_uid, _wsp, _asset_origin, _obs, value, unit, _unc, at, lo, hi, origin, prov, rests, _gen) in cur.fetchall():
            report["linked"] += 1
            if unit != UNIT:
                report["refused_unit"] += 1          # never converted or reinterpreted here
                continue
            measured = origin == "satellite_derived" and not rests
            if not measured and production:
                report["refused_simulated_in_production"] += 1
                continue
            cur.execute("SELECT 1 FROM attribute_assertion WHERE asset_uid = %s AND attribute = %s AND provenance_uid = %s",
                        (asset_uid, ATTRIBUTE, prov))
            if cur.fetchone():
                report["already_recorded"] += 1
                continue
            cur.execute("""INSERT INTO attribute_assertion (asset_uid, attribute, value, unit, provenance_uid, origin_class,
                                                           confidence, evidence_state, valid_from, valid_to)
                           VALUES (%s, %s, %s::jsonb, %s, %s, %s, NULL, 'not_applicable', %s, %s)""",
                        (asset_uid, ATTRIBUTE, json.dumps(float(value)), UNIT, prov, origin, lo or at, None))
            report["recorded_measured" if measured else "recorded_simulated_development"] += 1
        cur.close()
    return report


def main(argv=None) -> int:
    from PE.twin import db as twin_db
    ap = argparse.ArgumentParser(prog="python -m PE.twin.condition.insar", description=__doc__.split("\n")[0])
    ap.add_argument("command", choices=("status", "derive"))
    ap.add_argument("--limit", type=int)
    args = ap.parse_args(argv)
    env = os.environ
    if not env.get("TWIN_ENV", "").strip():
        print("TWIN_ENV is not set (production | development): the tap must be stated", file=sys.stderr)
        return 2
    engine = twin_db.runtime_engine(env, application_name="twin-condition-insar")
    try:
        if args.command == "status":
            with engine.connect() as conn:
                cur = conn.connection.cursor()
                out = database_state(cur)
                cur.close()
                conn.rollback()
        else:
            out = derive(engine, production=twin_db.is_production(env), limit=args.limit)
        print(json.dumps(out, indent=1, sort_keys=True, default=str))
        return 0
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
