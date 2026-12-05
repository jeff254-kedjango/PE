"""Scientific provenance of an AOI's data, layer by layer (docs/DATASETS.md).

The authority is the MANIFEST of the active dataset generation (scripts/datasets.py), not a
sidecar a writer can flip: every AOI entry classifies each data layer, and the AOI's overall status
is DERIVED from those classifications — then cross-checked against the rows in the generation's
database (datasets.validate_generation). Nothing can claim `insar` without validated lineage.

Layer classifications:

  measured     produced from satellite observations by a recorded, hashed processing run
               (MintPy SBAS outputs joined to footprints by scripts/join_insar.py)
  derived      computed from other layers (heights imputed from footprint attributes, risk
               scores, block aggregates) — only as real as its inputs
  external     taken from an external dataset (Google Open Buildings / OpenStreetMap footprints,
               SoilGrids / OSM context), recorded with its source; not independently verified here
  synthetic    generated demonstration data (scripts/seed_synthetic.py, phenomena.py)
  unavailable  no value exists (e.g. east-west drift of a single-look stack): never filled in

Overall AOI status — the three-state interface the bundle header (`data_provenance`) and the
frontend have always used, now derived, never asserted:

  insar      footprints `external` AND velocity, displacement time series and coherence all
             `measured` (with hashed inputs)
  partial    footprints `external`, deformation not measured
  synthetic  anything else — including missing, unreadable or contradictory provenance
"""
from __future__ import annotations

import re
from typing import Literal

Provenance = Literal["synthetic", "partial", "insar"]
STATUSES: tuple[str, ...] = ("synthetic", "partial", "insar")
CLASSES: tuple[str, ...] = ("measured", "derived", "external", "synthetic", "unavailable")
DEFORMATION = ("velocity", "displacement_time_series", "coherence")
LAYERS: tuple[str, ...] = ("footprints", "building_heights", "environment_static", "environmental_index",
                           *DEFORMATION, "horizontal_drift", "derived_indicators")
# What each layer may truthfully be. A footprint is never "measured"; risk indicators are always
# derived; deformation is measured, synthetic or absent — nothing else.
ALLOWED: dict[str, frozenset[str]] = {
    "footprints":               frozenset({"external", "synthetic"}),
    "building_heights":         frozenset({"external", "derived", "synthetic", "unavailable"}),
    "environment_static":       frozenset({"external", "derived", "synthetic", "unavailable"}),
    "environmental_index":      frozenset({"external", "derived", "synthetic", "unavailable"}),
    "velocity":                 frozenset({"measured", "synthetic", "unavailable"}),
    "displacement_time_series": frozenset({"measured", "synthetic", "unavailable"}),
    "coherence":                frozenset({"measured", "synthetic", "unavailable"}),
    "horizontal_drift":         frozenset({"measured", "synthetic", "unavailable"}),
    "derived_indicators":       frozenset({"derived"}),
}
PROCESSING_MODES = ("none", "single_look", "decomposition")
# Every AOI entry must carry this disclosure: an AOI where nothing concerning was observed is NOT
# an AOI whose buildings were shown to be safe (and an unmeasured building is not a stable one).
NO_SAFETY_CLAIM = "an absence of concerning observations is not evidence that a building is safe"
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def derive_status(layers: dict) -> Provenance:
    """The overall status the layers support — the only way an AOI gets a status."""
    try:
        fp = layers["footprints"]["classification"]
        deformation = [layers[n]["classification"] for n in DEFORMATION]
    except (KeyError, TypeError):
        return "synthetic"
    if fp != "external":
        return "synthetic"
    return "insar" if all(c == "measured" for c in deformation) else "partial"


