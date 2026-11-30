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

| Capability | TAMSAT 3.1 | IMERG V07B |
|---|---|---|
| Discovery, published sizes, download limits | **Implemented and verified** on the real archive (526 files) | **Implemented and verified** on the real archive (333 granules via CMR; exact sizes confirmed by HEAD) |
| Download: HTTPS policy, resume, size limit, exact-size check | **Implemented and verified** on real downloads (2020) | **Implemented but not fully verified**: the Earthdata login flow and download are tested against a local server reproducing NASA's redirects. **Blocked for real data** by a missing NASA Earthdata Login account on the build host |
| Reading, orientation, cropping, NoData | **Implemented and verified** on real files (cell-for-cell check against the netCDF) | **Implemented but not fully verified**: verified on files with IMERG's published structure (HDF5, `[time, lon, lat]`, south-first, float32 coordinates). No real granule has been read |
| Validation, bundle, twin ingestion | **Implemented and verified** on the real 2020 crops (report and twin generation in Evidence) | **Implemented and verified** on structural fixtures and synthetic bundles |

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
  2. Download to `.part` and resume with `Range` after an interruption.
  3. Keep the file only when it has exactly the published size and stays within the download limit.
  4. Record its SHA-256 in `manifest.json`.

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
```

The unit tests use files with each provider's exact structure, filled with **synthetic** values that encode each cell's
position. A test can therefore tell exactly which source cell landed where. A local server plays both providers, NASA
CMR and NASA Earthdata Login. No external network, DNS or credentials are used.

## Evidence

Measured results and the acceptance criteria RAIN-01 … RAIN-12 are in
[`docs/insar-city-digital-twin/engineering-acceptance-register.md`](../../docs/insar-city-digital-twin/engineering-acceptance-register.md).
Logs are in `.ci-work/engineering-phase/evidence/rainfall/`:
- `01-archive-sizes.json`: every file of both archives;
- `02-…`: the real TAMSAT 2020 acquisition;
- `03-…` onwards: processing, validation, bundle and twin ingestion.

## Limitations

- IMERG has not been downloaded or read on real data: no Earthdata account exists on the build host.
- The NoData thresholds and the plausibility ceilings are **proposed** engineering values, not owner-approved targets.
- Accuracy of either estimate against ground truth is not assessed here. Rain-gauge comparison belongs to the
  real-world evaluation phase.
- Legal review of both sources is pending; their use is internal engineering only.
