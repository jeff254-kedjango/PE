#!/usr/bin/env bash
# M6 performance campaign on one client profile (05 §1.1), with the profile's network applied by tc netem.
#
#   dev/bench/twin/m6/run-profile.sh <LC|SC> <TILES_OUTPUT> <TERRAIN_OUTPUT> <RESULTS_DIR> [steps…]
#
#   steps (default: all, in this order):  p07-deck  p08-deck  p10-deck  p08-cesium  p07-cesium
#   PE_BENCH_N_P07 / PE_BENCH_N_P08 / PE_BENCH_N_P10 override the sample sizes (100 / 20 / 200) for a smoke run.
#
# What it does: enters a private network namespace (no root needed), starts the throwaway twin stack there with a
# PRODUCTION build of the web client (twin/e2e/stack.py --web-build), shapes the loopback traffic of the two ports
# the browser talks to (the web client's, and the Cesium bench page's) with netem — delay, loss and rate per
# direction — and drives a headed Chromium (the machine's real GPU) through bench.cjs. Nothing leaves the machine.
#
# What it cannot do: turn this machine into the reference hardware. The results file records the CPU, memory, GPU and
# browser that really ran; whether they amount to the profile is for the reader of 05 §1 to judge, not this script.
set -euo pipefail
PROFILE="${1:?usage: run-profile.sh <LC|SC> <TILES_OUTPUT> <TERRAIN_OUTPUT> <RESULTS_DIR> [steps…]}"
TILES="$(realpath "${2:?tiles output}")"; TERRAIN="$(realpath "${3:?terrain output}")"; RESULTS="$(realpath -m "${4:?results dir}")"
shift 4
STEPS="${*:-p07-deck p08-deck p10-deck p08-cesium p07-cesium}"
case "$PROFILE" in
  LC) DOWN=10; UP=2;  DELAY=50; LOSS=1 ;;        # 10 Mbps down / 2 Mbps up, 100 ms RTT (50 ms each way), 1% loss
  SC) DOWN=50; UP=10; DELAY=20; LOSS=0 ;;        # 50 Mbps down / 10 Mbps up (provisional), 40 ms RTT, no loss
  *) echo "unknown profile $PROFILE" >&2; exit 2 ;;
esac
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../../.." && pwd)"
HERE="$REPO/dev/bench/twin/m6"
[ -d "$HERE/node_modules/cesium" ] || { echo "run 'npm ci' in $HERE first" >&2; exit 1; }
[ -x "$REPO/.ci-work/venvs/twin/bin/python" ] || { echo "the twin environment is missing (ci/lib.sh pe_setup_venv twin)" >&2; exit 1; }
mkdir -p "$RESULTS"

if [ "${PE_BENCH_IN_NS:-}" != "1" ]; then
  # 1. a private user + network namespace: this process becomes its root and may configure its loopback
  exec env PE_BENCH_IN_NS=1 PE_BENCH_UID="$(id -u)" unshare -rn "$0" "$PROFILE" "$TILES" "$TERRAIN" "$RESULTS" $STEPS
fi

ip link set lo up
WORK="$(mktemp -d /tmp/m6-bench.XXXXXX)"
ALIAS="$WORK/alias"; mkdir -p "$ALIAS"; ln -s "$REPO" "$ALIAS/PE"
# 2. everything else runs as an ordinary user again (PostgreSQL refuses to run as root), inside the same namespaces
as_user() { unshare -U --map-user=1000 --map-group=1000 "$@"; }
export PYTHONPATH="$ALIAS" PYTHONDONTWRITEBYTECODE=1 NODE_PATH="$REPO/ci/e2e-tools/node_modules"
as_user "$REPO/.ci-work/venvs/twin/bin/python" -m PE.twin.e2e.stack --keep-running --web-build --output "$WORK/stack" \
    --tiles3d-root "$TILES" --terrain-root "$TERRAIN" > "$RESULTS/stack.$PROFILE.console" 2>&1 &
STACK=$!
# $STACK is the `unshare` that maps the user; the stack is its child and does its own teardown on SIGTERM
cleanup() { pkill -TERM -P "$STACK" 2>/dev/null || true; wait "$STACK" 2>/dev/null || true; rm -rf "$WORK"; }
trap cleanup EXIT
for _ in $(seq 1 300); do [ -f "$WORK/stack/state.json" ] && break; kill -0 "$STACK" 2>/dev/null || { echo "the stack did not start: $RESULTS/stack.$PROFILE.console" >&2; exit 1; }; sleep 1; done
[ -f "$WORK/stack/state.json" ] || { echo "the stack did not become ready" >&2; exit 1; }
WEB_PORT="$(python3 -c "import json,sys; print(json.load(open(sys.argv[1]))['web_url'].rsplit(':',1)[1])" "$WORK/stack/state.json")"
CESIUM_PORT="$(python3 -c "import socket; s=socket.socket(); s.bind(('127.0.0.1',0)); print(s.getsockname()[1])")"

