# dev/landslide — M9 landslide terrain screening (REGIONAL · PROVISIONAL · UNVALIDATED)

Terrain factor layers and one unitless screening index for Nairobi, Mombasa and Nakuru (Nakuru first), derived from
the accepted M3 surface model and its slope product, plus the harness that keeps training, calibration and held-out
validation apart for the day a landslide inventory exists. Record:
[22 — M9 landslide susceptibility screening](../../docs/insar-city-digital-twin/22-m9-landslide-susceptibility-screening.md).

**What this is not.** Not a probability of landslide occurrence, not a hazard or risk classification, not a
professionally verified assessment, not site-level. Nothing is trained: there are no labels (DS-LS-004 is
unavailable; NASA COOLR / LHASA are not acquired). The index weights are engineering assumptions. The surface is the
Copernicus DEM GLO-30 **Digital Surface Model** — buildings and canopy are in it; it is not bare-earth terrain. A
cell without a value is missing: it is not stable ground and not low susceptibility.

System Python 3.10 + GDAL 3.4.1 + numpy, as `dev/m3qa`, `dev/rainfall` and `dev/flood`; no new dependency. Nothing is
downloaded.

```bash
cd dev
/usr/bin/python3 -m landslide baseline                       # what is ACTUALLY on disk (datasets, licences, checksums, inventory search)
/usr/bin/python3 -m landslide run --data-root ~/.local/share/pe-m3-inputs     # → ~/.local/share/pe-m9-landslide/runs/<run id>/
/usr/bin/python3 -m landslide verify ~/.local/share/pe-m9-landslide/runs/<run id>
/usr/bin/python3 -m landslide validation-status --run-dir <run dir> --search-root ~   # the gate record: NOT VERIFIED — DATA-BLOCKED
/usr/bin/python3 -m landslide auc --index I.tif --labels L.tif --evidence synthetic_fixture
/usr/bin/python3 -m unittest discover -s landslide/tests -t . -v
```

`PE_M9_LANDSLIDE_ROOT` (default `~/.local/share/pe-m9-landslide`) is the output root; `PE_M3_DERIVED_ROOT` and
`PE_M3_DATA_ROOT` are read as in `dev/m3qa`. The run refuses to write into the M3 areas or the M8 root. The output
root is shared by everything on the host that uses this default: **list it before removing anything in it** — a run
directory is identified by its run id, and another engineer's runs may be beside yours.

## Modules

