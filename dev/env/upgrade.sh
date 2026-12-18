#!/usr/bin/env bash
# ONE command that brings the local development databases to this release — see dev/env/README.md.
#   dev/env/upgrade.sh [--dry-run] [--adopt-legacy] [--provision auto|always|never] [--mark-development]
. "$(dirname "$0")/run.sh"
pe_env_run upgrade "$@"