# 3. the profile's network, on the two ports the browser talks to. Band 1: server -> browser (downlink);
#    band 2: browser -> server (uplink); everything else on loopback (database, API <-> authority) is untouched.
tc qdisc add dev lo root handle 1: prio bands 4 priomap 2 2 2 2 2 2 2 2 2 2 2 2 2 2 2 2
netem() { local band="$1" rate="$2"; local a=(tc qdisc add dev lo parent "1:$band" handle "${band}0:" netem delay "${DELAY}ms"); [ "$LOSS" != 0 ] && a+=(loss "${LOSS}%"); "${a[@]}" rate "${rate}mbit" limit 100000; }
netem 1 "$DOWN"; netem 2 "$UP"
for port in "$WEB_PORT" "$CESIUM_PORT"; do
  tc filter add dev lo parent 1: protocol ip prio 1 u32 match ip sport "$port" 0xffff flowid 1:1
  tc filter add dev lo parent 1: protocol ip prio 2 u32 match ip dport "$port" 0xffff flowid 1:2
done
NETWORK="tc netem on loopback (private network namespace): ${DOWN} Mbps down / ${UP} Mbps up, ${DELAY} ms each way (RTT $((2 * DELAY)) ms), loss ${LOSS}% each way — on the browser's connections to the web client (:$WEB_PORT) and the Cesium bench page (:$CESIUM_PORT)"
{ echo "$NETWORK"; tc qdisc show dev lo; tc filter show dev lo; } > "$RESULTS/network.$PROFILE.txt"
GIT="$(git -C "$REPO" rev-parse HEAD)+$(git -C "$REPO" status --porcelain | wc -l)-uncommitted-paths"

# 4. the measurements, one at a time. The browser is a headed Chromium (only a headed browser reaches the GPU here),
#    but on a VIRTUAL display (Xvfb): no window ever appears on the desktop, and the display, the browser and its
#    temporary profile end with each step. PE_BENCH_DISPLAY=desktop uses the real display instead (a window appears).
DISPLAY_WRAP=()
if [ "${PE_BENCH_GL:-hardware}" = hardware ] && [ "${PE_BENCH_DISPLAY:-xvfb}" = xvfb ]; then
  command -v xvfb-run >/dev/null || { echo "xvfb-run is not installed (or run with PE_BENCH_DISPLAY=desktop)" >&2; exit 1; }
  DISPLAY_WRAP=(xvfb-run -a -s "-screen 0 2000x1300x24 -nolisten tcp")
  export PE_BENCH_DISPLAY_KIND="a virtual display (Xvfb): no desktop window"
elif [ "${PE_BENCH_GL:-hardware}" = hardware ]; then
  export PE_BENCH_DISPLAY_KIND="the desktop display (a visible window)"
fi
for step in $STEPS; do
  mode="${step%%-*}"; renderer="${step##*-}"
  case "$mode" in p07) n="${PE_BENCH_N_P07:-100}" ;; p08) n="${PE_BENCH_N_P08:-20}" ;; p10) n="${PE_BENCH_N_P10:-200}" ;;
                  timeline) n=1 ;; constrained) n="${PE_BENCH_N_CONSTRAINED:-2}" ;; fpsprobe) n=1 ;; cpuprofile) n=1 ;; layercost) n=1 ;; gputrace) n=1 ;; clicks) n="${PE_BENCH_N_P10:-200}" ;; *) echo "unknown step $step" >&2; exit 2 ;; esac
  # CesiumJS is the comparison renderer, not the product: its sample sizes are its own (and are recorded)
  [ "$renderer" = cesium ] && [ "$mode" = p07 ] && n="${PE_BENCH_N_P07_CESIUM:-27}"
  [ "$renderer" = cesium ] && [ "$mode" = p08 ] && n="${PE_BENCH_N_P08_CESIUM:-20}"
  # P-07, the timeline and the constrained-client diagnostic go over all nine locations (PE_BENCH_LOCATIONS narrows that for a diagnostic run on a partial
  # output — never for an acceptance run); the others are measured at one place
  loc="${PE_BENCH_LOCATIONS:-all}"; [ "$mode" != p07 ] && [ "$mode" != timeline ] && [ "$mode" != constrained ] && loc="${PE_BENCH_LOCATION:-nairobi-core}"
  echo "── $step ($PROFILE, n=$n)"
  rc=0
  PE_BENCH_NETWORK="$NETWORK" as_user "${DISPLAY_WRAP[@]}" node "$HERE/bench.cjs" --state "$WORK/stack/state.json" --mode "$mode" --renderer "$renderer" --profile "$PROFILE" \
      --n "$n" --seconds "${PE_BENCH_SECONDS:-60}" --locations "$loc" --gl "${PE_BENCH_GL:-hardware}" --cesium-port "$CESIUM_PORT" --git "$GIT" \
      --out "$RESULTS/$PROFILE-$mode-$renderer.json" 2> "$RESULTS/$PROFILE-$mode-$renderer.console" || rc=$?
  echo "exit=$rc" >> "$RESULTS/$PROFILE-$mode-$renderer.console"
  tail -n 2 "$RESULTS/$PROFILE-$mode-$renderer.console"
done