| Module | What it holds |
|---|---|
| `spec.py` | constants only (no GDAL): CRS, NoData, layers, the index formula and weights, limitations, and `INPUT_DECISIONS` — per candidate dataset whether it is on disk, used, and why |
| `terrain.py` | numpy only: Horn gradient (the M3 slope's derivatives), aspect, profile / plan curvature (Zevenbergen & Thorne), local relief, the index |
| `pipeline.py` | the run: verified M3 inputs (`flood.pipeline.load_m3`, the reader M8 uses) → row blocks → COGs, STAC, manifest, bundle; `verify` |
| `validation.py` | ROC AUC (midranks, single class = UNDEFINED, NoData excluded and counted), same-grid / same-CRS refusals, evidence classes, the EMPTY registry of approved protocols, the data-blocked record |
| `learning.py` | blocked spatial split with an interior buffer, temporal split, logistic fit, Platt calibration, held-out scoring — **synthetic fixtures only; not used by the run** |
| `baseline.py` | the data baseline of a host, read from the registries and the disk |

## Inputs and rules

| Input | Use |
|---|---|
| M3 `m3_dem_glo30_dsm_epsg32737_30m` (DSM, EPSG:32737, 30 m, NoData −9999, unit metre) | read; verified against the M3 derived manifest |
| M3 `m3_slope_dsm_glo30_epsg32737_30m` (Horn 1981, degree) | **reused as it is**; checked on every cell against Horn's slope of the surface model; never recomputed into a second slope product |
| M3 corrected processing extents (county ∪ Level-12 upstream catchments + 2 km) and selected catchments | the domain; the county boundary never clips (with `--data-root` it only counts cells) |
| land cover, soil, rainfall (TAMSAT / IMERG / CHIRPS — three separate entries), HydroRIVERS, contributing area / TWI, geology, inventory | **not used** — `spec.INPUT_DECISIONS` gives the reason for each; recorded in every manifest |

- **CRS** is verified, never assumed (`m3qa.geo.require_crs`): no CRS, an unreadable CRS or anything but EPSG:32737
  stops the run. Surface model and slope must be on one grid. **Nothing is resampled**: outputs are on the M3 grid.
- **NoData** is −9999 in every file and stays NoData: a cell whose 3 × 3 (gradient, curvature) or 11 × 11 (relief)
  window leaves the raster or holds a missing height has no value; a cell whose gradient is exactly zero (flattened
  water) has no aspect, no curvature and therefore **no index**. Valid and missing cells are counted per layer and county.
- **Deterministic**: the run id is the hash of the model version, the parameters and every input checksum; the same
  inputs give byte-identical files (single-threaded COG encoding). An existing run directory is verified, never replaced.

## Layers (Float32 COG, EPSG:32737, 30 m, labelled regional)

| Layer | Unit | Quantity |
|---|---|---|
| `landslide_factor_aspect` | degree | direction of steepest descent, clockwise from grid north, [0, 360) |
| `landslide_factor_profile_curvature` | 1/m | second derivative along the slope direction (positive = concave) |
| `landslide_factor_plan_curvature` | 1/m | second derivative across the slope direction (positive = convergent hollow) |
| `landslide_factor_local_relief` | m | max − min of the surface in the 11 × 11 cell window (330 m) |
| `landslide_screening_index` | 1 | `0.60·S + 0.25·R + 0.15·C`, `S = sin β` (M3 slope), `R = min(relief / 330 m, 1)`, `C = clip(plan curvature × 30 m, 0, 1)` |

The index orders cells by terrain geometry in [0, 1]. No threshold on it has an established meaning and none is
supplied; no classes are produced. Its weights are assumptions of version 1.0.0, not fitted to anything.

Per county the manifest also records: grid, extent / domain / NoData cells, the slope statistics and a slope table
(reporting bins, not classes), and the **steep-terrain portion** — the domain cells at or above the county's own
95th-percentile slope, with the statistics of every factor over it. For Nakuru this is the escarpment-focused
summary; it is a descriptive subset derived from the data, not a mapped escarpment and not a hazard zone.

## Validation — NOT VERIFIED — DATA-BLOCKED

`validation.py` implements the AUC of 05 §6.7 and decides what a score is evidence of:

- `synthetic_fixture` → always NOT VERIFIED (a software test, never accuracy);
- `independent_real` → needs the inventory's record (`INVENTORY_FIELDS`: source, provider, licence, authorisation,
  event dates, geometry type, mapping method, completeness, positional uncertainty, definition of the non-landslide
  samples, SHA-256), the bundle of the scored run, and `fitted_on`; the inventory must not be an input or product of
  the run nor anything the scored quantity was fitted on;
- a result is **formal** only under a protocol registered in `validation.APPROVED_PROTOCOLS` — which ships **empty**.
  `--protocol` only names one; nothing passed at run time can add to the registry. Until the Project Owner approves a
  protocol and threshold (0.75 is provisional), a real comparison is EXPLORATORY / NOT VERIFIED.

No inventory is on this host, so no AUC was computed and no observation was invented. The data requirements and the
procedure for when one arrives are `validation.DATA_REQUIREMENTS` and `validation.PROCEDURE` (also in doc 22 §6).

## Tests

`landslide/tests` (62 tests, synthetic fixtures with explicit CRS): factor math on a plane, a cone and a ridge; NoData
propagation; CRS refusal (missing, unreadable, incompatible); grid mismatch and a slope that is not the slope of its
surface; block-size independence; determinism and reproduction; verify and tamper detection (including a re-signed
bundle that claims validation); input decisions and rainfall-provider separation; AUC (ties, single class, NoData,
pair-counting cross-check); evidence rules and the empty registry; blocked split without spatial leakage; temporal
split; the three learning steps on three folds. Twin side: `twin/tests/test_ingest_landslide.py`,
`twin/tests/test_twin_api_landslide.py`. CI: step `landslide-unittest` of the twin tier (`ci/test-backend.sh`).
