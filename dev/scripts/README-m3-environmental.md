# M3 environmental acquisition — CHIRPS v3 stage

> **2026-11-30: CHIRPS is no longer the supported rainfall source.** Rainfall now comes from TAMSAT 3.1 and NASA GPM
> IMERG V07B (ADR-0013, [`../rainfall/README.md`](../rainfall/README.md)). This stage and its crops are kept as the
> record of the accepted M3 generation: backward compatibility, not a dependency of rainfall ingestion.

`dev/scripts/download_m3_environmental.py` acquires the M3 environmental inputs. This note covers
only the CHIRPS v3 rainfall stage. The DEM, WorldCover and SoilGrids stages are unchanged.

## Source and retrieval

| | |
|---|---|
| Upstream dataset | CHIRPS v3.0 **monthly final** product, global, 0.05°, mm per month |
| Upstream provider | Climate Hazards Center (CHC), UC Santa Barbara. Each file's original URL (`…/v3.0/monthly/global/cogs/chirps-v3.0.YYYY.MM.cog`) is taken from the mirror manifest and recorded per month |
| Retrieval provider | BaobabTech **data-geo mirror**: `https://data-geo.baobabtech.app/chirps/v3.0/monthly/`. A third-party mirror. **Not a CHC service and not endorsed by CHC.** It states its files are byte-for-byte copies of the CHC monthly COGs |
| Why the mirror | `data.chc.ucsb.edu` consistently times out from the acquisition host (WSL) |
| Licence (as quoted by the mirror) | CHIRPS3: public domain / CC BY 4.0. Credit the Climate Hazards Center. The citation and licence statement are recorded in the dataset record |

The stage works in this order:

1. **Manifest first.** It fetches `manifest.json` and validates the **whole** document before
   anything is written:
   - dataset `chirps`, release `v3.0/monthly`, and the expected base URL;
   - every item has a valid `YYYY.MM` month, the filename `chirps-v3.0.YYYY.MM.tif`, a positive
     integer size and a lower-case 64-hex SHA-256;
   - no duplicates, and the file count matches;
   - the upstream `source` is https;
   - **every requested month is present**.

   Any problem aborts the stage with nothing changed. The exact manifest used is kept under
   `_provenance/`.
2. **Extent from the geometries.** The crop rectangle is the union envelope of the three county +
   Level-12 catchment + 2 km processing extents built at runtime. Nothing is hardcoded.
3. **Source-grid window.** The smallest whole-pixel window of the source grid covering the extent
   (outward rounding), extracted with `gdal_translate -srcwin`. There is no reprojection and no
   resampling. The 0.05° grid is kept exactly (stored cell size 0.05000000074505806°). This stage's
   crops (`monthly_m3_extent/`, 92 × 95 px at pixel offset (4304, 1191)) cover the **superseded**
   extents; the corrected extents were re-cropped by `python3 -m m3qa recrop-chirps` into
   `monthly_m3_extent_v2/` (94 × 98 px; `dev/m3qa/README.md`).
4. **Range reads only.** Each month is processed as follows:
   1. A 1-byte `Range: bytes=0-0` probe must return `206` with a `Content-Range` total equal to the
      published size. A server that ignores Range is refused; a whole global file is never fetched.
   2. GDAL `/vsicurl/` then reads only the COG tiles intersecting the window.
   3. GDAL's network statistics give the bytes actually transferred, which are recorded.
5. **NoData.** The source files contain −9999 "no value" cells but do not declare NoData.
   `-a_nodata -9999` declares it. This is metadata only: values are copied unchanged, as Float32.

## Output layout

```
<data-root>/rainfall/chirps_v3/monthly_m3_extent/
    chirps-v3.0.YYYY.MM.tif                    # M3-extent crop (NOT an Africa- or global-wide raster), read-only
    _provenance/mirror-manifest-<sha16>.json   # the mirror manifest the crops were made from
```

Manifest dataset id: `chirps_v3_monthly_m3_extent`. Each file record carries `sha256` / `bytes` of
the **local crop**, the GDAL validation summary, and a `chirps` provenance block with these fields:

