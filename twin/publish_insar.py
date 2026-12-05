"""The publication boundary between the InSAR analytical store (DuckDB / Parquet generations) and the
twin operational database (ADR-0001; docs/insar-city-digital-twin/08-m2-spatial-foundation.md §6).

    export TWIN_DATABASE_URL=postgresql+psycopg2://twin_worker@db:5432/twin
    python -m PE.twin.publish_insar --data-dir InSAR-Final-main/backend/data --expect-origin simulated
    python -m PE.twin.publish_insar --data-dir … --generation gen-… --aoi huruma --expect-origin satellite_derived --activate

ONE downstream path for every source. Whether an AOI's deformation was simulated (seed_synthetic)
or derived from Sentinel-1 (join_insar) is read from the generation's validated manifest — never
from configuration, never from the caller — and the caller must STATE which origin it expects
(`--expect-origin`). A mismatch refuses the whole run: a missing real dataset is reported, it is
never replaced by simulated data, and simulated data is never published where real data was
expected. Nothing is inferred to fill a gap: every satellite / simulation attribute the producer
did not record is NULL and listed in `missing_metadata`.

What is checked before anything is written:
  * the generation: the active pointer's manifest SHA-256 (or the named generation's manifest),
    finalized (not a candidate or failed), and every Parquet file read here matches the manifest's
    SHA-256 for it;
  * each AOI entry, with the InSAR system's OWN validator (scripts/provenance.validate_aoi_entry):
    status derived from its layers, measured layers with hashed lineage, the no-safety disclosure;
  * the twin database: schema_check.ready (a ready twin schema, a runtime credential);
  * history: a generation already registered with a DIFFERENT manifest hash is refused
    (generations are immutable); the same one is a no-op per AOI (idempotent).

What is written (one transaction): dataset_generation (manifest verbatim), per AOI the processing
run(s), simulation_run or satellite_product + hashed inputs, one provenance record per layer, and
building-level summary observations (latest velocity with its σ, mean coherence) at the building
centroid. Unmeasured buildings get NO observation (no observation ≠ low risk; the fraction is
recorded in the provenance quality). Time series stay in the analytical store.

Quality gates at this boundary (M7; InSAR-Final-main/backend/scripts/quality.py, 05 §6.6):
  * epochs: a satellite-derived AOI whose manifest records fewer than 24 epochs for a stack — or no
    epoch count at all — is refused by the InSAR validator before anything is written;
  * freshness: every published AOI reports the age of its newest acquisition against the provisional
    90-day limit. ACTIVATING a satellite-derived AOI that is stale is refused unless the operator
    passes `--allow-stale`; the override is recorded in the activation event. Registering a stale
    generation (history) stays possible. Simulated data has no acquisition: `not_applicable`.

Building summaries by permanent identity (`--summaries OUT.json`, `building_summaries()`): every
building of an AOI with the `wsp_id` the twin's OWN registry resolves for its native reference
(`asset_xref`, source `insar.building_id`, the reference of THIS generation) — never derived from
the InSAR building number. An unlinked building is listed as `unresolved`; a building without a
measured pixel is `unobserved` (coverage state `unavailable`), never stable.

Exit status: 0 published (or already published), 1 refused (recorded as a publication_event when the
database is reachable), 2 usage / configuration / connection error.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Optional

from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import SQLAlchemyError

INSAR_BACKEND = Path(__file__).resolve().parents[1] / "InSAR-Final-main" / "backend"
SOURCE_SYSTEM = "insar"
ORIGINS = ("simulated", "satellite_derived")

# InSAR layer classification → twin origin (derived handled separately: it inherits a basis).
_ORIGIN = {"measured": "satellite_derived", "synthetic": "simulated", "external": "external_reference",
           "unavailable": "unavailable", "derived": "derived"}
_DEFORMATION = ("velocity", "displacement_time_series", "coherence", "horizontal_drift")
_FOOTPRINT_SOURCE = {"open_buildings": "footprints.google_open_buildings", "osm": "footprints.osm"}
# Fields of satellite_product / simulation_run the InSAR manifest may or may not carry.
_SAT_FIELDS = ("provider", "platform", "sensor_mode", "product_type", "acquisition_start", "acquisition_end",
               "orbit_direction", "relative_orbit", "polarisation", "processing_software",
               "processing_software_version", "processing_parameters", "spatial_resolution_m", "crs", "units",
               "quality", "checksum_sha256", "licence")
_SIM_FIELDS = ("generator_version", "random_seed", "seed_derivation", "scenario", "crs", "units")


class Refused(RuntimeError):
    """The publication was refused; nothing was written except (where possible) the refusal itself."""


def _insar_provenance():
    """The InSAR system's own manifest validator (pure Python; scripts/provenance.py)."""
    if str(INSAR_BACKEND) not in sys.path:
        sys.path.insert(0, str(INSAR_BACKEND))
    from scripts import provenance  # noqa: WPS433 — the InSAR package, by design the single validator
    return provenance


