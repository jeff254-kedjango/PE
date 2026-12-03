# M6 operations (`dev/m6`)

| What | Command |
|---|---|
| Full three-county build + deep validation + reconciliation with the M4 run (Stage 2) | `dev/m6/full-build.sh <NEW_OUTPUT_DIR> [<EVIDENCE_DIR>]` |
| Resume an interrupted build | the same command again |
| Serve an output locally | `PE_TWIN_TILES3D_ROOT=<OUTPUT> PE_TWIN_TERRAIN_ROOT=<TERRAIN> dev/twin-api.sh`, then open the twin client at `?view=3d` |
| Bounded pilot (what Stage 1 ran) | `python -m PE.twin.tiles3d build … --bbox W,S,E,N …` — the exact command is in the pilot evidence (`build.command`) |
| Browser check on real tiles | `python -m PE.twin.e2e.stack --config playwright.pilot.config.cjs --tiles3d-root <OUTPUT> --terrain-root <TERRAIN>` |
| Renderer comparison | [`dev/bench/twin/m6/README.md`](../bench/twin/m6/README.md) |

The builder, its output format and its rules are documented in [`twin/tiles3d/README.md`](../../twin/tiles3d/README.md);
the milestone record is [`docs/insar-city-digital-twin/14-m6-3d-twin-baseline.md`](../../docs/insar-city-digital-twin/14-m6-3d-twin-baseline.md).

Rules of the road: an output directory is created once and never overwritten; the M4 inventory, the M5.1 database
and the earlier M6 directories are inputs or history and are not modified; nothing is downloaded.
