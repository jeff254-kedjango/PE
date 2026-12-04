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

Current outputs (2026-12-04, vertical datum corrected — 14 §13):

- buildings `~/.local/share/pe-m6-tiles/m4run-315a9a014dfc261d-lod1-v4-ellipsoidal-s804e651c` (format
  `pe-m6-lod1-tileset/4`, builder 4.0.0, 2.8 GB);
- terrain `~/.local/share/pe-m6-tiles/terrain-v2-ellipsoidal-s804e651c` (`pe-m6-terrain/2`, converted from `terrain-v1`);
- geoid `~/.local/share/pe-m6-geoid/egm2008-25-v1/` (`source/`: the verified PROJ-data grid, its index and licence;
  `window/`: what the build reads).

Serve them together (`PE_TWIN_TILES3D_ROOT=<buildings> PE_TWIN_TERRAIN_ROOT=<terrain>`): the API refuses a pair
converted with different geoid models, orthometric terrain, and every earlier tile format. Evidence:
`~/.local/share/pe-evidence/m6-vertical-datum-2026-12-04-s804e651c/`. Build them again with

```bash
PE_M6_GEOID=~/.local/share/pe-m6-geoid/egm2008-25-v1/window PE_M6_TERRAIN=<ellipsoidal terrain> \
    bash dev/m6/full-build.sh <NEW_OUTPUT_DIR> [<EVIDENCE_DIR>]
```

History, kept and not served by the current API: `…-lod1-v3-format3` (format /3, orthometric heights used as
ellipsoidal), `…-lod1-v2` (format /2), `terrain-v1` (orthometric — the source of the converted terrain), and
`…-lod1-v1`, `dev-nairobi-core`, `pe-m6/` (the lost first builder). Not made by this work and not touched:
`…-lod1-v3`, `…-lod1-v4-ellipsoidal`, `terrain-v2-ellipsoidal` (written by another process on this machine on
2026-12-03 / 04).