def _insar_quality():
    """The InSAR system's quality module (pure Python; scripts/quality.py): one set of thresholds."""
    if str(INSAR_BACKEND) not in sys.path:
        sys.path.insert(0, str(INSAR_BACKEND))
    from scripts import quality  # noqa: WPS433
    return quality


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ---- reading a generation -------------------------------------------------------------------------

class Generation:
    """A finalized InSAR generation, its manifest pinned by SHA-256."""

    def __init__(self, data_dir: Path, generation_id: Optional[str]):
        self.data_dir = Path(data_dir)
        pointer = None
        if generation_id in (None, "active"):
            try:
                pointer = json.loads((self.data_dir / "active.json").read_text())
            except (OSError, ValueError) as exc:
                raise Refused(f"no readable active generation pointer under {self.data_dir}") from exc
            generation_id = pointer.get("generation_id")
        if not isinstance(generation_id, str) or not generation_id.startswith("gen-") or "/" in generation_id:
            raise Refused(f"invalid generation id {generation_id!r}")
        self.id = generation_id
        self.dir = self.data_dir / "generations" / generation_id
        for marker in (".candidate", ".failed"):
            if (self.dir / marker).exists():
                raise Refused(f"generation {generation_id} is {marker[1:]}: only finalized generations are published")
        try:
            raw = (self.dir / "manifest.json").read_bytes()
        except OSError as exc:
            raise Refused(f"generation {generation_id} has no readable manifest") from exc
        self.manifest_sha256 = hashlib.sha256(raw).hexdigest()
        if pointer is not None and pointer.get("manifest_sha256") != self.manifest_sha256:
            raise Refused(f"manifest of {generation_id} does not match the active pointer's SHA-256")
        self.manifest = json.loads(raw)
        if self.manifest.get("generation_id") != generation_id:
            raise Refused(f"manifest names generation {self.manifest.get('generation_id')!r}, not {generation_id}")
        self.artifacts = {a["path"]: a for a in self.manifest.get("artifacts", []) if isinstance(a, dict)}

    def parquet(self, table: str, code: str, columns: list[str]):
        """A Parquet partition of the generation, after checking its bytes against the manifest."""
        import pyarrow.parquet as pq
        rel = f"parquet/{table}/aoi={code}/data.parquet"
        art = self.artifacts.get(rel)
        path = self.dir / rel
        if art is None or not path.is_file():
            raise Refused(f"{self.id}: {rel} is not an artifact of the manifest")
        if _sha256(path) != art.get("sha256"):
            raise Refused(f"{self.id}: {rel} does not match its manifest SHA-256 (tampered or corrupt)")
        return pq.read_table(path, columns=columns)


def deformation_origin(entry: dict) -> str:
    return _ORIGIN.get((entry.get("layers", {}).get("velocity") or {}).get("classification"), "unknown")


# ---- mapping one AOI entry to twin records ------------------------------------------------------

def _layer_source(name: str, lay: dict, deform_source: str) -> str:
    cls = lay["classification"]
    if cls == "synthetic":
        return "insar.simulation.seed_synthetic"
    if name in _DEFORMATION:
        return deform_source
    if cls == "derived":
        return "insar.postprocess"
    if name in ("footprints", "building_heights") and cls == "external":
        code = lay.get("source_code") or ""
        if code not in _FOOTPRINT_SOURCE:
            raise Refused(f"footprints source_code {code!r} has no data_source mapping")
        return _FOOTPRINT_SOURCE[code]
    if name in ("environment_static", "environmental_index") and cls == "external":
        return "env.soilgrids_osm"
    if cls == "unavailable":
        return deform_source
    raise Refused(f"layer {name} with classification {cls!r} has no data_source mapping")


def _daterange(dr) -> Optional[str]:
    if not dr or len(dr) != 2:
        return None
    return f"[{dr[0]},{dr[1]}]"


