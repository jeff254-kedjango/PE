#!/usr/bin/env bash
# M6 Stage 2 — the full three-county LoD1 build and its validation, from the accepted M4 run.
#
#   dev/m6/full-build.sh <OUTPUT_DIR> [<EVIDENCE_DIR>]
#
# Format /4 (14 §13): scene heights are WGS 84 ellipsoidal, h = H + N. The script therefore also needs the EGM2008
# geoid window (PE_M6_GEOID, made once with `python -m PE.twin.tiles3d geoid-prepare`) and the ELLIPSOIDAL terrain
# (PE_M6_TERRAIN; converted once from the orthometric terrain-v1 with `… terrain-ellipsoidal`, see dev/m6/README.md).
# The elevation grids under the terrain directory stay orthometric: the builder adds N per building.
#
# <OUTPUT_DIR> must be a NEW, versioned directory outside the repository (an existing output is never overwritten;
# run the same command again to RESUME an interrupted build). Nothing is downloaded, the M4 inventory is opened
# read-only, no database is touched and no identifier is issued (identity scope "none": every building a candidate).
# The existing M6 directories (pe-m6, pe-m6-tiles) are neither read nor written, except the terrain output, read-only.
#
# Measured on the full build (2026-12-04, format /3, 4 workers): 7 min 34 s for 4,563,860 buildings (~10,000 /s),
# 2.78 GB of output (~0.47 kB of GLB per building drawn, inner tiles included), peak RSS 3.3 GB in the parent; deep
# validation with the inventory: 3 min 33 s. Expect ~0.5 GB of temporary staging (one county at a time): the
# script refuses to start with less than PE_M6_MIN_FREE_GB (default 15) free on the output filesystem AND on C:.
set -euo pipefail
OUT="${1:?usage: dev/m6/full-build.sh <OUTPUT_DIR> [<EVIDENCE_DIR>]}"
EVID="${2:-$OUT.evidence}"
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
RUN="${PE_M4_RUN:-$HOME/.local/share/pe-m4-building-inventory-stage3/trajectory-unresolved-e72daafb/runs/m4run-315a9a014dfc261d-20261127T110745Z}"
RUN_SHA="${PE_M4_RUN_SHA256:-5a05aad3b8f539b23a51b2005b4408d01c8e6756aaae585455786437bbd4fdfc}"
TERRAIN="${PE_M6_TERRAIN:?set PE_M6_TERRAIN to the ellipsoidal terrain output (pe-m6-terrain/2)}"
GEOID="${PE_M6_GEOID:?set PE_M6_GEOID to the EGM2008 geoid window (geoid-prepare)}"
DSM="${PE_M3_GLO30:-$HOME/.local/share/pe-m3-inputs/elevation/copernicus_glo30}"
WORKERS="${PE_M6_WORKERS:-4}"
MIN_FREE_GB="${PE_M6_MIN_FREE_GB:-15}"
PY="${TWIN_PYTHON:-$REPO/.ci-work/venvs/twin/bin/python}"
[ -x "$PY" ] || { echo "✗ $PY not found: create the twin environment first (ci/lib.sh pe_setup_venv twin)" >&2; exit 1; }

mkdir -p "$(dirname "$OUT")" "$EVID"
free_gb() { df -Pk "$1" | awk 'NR==2 {printf "%d", $4/1048576}'; }
here="$(free_gb "$(dirname "$OUT")")"
[ "$here" -ge "$MIN_FREE_GB" ] || { echo "✗ only ${here} GB free at $(dirname "$OUT") (need $MIN_FREE_GB)" >&2; exit 1; }
if command -v powershell.exe >/dev/null 2>&1; then
  win="$(powershell.exe -NoProfile -Command "[math]::Floor((Get-PSDrive C).Free/1GB)" 2>/dev/null | tr -d '\r' || true)"
  if [ -n "$win" ]; then
    echo "Windows C: free: ${win} GB" | tee "$EVID/storage-before.txt"
    [ "$win" -ge "$MIN_FREE_GB" ] || { echo "✗ only ${win} GB free on Windows C: (need $MIN_FREE_GB)" >&2; exit 1; }
  fi
fi
ALIAS="$(mktemp -d)"; ln -s "$REPO" "$ALIAS/PE"; trap 'rm -rf "$ALIAS"' EXIT
export PYTHONPATH="$ALIAS" PYTHONDONTWRITEBYTECODE=1
{ echo "git $(git -C "$REPO" rev-parse HEAD) $(git -C "$REPO" status --porcelain | wc -l) uncommitted paths"; date -u +%FT%TZ; uname -a; nproc; free -m; } > "$EVID/environment.txt"

step() { local name="$1"; shift; echo "── $name"; local rc=0
         /usr/bin/time -v "$@" > "$EVID/$name.console" 2>&1 || rc=$?
         echo "exit=$rc" >> "$EVID/$name.console"; tail -n 4 "$EVID/$name.console" | head -n 3; return "$rc"; }

step terrain-verify "$PY" -m PE.twin.tiles3d terrain-verify "$TERRAIN" --inputs "$DSM" --json "$EVID/terrain-verify.json"
step build "$PY" -m PE.twin.tiles3d build "$RUN" --out "$OUT" --elevation "$TERRAIN/elevation" --geoid "$GEOID" \
     --workers "$WORKERS" --resume --expect-manifest-sha256 "$RUN_SHA"
step validate-deep-inventory "$PY" -m PE.twin.tiles3d validate "$OUT" --deep --inventory "$RUN" --geoid "$GEOID" \
     --json "$EVID/validate-deep-inventory.json"
cp "$OUT/tileset-manifest.json" "$OUT/build-report.json" "$EVID/"
sha256sum "$OUT/tileset-manifest.json" "$OUT/tileset.json" > "$EVID/SHA256SUMS"
du -sh "$OUT" | tee "$EVID/output-size.txt"
echo "✓ built and validated: $OUT  (evidence: $EVID)"
echo "  independent standards check:  (cd $REPO/dev/bench/twin/m6 && npm ci && npx --no-install 3d-tiles-validator --tilesetFile $OUT/tileset.json --reportFile $EVID/3d-tiles-validator-report.json)"
