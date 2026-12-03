# M6 renderer comparison and standards check (`dev/bench/twin/m6`)

Two tools, kept out of every application's dependencies (their own `package.json` / `package-lock.json`):

- **CesiumJS 1.148.1** — the comparison renderer of ADR-0007 / 02 §5 ("deck.gl vs CesiumJS: the M6 spike decides").
- **CesiumGS `3d-tiles-validator` 0.6.1** (with the Khronos glTF-Validator it bundles) — an independent check of
  the tile output against OGC 3D Tiles 1.1 and glTF 2.0. `sharp` (a native image library the validator loads at
  start-up) is overridden by a local stand-in (`sharp-stub/`): the M6 tiles contain no image, the real package has
  an install script and known advisories, and a lock file with advisories would fail the dependency gate.

```bash
cd dev/bench/twin/m6 && npm ci

# standards check of a tile output
npx --no-install 3d-tiles-validator --tilesetFile <OUTPUT>/tileset.json --reportFile <report.json>

# renderer comparison: start the throwaway stack on the tiles to compare …
python -m PE.twin.e2e.stack --keep-running --output <DIR> --tiles3d-root <OUTPUT> --terrain-root <TERRAIN>
# … and drive both renderers through the same scripted camera path
NODE_PATH=<repo>/ci/e2e-tools/node_modules node bench.cjs --state <DIR>/state.json --renderer both \
    --county nairobi --seconds 60 --runs 20 --viewport 1366x768 --profile LC --gl hardware --out <results.json>
```

What is compared, and how it is kept comparable:

| | deck.gl (the twin client, `?view=3d`) | CesiumJS (`cesium.html`) |
|---|---|---|
| Tiles | the same tileset URL of the twin API, the same session | the same |
| Terrain | MapLibre terrain over the API's Terrarium tiles | the same tiles through a `CustomHeightmapTerrainProvider` |
| Camera | `bench.cjs pathAt()` — orbit, two fly-tos, zoom (05 P-08), one update per animation frame | the same function, converted to heading / pitch / range with MapLibre's field of view |
| Error budget | 16 px screen-space error | `maximumScreenSpaceError: 16` |
| Viewport, DPR, cache | `--viewport`, DPR 1, a fresh browser context per run (cold) | the same |
| Measured | navigation → scene ready, frame times from `requestAnimationFrame` (first 5 s excluded), picks, JS heap | the same |

`bench.cjs` measures; it does not judge. Its output records the environment it really ran in. A run on a developer
machine, or with software WebGL (`--gl swiftshader`, the default, what CI has), is **exploratory**: the targets
P-07–P-10 are defined on the LC and SC reference profiles (05 §1) and can only be accepted there.
Results are committed under `dev/bench/results/twin/m6/`.