def satellite_products(entry: dict) -> list[dict]:
    """One record per processed stack the manifest names. Only what it RECORDS is filled in; the
    rest is NULL and listed (join_insar records stack names, hashed MintPy products, the date range
    and quality, but no per-product platform, SLC ids, polarisation, software versions or licence)."""
    lay = entry["layers"]["velocity"]
    stacks = [s for s in str(lay.get("source_id") or "").split(",") if s]
    dirs = entry.get("flight_directions") or []
    out = []
    for ref in stacks or ["UNRECORDED"]:
        rec = {f: None for f in _SAT_FIELDS}
        rec["product_ref"] = ref
        # join_insar produces from MintPy SBAS run directories only (scripts/join_insar.run_join).
        rec["product_type"] = "mintpy_sbas_stack"
        rec["processing_software"] = "MintPy"
        rec["quality"] = lay.get("quality")
        if len(stacks) == 1 and len(dirs) == 1:
            rec["orbit_direction"] = dirs[0]
        rec["missing_metadata"] = sorted(f for f in _SAT_FIELDS if rec[f] is None)
        out.append(rec)
    return out


def simulation_attrs(entry: dict) -> dict:
    sim = entry.get("simulation") or {}
    rec = {"generator": sim.get("generator") or f"InSAR producer {entry.get('producer', 'UNRECORDED')}",
           "generator_version": sim.get("generator_version"), "random_seed": sim.get("random_seed"),
           "seed_derivation": sim.get("seed_derivation"), "scenario": sim.get("scenario"),
           "parameters": sim.get("parameters") or {}, "crs": sim.get("crs"), "units": sim.get("units")}
    rec["missing_metadata"] = sorted(f for f in _SIM_FIELDS if rec[f] is None)
    return rec


# ---- writing --------------------------------------------------------------------------------------

def _x(conn: Connection, sql: str, **kw):
    return conn.execute(text(sql), kw)


def _register_generation(conn: Connection, gen: Generation) -> tuple[str, bool]:
    row = _x(conn, """SELECT generation_uid::text, manifest_sha256 FROM dataset_generation
                       WHERE source_system = :s AND external_generation_id = :g""", s=SOURCE_SYSTEM, g=gen.id).first()
    if row is not None:
        if row[1] != gen.manifest_sha256:
            raise Refused(f"generation {gen.id} is already registered with manifest {row[1][:12]}…, not "
                          f"{gen.manifest_sha256[:12]}…: registered generations are immutable")
        return row[0], False
    origins = set()
    for e in gen.manifest.get("aois", {}).values():
        for lay in (e.get("layers") or {}).values():
            origins.add(_ORIGIN.get((lay or {}).get("classification"), "unavailable"))
    uid = _x(conn, """INSERT INTO dataset_generation (source_system, external_generation_id, manifest_sha256,
                          manifest_schema_version, created_at, producer, origin_summary, manifest)
                      VALUES (:s, :g, :h, :v, :c, CAST(:p AS jsonb), CAST(:o AS data_origin[]), CAST(:m AS jsonb))
                      RETURNING generation_uid::text""",
             s=SOURCE_SYSTEM, g=gen.id, h=gen.manifest_sha256, v=int(gen.manifest.get("schema_version") or 0),
             c=gen.manifest.get("created_at") or datetime.now(timezone.utc).isoformat(),
             p=json.dumps(gen.manifest.get("producer") or {}), o="{" + ",".join(sorted(origins)) + "}",
             m=json.dumps(gen.manifest)).scalar()
    _x(conn, """INSERT INTO publication_event (generation_uid, source_system, scope, action, reason)
                VALUES (CAST(:u AS uuid), :s, 'generation', 'registered', :r)""",
       u=uid, s=SOURCE_SYSTEM, r=f"manifest sha256 {gen.manifest_sha256}")
    return uid, True


def _run(conn: Connection, gen_uid: str, scope: str, kind: str, tool: str, *, tool_version=None,
         config_id=None, parameters=None) -> str:
    missing = [f for f, v in (("tool_version", tool_version), ("config_id", config_id)) if v is None]
    return _x(conn, """INSERT INTO processing_run (generation_uid, scope, run_kind, tool, tool_version, config_id,
                           parameters, missing_metadata)
                       VALUES (CAST(:g AS uuid), :s, :k, :t, :tv, :c, CAST(:p AS jsonb), CAST(:m AS text[]))
                       RETURNING run_uid::text""",
              g=gen_uid, s=scope, k=kind, t=tool, tv=tool_version, c=config_id,
              p=json.dumps(parameters or {}), m="{" + ",".join(missing) + "}").scalar()


