#!/usr/bin/env bash
# WP-C10 running-services receipt verification (commerce/tests/test_receipt_cross_service_processes.py).
#
#   ci/test-receipt-cross-service.sh [pytest args…]
#
# Separate processes on loopback: a throwaway PostgreSQL (initdb; the Commerce database provisioned with the
# production role model, plus a Weespas database), Redis, the Weespas API (uvicorn), the Commerce API (uvicorn, role
# commerce_app), TWO receipt-outbox dispatcher processes (role commerce_sweeper) and a fault-injecting proxy between
# the dispatchers and Weespas (commerce/tests/receipt_cross_service_proxy.py).
# Consent / channel-safety scenarios (2026-12-17): a FAKE external-channel adapter process on loopback
# (commerce/tests/receipt_cross_service_fake_channels.py — it records hand-overs and sends nothing).
#
# The whole stack runs inside a NETWORK NAMESPACE whose only interface is loopback (an unprivileged user + network
# namespace, as ci/test-cross-service.sh extended uses for db_partition_check.py; a nested user namespace maps the
# caller's own uid back, because initdb refuses to run as root): no request can leave the machine, whatever any
# process tried. PE_RECEIPT_XS_NO_NETNS=1 runs it in the normal network (the evidence then says "isolated": false).
#
# Evidence: RECEIPT_CROSS_SERVICE_OUT (outside the repository; default
# ~/.local/share/pe-evidence/cross-service/receipt-<UTC timestamp>) receives receipt-cross-service.json (processes,
# pids, ports, roles, measured counts), every process log, the pytest log and JUnit report.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [ "${_PE_RXS_INNER:-0}" != "1" ]; then
  # outer: the locked environments are checked (and, if a lock changed, built) with the network available
  ( source "$HERE/lib.sh"; pe_setup_venv weespas; pe_setup_venv commerce )
  out="${RECEIPT_CROSS_SERVICE_OUT:-${XDG_DATA_HOME:-$HOME/.local/share}/pe-evidence/cross-service/receipt-$(date -u +%Y%m%dT%H%M%SZ)}"
  case "$(realpath -m "$out")/" in "$(realpath -m "$HERE/..")"/*) echo "evidence must be outside the repository" >&2; exit 2 ;; esac
  mkdir -p "$out"
  export RECEIPT_CROSS_SERVICE_OUT="$out" _PE_RXS_INNER=1
  if [ "${PE_RECEIPT_XS_NO_NETNS:-0}" = "1" ]; then exec bash "$HERE/test-receipt-cross-service.sh" "$@"; fi
  command -v unshare >/dev/null && command -v ip >/dev/null || { echo "unshare / ip (util-linux, iproute2) missing" >&2; exit 2; }
  uid="$(id -u)"; gid="$(id -g)"
  # inside the namespace the module ASSERTS the isolation (interfaces == lo, no route off the machine) instead of
  # only recording it
  export PE_RECEIPT_XS_EXPECT_ISOLATED=1
  exec unshare -rn bash -c 'ip link set lo up && exec unshare -U --map-user="$1" --map-group="$2" bash "$3" "${@:4}"' \
    netns "$uid" "$gid" "$HERE/test-receipt-cross-service.sh" "$@"
fi

source "$HERE/lib.sh"
pe_forbid_live_providers
pe_pg_setup
command -v redis-server >/dev/null || pe_die "redis-server not installed"
pe_start_pg rxs
COMMERCE_TEST_PG_URL="$(pe_pg_createdb rxs commerce_test postgis)"
export COMMERCE_TEST_PG_URL PE_REQUIRE_RECEIPT_CROSS_SERVICE=1
export WEESPAS_PYTHON="$(pe_venv weespas)/bin/python" COMMERCE_PYTHON="$(pe_venv commerce)/bin/python"
pe_log "network interfaces of this namespace: $(ip -o link show | awk -F': ' '{print $2}' | tr '\n' ' ')"
pe_pytest receipt-cross-service commerce "$PE_REPO_ROOT/commerce" tests/test_receipt_cross_service_processes.py "$@"
cp -f "$PE_REPORTS"/receipt-cross-service.* "$RECEIPT_CROSS_SERVICE_OUT"/ 2>/dev/null || true
PE_JOB_TITLE="receipt cross-service (running processes)" pe_finish