def validate_aoi_entry(code: str, entry: dict) -> list[str]:
    """Every way an AOI's manifest entry can be wrong, incomplete or self-contradictory."""
    errs: list[str] = []
    if not isinstance(entry, dict):
        return [f"{code}: entry is not an object"]
    layers = entry.get("layers")
    if not isinstance(layers, dict):
        return [f"{code}: no layers"]
    for name in LAYERS:
        lay = layers.get(name)
        if not isinstance(lay, dict):
            errs.append(f"{code}: layer {name} missing")
            continue
        cls = lay.get("classification")
        if cls not in CLASSES:
            errs.append(f"{code}: layer {name} has unknown classification {cls!r}")
            continue
        if cls not in ALLOWED[name]:
            errs.append(f"{code}: layer {name} cannot be {cls!r} (allowed: {sorted(ALLOWED[name])})")
        for field in ("source", "method", "limitations"):
            if field not in lay:
                errs.append(f"{code}: layer {name} lacks {field!r}")
        if cls == "measured":
            inputs = lay.get("inputs") or []
            if not inputs or not all(isinstance(i, dict) and _SHA256.match(str(i.get("sha256", "")))
                                     and i.get("path") for i in inputs):
                errs.append(f"{code}: measured layer {name} has no hashed input lineage")
            if not lay.get("config_id"):
                errs.append(f"{code}: measured layer {name} has no processing configuration id")
            dr = lay.get("date_range") or []
            if len(dr) != 2 or not all(_DATE.match(str(d)) for d in dr) or dr[0] > dr[1]:
                errs.append(f"{code}: measured layer {name} has no valid acquisition date range")
        if cls == "synthetic" and not (isinstance(lay.get("limitations"), list) and lay["limitations"]):
            errs.append(f"{code}: synthetic layer {name} does not disclose that it is generated "
                        "(no limitation recorded)")
        if cls in ("synthetic", "unavailable") and (lay.get("inputs") or lay.get("config_id")):
            errs.append(f"{code}: {cls} layer {name} carries measurement lineage (inputs / config_id) — "
                        "only a measured layer may")
        if cls == "external" and not lay.get("source_id"):
            errs.append(f"{code}: external layer {name} has no source identifier")
        if name == "footprints" and lay.get("source_code") not in ("open_buildings", "osm", "synthetic"):
            errs.append(f"{code}: footprints layer has no recognised source_code")
    extra = set(layers) - set(LAYERS)
    if extra:
        errs.append(f"{code}: unknown layer(s) {sorted(extra)}")
    if errs:
        return errs
    c = {n: layers[n]["classification"] for n in LAYERS}
    deform = {c[n] for n in DEFORMATION}
    if "measured" in deform and len(deform) > 1:
        errs.append(f"{code}: velocity / displacement / coherence must be measured together "
                    f"(got {[c[n] for n in DEFORMATION]})")
    if "measured" in deform and c["footprints"] != "external":
        errs.append(f"{code}: measured deformation joined to non-external footprints")
    mode = (entry.get("processing_mode") or {}).get("processed")
    if mode not in PROCESSING_MODES:
        errs.append(f"{code}: processed mode {mode!r} unknown")
    dirs = set(entry.get("flight_directions") or [])
    if c["horizontal_drift"] == "measured" and (mode != "decomposition"
                                                or not {"ASCENDING", "DESCENDING"} <= dirs):
        errs.append(f"{code}: measured east-west drift requires a validated ASC+DESC decomposition "
                    f"(processed={mode}, directions={sorted(dirs)})")
    if "measured" in deform and mode == "none":
        errs.append(f"{code}: measured deformation but processed mode 'none'")
    if mode == "single_look" and c["horizontal_drift"] != "unavailable":
        errs.append(f"{code}: a single-look stack has no east-west drift (it must be 'unavailable', "
                    f"got {c['horizontal_drift']!r})")
    if "measured" not in deform and mode != "none":
        errs.append(f"{code}: processed mode {mode!r} but no measured deformation")
    # The ≥ 24-epoch gate, at the manifest (M7; scripts/quality.py): measured velocity records the epoch
    # count of every stack it came from, and none is below the floor.
    from scripts import quality
    errs += quality.entry_temporal_errors(code, entry)
    # …and the pre-join gates (GACOS, EPSG, no-data / degenerate velocity, product completeness) passed for each.
    errs += quality.entry_gate_errors(code, entry)
    lims = entry.get("limitations")
    if not isinstance(lims, list) or NO_SAFETY_CLAIM not in lims:
        errs.append(f"{code}: entry lacks the disclosure {NO_SAFETY_CLAIM!r}")
    status = entry.get("status")
    if status not in STATUSES:
        errs.append(f"{code}: unknown status {status!r}")
    elif status != derive_status(layers):
        errs.append(f"{code}: status {status!r} contradicts its layers (they support "
                    f"{derive_status(layers)!r})")
    return errs


def get_provenance(aoi_code: str) -> Provenance:
    """Overall status of one AOI in the ACTIVE dataset generation. 'synthetic' when there is no
    valid active generation or the AOI is not in it — never optimistic."""
    from scripts import datasets
    try:
        manifest = datasets.load_active_manifest()
    except datasets.DatasetError:
        return "synthetic"
    entry = (manifest or {}).get("aois", {}).get(aoi_code)
    if not entry or validate_aoi_entry(aoi_code, entry):
        return "synthetic"
    return derive_status(entry["layers"])