def _observations(gen: Generation, code: str, prov_uids: dict, method: dict) -> tuple[list[tuple], dict]:
    """Building-level summary observations of one AOI, and the measured fraction."""
    b = gen.parquet("buildings", code, ["building_id", "centroid_lon", "centroid_lat", "velocity_sigma_mm_yr"])
    s = gen.parquet("subsidence", code, ["building_id", "observation_date", "velocity_mm_yr", "coherence"])
    per: dict[int, dict] = {}
    for bid, d, v, c in zip(*(s.column(n).to_pylist() for n in ("building_id", "observation_date",
                                                                    "velocity_mm_yr", "coherence"))):
        r = per.setdefault(bid, {"first": d, "last": d, "v": None, "coh": []})
        if d <= r["first"]:
            r["first"] = d
        if d >= r["last"]:
            r["last"], r["v"] = d, v
        if c is not None and math.isfinite(c):
            r["coh"].append(c)
    rows, measured = [], 0
    for bid, lon, lat, sig in zip(*(b.column(n).to_pylist() for n in ("building_id", "centroid_lon",
                                                                        "centroid_lat", "velocity_sigma_mm_yr"))):
        r = per.get(bid)
        if r is None or lon is None or lat is None:
            continue
        rng = f"[{r['first'].isoformat()}T00:00:00Z,{r['last'].isoformat()}T00:00:00Z]"
        subject = f"insar:{code}:building:{bid}"
        ok_sig = sig is not None and math.isfinite(sig) and sig >= 0
        if r["v"] is not None and math.isfinite(r["v"]):
            measured += 1
            rows.append((prov_uids["velocity"][0], prov_uids["velocity"][1], f"{bid}:vertical_velocity", subject,
                         "vertical_velocity", float(r["v"]), "mm/yr", float(sig) if ok_sig else None,
                         "1sigma" if ok_sig else "unknown", rng, lon, lat, method["velocity"]))
        if r["coh"]:
            rows.append((prov_uids["coherence"][0], prov_uids["coherence"][1], f"{bid}:coherence_mean", subject,
                         "coherence_mean", float(sum(r["coh"]) / len(r["coh"])), "1", None, "unknown", rng,
                         lon, lat, method["coherence"]))
    n = b.num_rows
    return rows, {"buildings": n, "buildings_with_velocity": measured,
                  "velocity_observed_fraction": round(measured / n, 6) if n else 0.0}


def _insert_observations(conn: Connection, rows: list[tuple], page: int = 2000) -> int:
    from psycopg2.extras import execute_values
    cur = conn.connection.cursor()
    try:
        for i in range(0, len(rows), page):
            execute_values(cur, """
                INSERT INTO observation (provenance_uid, origin_class, source_record_key, subject_ref, quantity,
                    value, unit, uncertainty, uncertainty_kind, observed_range, geom, position_accuracy_m,
                    position_accuracy_basis, method)
                VALUES %s""", rows[i:i + page],
                template="(%s::uuid, %s::data_origin, %s, %s, %s, %s, %s, %s, %s, %s::tstzrange, "
                         "ST_SetSRID(ST_MakePoint(%s, %s), 4326), NULL, 'not_assessed', %s)",
                page_size=page)
    finally:
        cur.close()
    return len(rows)


