#!/usr/bin/env bash
# Cross-service integration over real processes (dev/e2e/), as CI runs them.
#
#   ci/test-cross-service.sh release
#     downstream_revocation_e2e.py   a committed Weespas revocation is refused by Weespas, commerce
#                                    and InSAR at once — Redis stale, Redis gone, services restarted,
#                                    the authority's database down (fail CLOSED) — over HTTP
#     concurrent_startup_check.py    every worker of every instance runs the startup schema work at
#                                    once on a fresh PostgreSQL+PostGIS: none may die (1 trial)
#     ws2_identity_e2e.py            M5.2 WS2: listings and shops tied to wsp_id through the twin worker,
#                                    Weespas service lookup by wsp_id / listing / shop over real Commerce,
#                                    the twin API with real Weespas sessions, and the owner-controlled
#                                    visibility of listing documents (92 checks)
#   ci/test-cross-service.sh extended
#     the same, plus: --with-m2 (the previous release's commerce against the rollout fence),
#     3 startup trials, and db_partition_check.py — a database that vanishes mid-query (tc netem
#     inside an unprivileged user + network namespace) errors within seconds, for both services
#
# The scripts use <service>/.venv; in a CI checkout those are links to the locked CI environments.
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

tier="${1:?usage: ci/test-cross-service.sh <release|extended>}"
pe_forbid_live_providers
pe_dev_keys
pe_pg_setup
command -v redis-server >/dev/null || pe_die "redis-server not installed"
for svc in weespas commerce insar twin; do
  pe_step "lock-$svc" pe_setup_venv "$svc"
  [ "$svc" = twin ] && continue        # the twin has no service directory .venv link: ws2_identity_e2e.py runs on it directly
  link="$(pe_service_dir "$svc")/.venv"
  if [ ! -e "$link" ]; then ln -s "$(pe_venv "$svc")" "$link"; pe_on_exit "rm -f '$link'"
  elif [ "$(readlink -f "$link")" != "$(readlink -f "$(pe_venv "$svc")")" ]; then
    pe_log "using the existing $link (not the locked CI environment)"
  fi
done
insar_dir="$(pe_service_dir insar)"
# The InSAR read app serves the ACTIVE dataset generation (data/active.json) and refuses to start without one. Seed and
# PUBLISH a synthetic generation when there is none (the same rule as ci/test-backend.sh insar) — an existing active
# generation, or a legacy data/demo.duckdb, is used as it is and never clobbered. (Seeding without --publish, as this
# script did, leaves an unpublished candidate: the stack then cannot start. Found 2026-12-01, the first run of this
# suite since the generation model, which the missing dev key pair had hidden.)
if { [ ! -f "$insar_dir/data/active.json" ] && [ ! -f "$insar_dir/data/demo.duckdb" ]; } || [ "${PE_INSAR_RESEED:-0}" = "1" ]; then
  pe_step insar-seed bash -c 'cd "$0" && exec "$1" -m scripts.seed_synthetic --publish' "$insar_dir" "$(pe_venv insar)/bin/python"
fi
[ ${#_PE_FAILED[@]} -eq 0 ] || pe_finish

W="$(pe_venv weespas)/bin/python"; C="$(pe_venv commerce)/bin/python"
cd "$PE_REPO_ROOT"
case "$tier" in
  release)
    pe_step cross-service-revocation "$W" dev/e2e/downstream_revocation_e2e.py
    pe_step cross-service-concurrent-startup "$W" dev/e2e/concurrent_startup_check.py --workers 4 --trials 1
    # M5.2 WS2: listings and shops → wsp_id → Weespas service lookup; the twin API against the REAL Weespas authority
    # The check writes its evidence (every check, and the service logs) OUTSIDE the repository and refuses anything
    # else. Under ci/verify.sh the reports directory is outside the clone that runs; in a direct run of this script
    # it is $PE_WORK/reports inside the checkout, and the step failed at once ("--out is written outside the
    # repository") — found 2026-12-05. Then the evidence goes where evidence that must outlive a checkout belongs
    # (ci/README.md): ~/.local/share/pe-evidence, one directory per run. PE_WS2_E2E_OUT names another place.
    ws2_out="${PE_WS2_E2E_OUT:-$PE_REPORTS/ws2-identity-e2e}"
    case "$(realpath -m "$ws2_out")/" in
      "$(realpath -m "$PE_REPO_ROOT")"/*)
        ws2_out="${XDG_DATA_HOME:-$HOME/.local/share}/pe-evidence/cross-service/ws2-identity-e2e-$(date -u +%Y%m%dT%H%M%SZ)" ;;
    esac
    pe_log "ws2 identity e2e evidence: $ws2_out"
    echo "$ws2_out" > "$PE_REPORTS/ws2-identity-e2e.evidence-path.txt"
    pe_step cross-service-ws2-identity env WEESPAS_PYTHON="$W" COMMERCE_PYTHON="$C" \
      "$(pe_venv twin)/bin/python" dev/e2e/ws2_identity_e2e.py --out "$ws2_out"
    ;;
  extended)
    pe_step cross-service-revocation-with-m2 "$W" dev/e2e/downstream_revocation_e2e.py --with-m2
    pe_step cross-service-concurrent-startup "$W" dev/e2e/concurrent_startup_check.py --workers 4 --trials 3
    command -v tc >/dev/null || pe_die "tc (iproute2) not installed — needed by db_partition_check.py"
    unshare -rn true 2>/dev/null || pe_die "unprivileged user namespaces are disabled here (CI: ci/install-system-deps.sh enables them)"
    pe_step db-partition-weespas unshare -rn "$W" dev/e2e/db_partition_check.py --service weespas
    pe_step db-partition-commerce unshare -rn "$C" dev/e2e/db_partition_check.py --service commerce
    ;;
  *) pe_die "unknown tier '$tier' (release|extended)" ;;
esac
PE_JOB_TITLE="cross-service ($tier)" pe_finish
