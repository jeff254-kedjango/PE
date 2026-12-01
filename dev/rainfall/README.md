# dev/rainfall — TAMSAT 3.1 and NASA GPM IMERG V07B rainfall for the digital twin

Acquisition, processing, validation and twin integration of monthly rainfall from the two supported providers
([ADR-0013](../../docs/insar-city-digital-twin/decisions/ADR-0013-rainfall-providers-tamsat-imerg.md)). CHIRPS is no
longer a rainfall dependency. The accepted M3 CHIRPS crops stay in the M3 data root as that generation's record.

**Both providers are satellite-derived estimates, not rain-gauge measurements, and they are not interchangeable.**
They differ in method, grid and unit. Each is its own layer and its own data source, and nothing here merges, averages
or substitutes one for the other.

| | TAMSAT 3.1 (`--provider tamsat`) | NASA GPM IMERG V07B (`--provider imerg`) |
|---|---|---|
| File | `rfeYYYY_MM.v3.1.nc` (netCDF), array `/rfe` | `3B-MO.MS.MRG.3IMERG.YYYYMM01-S000000-E235959.MM.V07B.HDF5`, array `/Grid/precipitation` |
| Method | Meteosat TIR cold-cloud duration, calibrated against a rain-gauge archive (calibration only) | GPM passive microwave + IR, Final Run, adjusted with GPCC monthly gauges |
| Quantity, unit | monthly **total**, `mm` | monthly **mean rate**, `mm/hr` (`× 24 × days` = monthly total) |
| Grid | 0.0375°, Africa; ocean NoData; stored `[time, lat, lon]`, north first | 0.1°, global; stored `[time, lon, lat]`, south first |
| Archive (measured 2026-11-30) | 1983-01 … 2026-10, 526 files, largest 6,401,934 B → download limit **8 MiB** | 1998-01 … 2025-09, 333 granules, largest 19,573,535 B → limit **24 MiB** |
| Published size | one-byte ranged GET (`Content-Range` total) | NASA CMR granule record (public, exact bytes) |
| Access | public HTTPS (`gws-access.jasmin.ac.uk`) | public metadata; **data needs NASA Earthdata Login** |
| Licence | CC BY 4.0 (TAMSAT Data Policy 2017, verified) | NASA EOSDIS open data guidance (text not verified) |
| Cite | Maidment et al. 2017 (doi:10.1038/sdata.2017.63); Tarnavsky et al. 2014; Maidment et al. 2014 | Huffman et al. 2023, doi:10.5067/GPM/IMERG/3B-MONTH/07 |

## Status

Three kinds of evidence are kept apart everywhere in this directory: **synthetic fixtures** (the unit tests: files
with each provider's structure and invented values), **real provider metadata** (archive listings, NASA CMR granule
records) and **real acquired provider data** (files downloaded from the provider). A row says "real data" only for
the third.

| Capability | TAMSAT 3.1 | IMERG V07B |
|---|---|---|
| Discovery, published sizes, download limits | **Verified on real provider metadata**: the 526-file archive was measured on 2026-11-30 (the figures are constants in `providers.py`; the listing itself is not kept in the repository) | **Verified on real provider metadata**: 333 granules via NASA CMR (2026-11-30); the CMR record of 2020-01 retrieved again on 2026-12-01 (17 953 168 bytes; **it publishes no checksum**) |
| Download: HTTPS policy, resume, size limit, exact-size check | **Verified on real acquired data (2026-12-01)**: 2020-01 … 2020-12, 12 of 12 files, 58 198 346 bytes, each at exactly its published size, first attempt; and a real interrupted download (killed at 786 432 bytes) resumed to the published size | **Implemented; verified on synthetic fixtures only**: the Earthdata login flow, redirects, resume and checksum comparison are tested against a local server. **Blocked for real data**: no NASA Earthdata Login account on the build host (the acquisition stops with exit status 3 before anything is sent to the login host — observed 2026-12-01) |
| Reading, orientation, cropping, NoData | **Verified on real acquired data**: the 12 files of 2020; `Grid.test_real_tamsat_file` compares the crop cell for cell with the provider's netCDF | **Implemented; verified on synthetic fixtures only** — files with IMERG's published structure (HDF5 name, `[time, lon, lat]`, south-first, float32 coordinates). **No real granule has been read.** The reader refuses a file whose unit, axes, lattice or time differ, so a real granule that deviates is refused, not misread |
| Validation, bundle, twin ingestion | **Verified on real acquired data**: validation PASS on all 7 checks for 2020 (measured values 0 – 792.3 mm; worst NoData inside the extents 0.0652 %, December); bundle `rainfall-bundle-7158ebc37352.json` (tool 1.2.0); ingested into a disposable twin database at schema 12 (12 raster assets, 5 verification counts 0, repeat ingest a no-op) | **Implemented; verified on synthetic fixtures and synthetic bundles only** |
| Reproducibility | **Verified on real acquired data**: the 12 files processed in two independent data roots give byte-identical crops and the same bundle (GDAL 3.4.1) | **Verified on synthetic fixtures only** |