def publish_aoi(conn: Connection, gen: Generation, gen_uid: str, code: str, entry: dict, *, now=None) -> dict:
    # `now`: the date the freshness REPORTED here is computed against — the same one publish() gates on. (Until
    # 2026-12-05 the report used the wall clock whatever publish() was given: the gate and the disclosure could
    # disagree by the difference, and the disclosed age changed with the day the publication ran.)
    scope = f"aoi:{code}"
    if _x(conn, "SELECT 1 FROM provenance WHERE generation_uid = CAST(:g AS uuid) AND scope = :s",
          g=gen_uid, s=scope).first():
        return {"aoi": code, "status": "already published", "observations": 0}
    layers = entry["layers"]
    origin = deformation_origin(entry)
    deform_source = ("insar.sentinel1.hyp3_mintpy" if origin == "satellite_derived"
                     else "insar.simulation.seed_synthetic")
    run_uid, run_kind = None, None
    if origin == "simulated":
        sim = simulation_attrs(entry)
        run_uid = _run(conn, gen_uid, scope, "simulation", sim["generator"], tool_version=sim["generator_version"],
                       parameters={"producer": entry.get("producer")})
        _x(conn, """INSERT INTO simulation_run (run_uid, generator, generator_version, random_seed, seed_derivation,
                        scenario, parameters, crs, units, missing_metadata)
                    VALUES (CAST(:r AS uuid), :g, :gv, :rs, :sd, :sc, CAST(:p AS jsonb), :crs, CAST(:u AS jsonb),
                        CAST(:m AS text[]))""",
           r=run_uid, g=sim["generator"], gv=sim["generator_version"], rs=sim["random_seed"],
           sd=sim["seed_derivation"], sc=sim["scenario"], p=json.dumps(sim["parameters"]), crs=sim["crs"],
           u=None if sim["units"] is None else json.dumps(sim["units"]), m="{" + ",".join(sim["missing_metadata"]) + "}")
        run_kind = "simulation"
    elif origin == "satellite_derived":
        vel = layers["velocity"]
        run_uid = _run(conn, gen_uid, scope, "satellite_processing", "scripts.join_insar",
                       config_id=vel.get("config_id") or None,
                       parameters={"processing_mode": entry.get("processing_mode"),
                                   "flight_directions": entry.get("flight_directions"),
                                   "reference": entry.get("reference")})
        inputs = {i["path"]: i for name in _DEFORMATION + ("footprints",)
                  for i in (layers.get(name) or {}).get("inputs") or []}
        for p, i in sorted(inputs.items()):
            _x(conn, """INSERT INTO processing_input (run_uid, input_path, sha256, bytes, role)
                        VALUES (CAST(:r AS uuid), :p, :h, :b, :role)""",
               r=run_uid, p=p, h=i["sha256"], b=i.get("bytes"),
               role="footprints" if p in {x["path"] for x in layers["footprints"].get("inputs") or []}
               else "mintpy_product")
        for prod in satellite_products(entry):
            _x(conn, """INSERT INTO satellite_product (run_uid, product_ref, product_type, processing_software,
                            orbit_direction, quality, missing_metadata)
                        VALUES (CAST(:r AS uuid), :ref, :pt, :ps, :od, CAST(:q AS jsonb), CAST(:m AS text[]))""",
               r=run_uid, ref=prod["product_ref"], pt=prod["product_type"], ps=prod["processing_software"],
               od=prod["orbit_direction"], q=None if prod["quality"] is None else json.dumps(prod["quality"]),
               m="{" + ",".join(prod["missing_metadata"]) + "}")
        run_kind = "satellite_processing"
    else:
        raise Refused(f"{code}: deformation origin {origin!r} cannot be published")

    base = {_ORIGIN[(layers[n] or {}).get("classification")] for n in layers
            if (layers[n] or {}).get("classification") not in ("derived", "unavailable")}
    prov_uids: dict[str, tuple[str, str]] = {}
    observed = _daterange(entry.get("acquisition_range")) or _daterange(
        (entry.get("simulation") or {}).get("parameters", {}).get("epochs"))
    for name, lay in sorted(layers.items()):
        cls = lay["classification"]
        o = _ORIGIN[cls]
        basis = sorted(base) if o == "derived" else [o]
        own_run = o in ("simulated", "satellite_derived")
        lims = list(lay.get("limitations") or []) + list(entry.get("limitations") or [])
        uid = _x(conn, """INSERT INTO provenance (generation_uid, scope, layer, origin_class, basis_origins, source_id,
                              source_classification, source_ref, run_uid, run_kind, method, limitations,
                              observed_range, crs, quality)
                          VALUES (CAST(:g AS uuid), :s, :l, CAST(:o AS data_origin), CAST(:b AS data_origin[]), :src,
                              :sc, :ref, CAST(:r AS uuid), :rk, :m, CAST(:lim AS text[]), CAST(:dr AS daterange),
                              :crs, CAST(:q AS jsonb))
                          RETURNING provenance_uid::text""",
                 g=gen_uid, s=scope, l=name, o=o, b="{" + ",".join(basis) + "}",
                 src=_layer_source(name, lay, deform_source), sc=cls, ref=str(lay.get("source_id") or ""),
                 r=run_uid if own_run else None, rk=run_kind if own_run else None,
                 m=lay.get("method") or "UNRECORDED", lim=_text_array(lims),
                 dr=observed if o in ("simulated", "satellite_derived") else None,
                 crs="EPSG:4326" if name in _DEFORMATION else None,
                 q=json.dumps(lay.get("quality") or {})).scalar()
        prov_uids[name] = (uid, o)
    rows, quality = _observations(gen, code, prov_uids, {n: layers[n].get("method") or "UNRECORDED"
                                                         for n in ("velocity", "coherence")})
    n = _insert_observations(conn, rows)
    return {"aoi": code, "status": "published", "deformation_origin": origin, "observations": n, **quality,
            "freshness": _insar_quality().entry_freshness(entry, now=now)}


