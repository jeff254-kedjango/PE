# M6 operations (`dev/m6`)

| What | Command |
|---|---|
| Full three-county build + deep validation + reconciliation with the M4 run (Stage 2) | `dev/m6/full-build.sh <NEW_OUTPUT_DIR> [<EVIDENCE_DIR>]` |
| Resume an interrupted build | the same command again |
| Serve an output locally | `PE_TWIN_TILES3D_ROOT=<OUTPUT> PE_TWIN_TERRAIN_ROOT=<TERRAIN> dev/twin-api.sh`, then open the twin client at `?view=3d` |
| Bounded pilot (what Stage 1 ran) | `python -m PE.twin.tiles3d build … --bbox W,S,E,N …` — the exact command is in the pilot evidence (`build.command`) |
| Browser check on real tiles | `python -m PE.twin.e2e.stack --config playwright.pilot.config.cjs --tiles3d-root <OUTPUT> --terrain-root <TERRAIN>` |
| Performance campaign (05 P-07 – P-10) and renderer comparison | `dev/bench/twin/m6/run-profile.sh LC <OUTPUT> <TERRAIN> <RESULTS_DIR>` — [`dev/bench/twin/m6/README.md`](../bench/twin/m6/README.md) |
| Standards check | `(cd dev/bench/twin/m6 && npm ci && npx --no-install 3d-tiles-validator --tilesetFile <OUTPUT>/tileset.json --reportFile <report.json>)` |

The builder, its output format and its rules are documented in [`twin/tiles3d/README.md`](../../twin/tiles3d/README.md);
the milestone record is [`docs/insar-city-digital-twin/14-m6-3d-twin-baseline.md`](../../docs/insar-city-digital-twin/14-m6-3d-twin-baseline.md).

Rules of the road: an output directory is created once and never overwritten; the M4 inventory, the M5.1 database
and the earlier M6 directories are inputs or history and are not modified; nothing is downloaded.

Current full output (2026-12-03): `~/.local/share/pe-m6-tiles/m4run-315a9a014dfc261d-lod1-v2` (4.3 GB, format
`pe-m6-lod1-tileset/2`); its build and validation evidence is in
`~/.local/share/pe-evidence/m6-continuation-2026-12-03/full-build/`. The older directories beside it
(`…-lod1-v1`, `dev-nairobi-core`, `pe-m6/`) are history of the lost first builder and are not served.