The real TAMSAT evidence is of 2026-12-01: **two independent acquisitions** of the same 12 months were made that day
by the two engineering trajectories, and both data roots survive. Their 12 provider files are identical (SHA-256),
58 198 346 bytes each set, and the crops made from them are byte-identical across three data roots and two tool
versions (1.0.0 and 1.2.0). An earlier acquisition described in the commit of 2026-11-30 left no file or report and
is not relied on. One figure reported at the hand-over between the trajectories (58 206 538 bytes) does not match the
files on disk; the files give 58 198 346.

Since 1.2.0 the reader also checks what a file **says about itself**: the provider's real v3.1 files carry the root
attribute `title = "TAMSAT Rainfall Estimate (RFE) - Version 3.1"`, and a file whose title declares another version is
refused whatever its name or URL. The declaration is recorded with each crop. For IMERG nothing is asserted about a
granule's own attributes until a real one has been read.

**What closes IMERG:**
1. Create a free NASA Earthdata Login account.
2. Approve the "NASA GESDISC DATA ARCHIVE" application for that account.
3. Put the credentials in `~/.netrc` (mode 600) as `machine urs.earthdata.nasa.gov login … password …`, or in
   `EARTHDATA_USERNAME` / `EARTHDATA_PASSWORD`.
4. Run the commands below with `--provider imerg`.

The reader refuses a granule whose unit, axes, grid lattice or time differ from the specification. A real file that
deviates is therefore refused, not misread.

## How it works