def _text_array(items: Iterable[str]) -> str:
    return "{" + ",".join('"' + str(i).replace("\\", "\\\\").replace('"', '\\"') + '"' for i in items) + "}"


def stale_aois(gen: Generation, codes: list[str], *, now=None) -> dict[str, dict]:
    """{aoi: freshness} of the satellite-derived AOIs whose newest acquisition is older than the
    provisional freshness limit (scripts/quality.FRESHNESS_DAYS)."""
    q = _insar_quality()
    out = {}
    for c in codes:
        f = q.entry_freshness(gen.manifest["aois"][c], now=now)
        if f["state"] == "stale":
            out[c] = f
    return out


def building_summaries(conn: Connection, gen: Generation, code: str, *, now=None) -> dict:
    """Every building of one AOI of a generation, keyed by the permanent identity the twin's registry
    resolves for its native reference — the OPEN `asset_xref` row of source `insar.building_id` whose
    `source_version` is THIS generation (twin/identity/references.py). Nothing is derived from the
    building number: a building without such a reference has `wsp_id: null` and
    `identity_state: "unresolved"`. The building list comes from the generation's own Parquet
    (checksum-verified), so a building the publication wrote no observation for — no measured pixel —
    is still listed, as `unobserved` / coverage state `unavailable` (ADR-0009)."""
    entry = (gen.manifest.get("aois") or {}).get(code)
    if entry is None:
        raise Refused(f"generation {gen.id} has no AOI {code!r}")
    origin = deformation_origin(entry)
    q = _insar_quality()
    fresh = q.entry_freshness(entry, now=now)
    b = gen.parquet("buildings", code, ["building_id", "footprint_source", "osm_id", "open_buildings_id",
                                         "velocity_sigma_mm_yr", "closure_rms_rad", "trend_r2",
                                         "decomposition_mode"]).to_pydict()
    # The identity's lifecycle status is read with the reference: a retirement (incl. a D-1 withdrawal of an incorrect
    # footprint), a demolition, a split or a merge ends an identity but leaves the native reference OPEN (it is the
    # record of what was linked). An ended identity is never presented as the building's current identity
    # (2026-12-05 — until then it was reported `resolved`).
    refs = {r[0]: (r[1], r[2], r[3]) for r in _x(conn, """
        SELECT x.external_id, s.wsp_id, x.review_state, s.status
          FROM asset_xref x JOIN asset s ON s.asset_uid = x.asset_uid
         WHERE x.source_id = 'insar.building_id' AND x.valid_to IS NULL AND x.source_version = :g
           AND x.external_id LIKE :p""", g=gen.id, p=f"insar:{code}:building:%").all()}
    obs: dict[str, dict] = {}
    for subject, quantity, value, unc in _x(conn, """
            SELECT o.subject_ref, o.quantity, o.value, o.uncertainty
              FROM observation o JOIN provenance p ON p.provenance_uid = o.provenance_uid
              JOIN dataset_generation g ON g.generation_uid = p.generation_uid
             WHERE g.source_system = :s AND g.external_generation_id = :g AND p.scope = :sc""",
            s=SOURCE_SYSTEM, g=gen.id, sc=f"aoi:{code}").all():
        obs.setdefault(subject, {})[quantity] = (value, unc)
    drift_ok = q.aoi_quality(entry)["horizontal_drift"]["reportable"]
    rows = []
    for i, bid in enumerate(b["building_id"]):
        subject = f"insar:{code}:building:{bid}"
        ref = refs.get(subject)
        sig = b["velocity_sigma_mm_yr"][i]
        has_pixel = sig is not None and math.isfinite(sig)
        vel = (obs.get(subject) or {}).get("vertical_velocity")
        if not has_pixel or vel is None:
            state, coverage = "unobserved", "unavailable"
        elif origin == "simulated":
            state, coverage = "simulated", "not_acquired"
        else:
            state, coverage = "measured", ("outdated" if fresh["state"] == "stale" else "processed_awaiting_qc")
        seen = state != "unobserved"
        cl = b["closure_rms_rad"][i]
        current = ref is not None and ref[2] == "active"
        rows.append({
            "wsp_id": ref[0] if current else None,
            "identity_state": "resolved" if current else ("ended" if ref else "unresolved"),
            "reference_review_state": ref[1] if ref else None,
            **({"ended_identity": {"wsp_id": ref[0], "status": ref[2]}} if ref and not current else {}),
            "native": {"external_id": subject, "building_id": bid, "aoi_code": code,
                       "footprint_source": b["footprint_source"][i],
                       "source_footprint_id": {"open_buildings_id": b["open_buildings_id"][i], "osm_id": b["osm_id"][i]}},
            "generation_id": gen.id,
            "measurement": {"state": state, "coverage_state": coverage,
                            "deformation_origin": origin if seen else "unavailable",
                            "velocity_mm_yr": vel[0] if seen else None,
                            "velocity_sigma_mm_yr": vel[1] if seen else None,
                            "coherence_mean": ((obs.get(subject) or {}).get("coherence_mean") or (None,))[0] if seen else None,
                            "trend_r2": b["trend_r2"][i] if seen else None,
                            "closure_rms_rad": cl if seen and cl is not None and math.isfinite(cl) else None},
            "horizontal_drift": "unavailable" if not (seen and drift_ok and b["decomposition_mode"][i] == "decomposed_2look")
            else "measured (validated ascending + descending decomposition; values stay in the analytical store)",
        })
    n = len(rows)
    resolved = sum(1 for r in rows if r["wsp_id"])
    ended = sum(1 for r in rows if r["identity_state"] == "ended")
    states = {k: sum(1 for r in rows if r["measurement"]["state"] == k) for k in ("measured", "simulated", "unobserved")}
    return {"format": "pe-twin-insar-building-summaries/1", "generation": gen.id,
            "manifest_sha256": gen.manifest_sha256, "aoi": code, "deformation_origin": origin,
            "freshness": fresh, "external_validation": q.NOT_VALIDATED,
            "identity_mechanism": "twin asset_xref (source insar.building_id, open reference of this generation)",
            "counts": {"buildings": n, "identity_resolved": resolved, "identity_ended": ended,
                       "identity_unresolved": n - resolved - ended, **states},
            "summaries": rows}


