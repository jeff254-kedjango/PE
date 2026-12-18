#!/usr/bin/env bash
# READ-ONLY diagnosis of the local development databases — see dev/env/README.md.
#   dev/env/doctor.sh [--server HOST:PORT] [--json FILE]
. "$(dirname "$0")/run.sh"
pe_env_run doctor "$@"