- **Acquire.**
  1. Read the provider's published size.
  2. Download to `.part` and resume with `Range` after an interruption. The resume is **conditional**: the validator
     of the response the partial came from (a strong `ETag`, else `Last-Modified`) is kept beside the partial and
     sent as `If-Range`, so a file that changed on the server in between is taken whole, never completed with bytes
     of another file. (The TAMSAT server sends `Last-Modified` and honours `If-Range`; a real interrupted download
     resumed this way on 2026-12-01.) A partial without a recorded validator is resumed on size alone, and the
     manifest says so (`resume_validated: false`).
  3. Keep the file only when it has exactly the published size and stays within the download limit.
  4. Compare it with the provider's **published checksum** when there is one (the NASA CMR granule record's
     `Checksum`: MD5, SHA-1, SHA-256, SHA-384 or SHA-512). A file of the published size whose content differs is
     **not kept**. No checksum, or an algorithm that is not computed here, is recorded as *not verified* — never as
     verified. (TAMSAT publishes none; the real CMR record of IMERG 2020-01 carries none either, so for a real IMERG
     granule today the integrity checks are the exact published size and the reader's structural checks.)
  5. Record its SHA-256, the published size and its source, the checksum result, the URL, the retrieval time, the
     attempts and the resume offset in `manifest.json`.

  Network rules are the same as `dev/scripts/download_m3_inputs.py`:
  - https only, port 443, exact host and path allowlist;
  - every redirect validated, at most 5;
  - every resolved address must be public, and the connection goes to that address;
  - TLS verified;
  - connect timeout 10 s, read inactivity timeout at most 30 s;
  - no proxy.

  Earthdata credentials are added only to requests to `urs.earthdata.nasa.gov/oauth/…`. They never appear in logs,
  errors or the manifest. Without credentials, the download stops before anything is sent to the login host.
- **Process.** The window covers the union of the three **corrected M3 processing extents** plus one cell. The extents
  are read from `PE_M3_DERIVED_ROOT` and checked against the derived manifest. The crop keeps native cells and native
  values on the provider's lattice: no resampling, reprojection, interpolation or unit conversion. It is written as a
  GeoTIFF in EPSG:4326 with NoData −9999. Provider fill values (−9999 or −9999.9) and non-finite values become NoData.
- **Validate.** Each run writes `reports/<dataset>/validation-<start>_<end>.json`. It checks:
  - completeness: no missing or duplicate months;
  - integrity: source at its published size and recorded SHA-256, crop at its recorded SHA-256;
  - grid: one lattice-aligned window for every month;
  - values: finite and within physical plausibility (TAMSAT ≤ 3000 mm per month, IMERG ≤ 10 mm/hr);
  - NoData inside the extents (proposed: TAMSAT ≤ 2 %, because the Mombasa extent touches the coast; IMERG 0 %);
  - units.

  The result is also recorded in `manifest.json` (`validations`) with the SHA-256 of every crop it checked. **A crop
  is "validated" only while a PASS record names its current SHA-256**, and no FAIL record does
  (`pipeline.validated_crops`). The InSAR consumer (`scripts/fetch_env_context.py`) reads only such crops: a crop
  that was never validated, failed, or was re-made after validation is not used.
- **Reproducibility.** The same provider files give the same crops, byte for byte, with the same GDAL build (the
  GDAL version is recorded per crop). The bundle holds no wall-clock time, so its SHA-256 names its content: bundling
  the same validated files again writes the same file, and the twin answers "already ingested". Times (retrieved,
  processed, validated) are kept in the manifest and the validation report.
- **Bundle and ingest.** `bundle` writes `pe-rainfall-bundle/1`, which authenticates itself with a SHA-256 over its own
  content. `python -m PE.twin.ingest_rainfall` registers one generation in the twin database:
  - one provenance record per provider (`rain.tamsat_v3_1`, `rain.gpm_imerg_v07b`; migration 0011);
  - every monthly crop of a **passing** layer as a `raster_asset` row (`storage_area = PE_RAINFALL_DATA_ROOT`), with its
    unit, quantity and monthly-total factor;
  - for a failing layer, provenance only.

The data root `PE_RAINFALL_DATA_ROOT` (default `~/.local/share/pe-rainfall`) is separate from the accepted M3 data
root. The M3 validator fails on any unclassified file in its root, so the M3 result is left untouched.

## Run it locally (system Python 3.10 + GDAL 3.4, from `dev/`)

```bash
cd dev
python3 -m rainfall plan     --provider tamsat --provider imerg              # URLs, sizes, limits, credentials found? (no download)
python3 -m rainfall acquire  --provider tamsat --start 2020-01 --end 2020-12 # resumable; rerun to continue
python3 -m rainfall process  --provider tamsat --start 2020-01 --end 2020-12
python3 -m rainfall validate --provider tamsat --start 2020-01 --end 2020-12
python3 -m rainfall bundle   --provider tamsat --start 2020-01 --end 2020-12 # + --provider imerg once acquired

export TWIN_DATABASE_URL=postgresql+psycopg2://twin_worker@db:5432/twin      # a twin database at migration 0011
python -m PE.twin.ingest_rainfall ~/.local/share/pe-rainfall/bundles/rainfall-bundle-<sha12>.json \
       --data-root ~/.local/share/pe-rainfall
```

The whole TAMSAT archive is 526 files, about 2.4 GB. At the 20 KB/s measured from this host that is a run of about
1.5 days. It is resumable, and a rerun skips every recorded month.

## Tests

```bash
cd dev && /usr/bin/python3 -m unittest discover -s rainfall/tests -t . -v      # CI: step rainfall-unittest of ci/test-backend.sh twin
PE_RAINFALL_REAL_TAMSAT=/path/rfe2020_01.v3.1.nc /usr/bin/python3 -m unittest rainfall.tests.test_rainfall.Grid.test_real_tamsat_file
ci/test-backend.sh twin tests/test_ingest_rainfall.py                       # twin integration on throwaway PostgreSQL / PostGIS
ci/test-backend.sh insar tests/test_rainfall_context.py                     # the InSAR consumer: one provider, validated crops only

# a real bundle into a DISPOSABLE twin database (provision, migrate, ingest, verify, repeat) — nothing live is touched
ALIAS=$(mktemp -d); ln -s "$PWD/.." "$ALIAS/PE"; export PYTHONPATH=$ALIAS
../.ci-work/venvs/twin/bin/python rainfall/twin_ingest_check.py <data root>/bundles/rainfall-bundle-<sha12>.json --data-root <data root>
```

The unit tests use files with each provider's exact structure, filled with **synthetic** values that encode each cell's
position. A test can therefore tell exactly which source cell landed where. A local server plays both providers, NASA
CMR and NASA Earthdata Login. No external network, DNS or credentials are used.

## Evidence

Measured results and the acceptance criteria RAIN-01 … RAIN-12 are in
[`docs/insar-city-digital-twin/engineering-acceptance-register.md`](../../docs/insar-city-digital-twin/engineering-acceptance-register.md).
Evidence is kept **outside the checkout** (the ignored `.ci-work/` does not survive a fresh checkout — the first
evidence copy was lost that way):

| Where | What |
|---|---|
| `~/.local/share/pe-rainfall-traj-a41c504f/` and `…-repro/` | Trajectory A's acquisition of 2026-12-01: the 12 provider files, crops (tool 1.0.0), manifest, validation report, bundle; and its independent reproduction root. Its logs (acquisition time, peak memory) were not kept |
| `~/.local/share/pe-rainfall-a41c504f/` | Trajectory B's acquisition of the same day: the 12 files plus 2021-01 (the first interrupted-download test), crops (1.1.0), validation, bundle, and `evidence/` (acquisition, processing, validation and bundling logs with time and peak memory; reproducibility; the first twin ingestion; the IMERG CMR record) |
| `~/.local/share/pe-rainfall-continuation-92c4be6/` | the 12 files processed again by the committed tool 1.2.0, its validation and bundle `rainfall-bundle-7158ebc37352.json`, and 2021-02 (the conditional-resume test) |
| `~/.local/share/pe-evidence/engineering-phase-2026-12-01/rainfall/` | the logs and reports of the continuation: reprocessing, real-file reader test, twin ingestion of the real bundle, the interrupted download and its conditional resume, the IMERG acquisition stopping at the credentials |

The archive survey of 2026-11-30 (`01-archive-sizes.json`) was not present on 2026-12-01 and was not repeated: its
figures (526 files, 333 granules, the largest file of each) are the constants in `providers.py`.

## Limitations

- IMERG has not been downloaded or read on real data: no Earthdata account exists on the build host. Everything
  said about IMERG data handling rests on synthetic fixtures; its fixture is a netCDF-4 file under an `.HDF5` name
  with invented values, and the time epoch, fill value and attributes of a real V07B granule are confirmed only when
  one is read.
- A partial file left by a version before 1.2.0, or by a server that sends neither a strong `ETag` nor
  `Last-Modified`, is resumed on size alone. For TAMSAT (which publishes no checksum) a file replaced on the server
  by one of the same size would then go unnoticed; the manifest records such a resume as `resume_validated: false`.
- "Twin ingestion verified" means: the real bundle was ingested into a **disposable** twin database provisioned and
  migrated as a deployment is. No operational twin database exists on this machine; nothing was ingested into one.
- The crop file name of IMERG carries `v07` (the product version's first token); the layer, the manifest and the
  bundle carry the full `07 (V07B)`.
- The NoData thresholds and the plausibility ceilings are **proposed** engineering values, not owner-approved targets.
- Accuracy of either estimate against ground truth is not assessed here. Rain-gauge comparison belongs to the
  real-world evaluation phase.
- Legal review of both sources is pending; their use is internal engineering only.