def activate(conn: Connection, gen_uid: str, codes: list[str], reason: str) -> None:
    for code in codes:
        ev = _x(conn, """INSERT INTO publication_event (generation_uid, source_system, scope, action, reason)
                         VALUES (CAST(:g AS uuid), :s, :sc, 'activated', :r) RETURNING event_uid::text""",
                g=gen_uid, s=SOURCE_SYSTEM, sc=f"aoi:{code}", r=reason).scalar()
        _x(conn, """INSERT INTO active_publication (source_system, scope, generation_uid, event_uid, activated_at)
                    VALUES (:s, :sc, CAST(:g AS uuid), CAST(:e AS uuid), clock_timestamp())
                    ON CONFLICT (source_system, scope) DO UPDATE
                       SET generation_uid = EXCLUDED.generation_uid, event_uid = EXCLUDED.event_uid,
                           activated_at = EXCLUDED.activated_at""",
           s=SOURCE_SYSTEM, sc=f"aoi:{code}", g=gen_uid, e=ev)


def plan(gen: Generation, expect_origin: str, aois: Optional[list[str]]) -> list[str]:
    """Validate the selected AOIs and the stated expectation; returns the AOI codes. Raises Refused."""
    if expect_origin not in ORIGINS:
        raise Refused(f"--expect-origin must be one of {ORIGINS}")
    entries = gen.manifest.get("aois") or {}
    codes = sorted(entries) if not aois else list(dict.fromkeys(aois))
    unknown = [c for c in codes if c not in entries]
    if unknown:
        raise Refused(f"generation {gen.id} has no AOI {unknown}")
    prov = _insar_provenance()
    problems = []
    for c in codes:
        errs = prov.validate_aoi_entry(c, entries[c])
        problems += errs
        if not errs and deformation_origin(entries[c]) != expect_origin:
            problems.append(f"{c}: deformation is {deformation_origin(entries[c])} "
                            f"(InSAR status {entries[c].get('status')!r}), but {expect_origin} was expected — "
                            "refusing: a missing real dataset is never replaced by simulated data, and simulated "
                            "data is never published as real")
    if problems:
        raise Refused("; ".join(problems))
    return codes