- upstream dataset, provider and URL;
- retrieval provider and URL;
- mirror manifest URL, SHA-256 and generation time;
- mirror-published source size and SHA-256;
- the remote size check;
- extraction method, GDAL version, source window, processing and output bounds, and bytes
  transferred;
- CRS, pixel size, NoData, units, cell statistics, and acquisition time.

## Checksum semantics (important)

- `chirps.mirror_published_source_sha256` is **the mirror's published checksum** of the complete
  global file. When only COG windows are read, that file is never downloaded whole, so its SHA-256 is
  **not** recomputed. `source_sha256_verification` says exactly that
  (`MIRROR_PUBLISHED_NOT_LOCALLY_VERIFIED…`).
- `sha256` is the SHA-256 of the **local cropped file**, computed locally.
- **Separate evidence, January 1981 only.** The full source file was downloaded once (30,142,896
  bytes) and its SHA-256 matched the published `1547ec37…74fc6`. A remote window crop and a crop of
  that verified local file are byte-identical (`d3d9b36a…49cb3`). This supports the remote-read path
  for that month; it is not a hash verification of any other month.

## Validation of every crop

Each crop is checked with GDAL:

- GTiff, 1 band, Float32;
- EPSG:4326;
- exact window size, and the source-grid geotransform (origin and native pixel size);
- NoData −9999;
- every value either −9999 or finite and ≥ 0, with at least one valid cell.

## Resume and failure behaviour

- Each crop is written to `*.tif.tmp-<pid>`, validated, then atomically renamed and made read-only.
  The manifest is then updated atomically.
- On rerun a month is **skipped only if** all of the following hold:
  - GDAL validates it;
  - its local SHA-256 and size equal its manifest record;
  - its provenance block is complete;
  - it was made from the same mirror file (published SHA-256 and URL) over the same source window.
- Anything else is rebuilt. A rejected file is kept as `*.invalid-<epoch>`, its record is removed,
  and a record without a file is removed. Leftover temporaries are deleted at stage start.
- Retries use the shared backoff. After **3 consecutive failed months** the circuit breaker defers
  the rest.
- Failed and deferred months are listed and make the run exit 1. A missing month is never success.
- One month's failure never changes verified months or unrelated records (DEM, WorldCover,
  SoilGrids, boundaries, hydrology).
- The process lock and atomic manifest writes are the script's existing ones.

## Commands

```bash
# plan only: validates the mirror manifest and prints the window; writes nothing
python3 dev/scripts/download_m3_environmental.py --skip-dem --skip-worldcover --skip-soil --dry-run

# full CHIRPS acquisition (default 1981.01 .. 2026.10 = 550 months); rerun the same command to resume
python3 dev/scripts/download_m3_environmental.py --skip-dem --skip-worldcover --skip-soil --yes

# a sub-range (safe continuation)
python3 dev/scripts/download_m3_environmental.py --skip-dem --skip-worldcover --skip-soil --yes \
    --chirps-start 2001.01 --chirps-end 2010.12
```

## Tests

```bash
# isolated (temporary roots, local range-capable HTTP server, synthetic test COGs only; needs GDAL)
python3 -m unittest discover -s dev/scripts/tests -p test_download_m3_environmental.py -v

# the same directory also holds test_download_m3_inputs.py: the network-policy tests of the OTHER M3
# downloader, dev/scripts/download_m3_inputs.py (HTTPS-only allowlist, redirects, resolved-address checks,
# timeouts, size limits, environment proxies). CI runs that file in `ci/test-backend.sh twin`:
/usr/bin/python3 -m unittest discover -s dev/scripts/tests -p test_download_m3_inputs.py -v

# opt-in, real network + the locally verified January file
cd dev/scripts/tests && PE_CHIRPS_MIRROR_MANIFEST=/path/to/manifest.json PE_CHIRPS_REAL_JANUARY=1 \
    python3 -m unittest -v test_download_m3_environmental.TestMirrorManifest test_download_m3_environmental.TestRealJanuary
```
