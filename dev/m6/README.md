# M6 operations (`dev/m6`)

| What | Command |
|---|---|
| Full three-county build + deep validation + reconciliation with the M4 run (Stage 2) | `dev/m6/full-build.sh <NEW_OUTPUT_DIR> [<EVIDENCE_DIR>]` |
| Resume an interrupted build | the same command again |
| Serve an output locally | `PE_TWIN_TILES3D_ROOT=<OUTPUT> PE_TWIN_TERRAIN_ROOT=<TERRAIN> dev/twin-api.sh`, then open the twin client at `?view=3d` |
| Bounded pilot (what Stage 1 ran) | `python -m PE.twin.tiles3d build … --bbox W,S,E,N …` — the exact command is in the pilot evidence (`build.command`) |
| Browser check on real tiles | `python -m PE.twin.e2e.stack --config playwright.pilot.config.cjs --tiles3d-root <OUTPUT> --terrain-root <TERRAIN>` |
| Performance campaign (05 P-07 – P-10) and renderer comparison | `dev/bench/twin/m6/run-profile.sh LC <OUTPUT> <TERRAIN> <RESULTS_DIR>` — [`dev/bench/twin/m6/README.md`](../bench/twin/m6/README.md) |
| Regenerate the web client's SYNTHETIC tile fixtures after a format change (deterministic) | `PYTHONPATH=<repo parent> .ci-work/venvs/twin/bin/python dev/m6/make-frontend-tile-fixture.py` |
| Standards check | `(cd dev/bench/twin/m6 && npm ci && npx --no-install 3d-tiles-validator --tilesetFile <OUTPUT>/tileset.json --reportFile <report.json>)` |

The builder, its output format and its rules are documented in [`twin/tiles3d/README.md`](../../twin/tiles3d/README.md);
the milestone record is [`docs/insar-city-digital-twin/14-m6-3d-twin-baseline.md`](../../docs/insar-city-digital-twin/14-m6-3d-twin-baseline.md).

Rules of the road: an output directory is created once and never overwritten; the M4 inventory, the M5.1 database
and the earlier M6 directories are inputs or history and are not modified; nothing is downloaded.

Current full output (2026-12-04): `~/.local/share/pe-m6-tiles/m4run-315a9a014dfc261d-lod1-v3-format3` (2.7 GB,
format `pe-m6-lod1-tileset/3`, builder 3.0.0); its build and validation evidence is in
`~/.local/share/pe-evidence/m6-hardening-2026-12-03/full-build-format3/`. Beside it, as history and not served by the
current client or API: `…-lod1-v2` (format /2, the output of 2026-12-03, evidence in
`pe-evidence/m6-continuation-2026-12-03/full-build/`), and `…-lod1-v1`, `dev-nairobi-core`, `pe-m6/` (the lost first
builder). A directory `…-lod1-v3` (format /2, builder 2.2.0) appeared there on 2026-12-03 23:12 – 23:32 from another
process on this machine; the hardening work of [14 §12](../../docs/insar-city-digital-twin/14-m6-3d-twin-baseline.md)
neither made nor touched it.