def publish(engine, data_dir: Path, *, expect_origin: str, generation: Optional[str] = None,
            aois: Optional[list[str]] = None, activate_it: bool = False, check_ready: bool = True,
            allow_stale: bool = False, now=None) -> dict:
    """Plan, check readiness, write — or refuse. The refusal is recorded when the database is reachable.
    Activating a stale satellite-derived AOI needs `allow_stale` (module docstring)."""
    from PE.twin import schema_check
    gen_id = generation
    try:
        gen = Generation(data_dir, generation)
        gen_id = gen.id
        codes = plan(gen, expect_origin, aois)
        stale = stale_aois(gen, codes, now=now)
        if activate_it and stale and not allow_stale:
            raise Refused("; ".join(
                f"{c}: the newest acquisition ({f['last_acquisition']}) is {f['age_days']} days old — beyond the "
                f"provisional {f['limit_days']}-day freshness limit" for c, f in sorted(stale.items()))
                + "; a stale stack is not activated (republish without --activate to register it, or pass "
                  "--allow-stale to activate it knowingly)")
        with engine.begin() as conn:
            if check_ready:
                found = schema_check.ready(conn)
                if found:
                    raise Refused("twin database not ready: " + "; ".join(found[:10]))
            gen_uid, new = _register_generation(conn, gen)
            results = [publish_aoi(conn, gen, gen_uid, c, gen.manifest["aois"][c], now=now) for c in codes]
            if activate_it:
                activate(conn, gen_uid, codes, f"publish_insar --expect-origin {expect_origin}"
                         + (f" --allow-stale (stale: {', '.join(sorted(stale))})" if stale else ""))
        return {"generation": gen.id, "generation_uid": gen_uid, "registered": new, "expect_origin": expect_origin,
                "activated": activate_it, "stale_aois": sorted(stale), "aois": results}
    except Refused as exc:
        try:
            with engine.begin() as conn:
                _x(conn, """INSERT INTO publication_event (generation_uid, source_system, scope, action, reason)
                            VALUES (NULL, :s, :sc, 'refused', :r)""",
                   s=SOURCE_SYSTEM, sc=f"generation:{gen_id or 'unresolved'}", r=str(exc)[:4000])
        except SQLAlchemyError:
            pass                                       # the refusal itself is still raised and printed
        raise


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m PE.twin.publish_insar", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data-dir", type=Path, required=True, help="the InSAR data directory (INSAR_DATA_DIR)")
    ap.add_argument("--generation", default="active", help="generation id, or 'active' (default)")
    ap.add_argument("--aoi", action="append", help="AOI code (repeatable; default: every AOI of the generation)")
    ap.add_argument("--expect-origin", required=True, choices=ORIGINS,
                    help="the deformation origin the operator expects: a mismatch refuses the run")
    ap.add_argument("--activate", action="store_true", help="also make it the active publication per AOI")
    ap.add_argument("--allow-stale", action="store_true",
                    help="activate even when a satellite-derived AOI is older than the freshness limit (recorded)")
    ap.add_argument("--summaries", type=Path,
                    help="after publishing, write the building summaries keyed by wsp_id to this file (mode 0600)")
    a = ap.parse_args(argv)
    from PE.twin import db
    try:
        eng = db.runtime_engine(verify=False, application_name="twin-publish-insar")
    except db.ConfigurationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    try:
        out = publish(eng, a.data_dir, expect_origin=a.expect_origin, generation=a.generation, aois=a.aoi,
                      activate_it=a.activate, allow_stale=a.allow_stale)
        if a.summaries:
            gen = Generation(a.data_dir, out["generation"])
            with eng.connect() as conn:
                docs = [building_summaries(conn, gen, r["aoi"]) for r in out["aois"]]
            import os
            fd = os.open(a.summaries, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"format": "pe-twin-insar-building-summaries-set/1", "aois": docs}, f, indent=1, default=str)
            out["summaries"] = {"out": str(a.summaries), "counts": {d["aoi"]: d["counts"] for d in docs}}
    except Refused as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 1
    except SQLAlchemyError as exc:
        detail = getattr(exc, "orig", None) or exc
        print(f"error: {type(detail).__name__}: {str(detail).strip()}", file=sys.stderr)
        return 2
    finally:
        eng.dispose()
    print(json.dumps(out, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
