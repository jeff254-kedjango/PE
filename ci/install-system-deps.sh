#!/usr/bin/env bash
# System services the test suites need: PostgreSQL $PE_PG_MAJOR server + PostGIS 3 (initdb'd
# throwaway clusters — never a shared server), redis-server (private instances), iproute2 (tc).
#
#   ci/install-system-deps.sh           check only: report what is missing and how to install it
#   ci/install-system-deps.sh --install install with apt (GitHub Actions; needs sudo)
#
# In --install mode it also makes PostgreSQL $PE_PG_MAJOR the ONLY server on the machine: several
# test helpers pick "the highest /usr/lib/postgresql/*/bin", and the runner image ships another
# major WITHOUT PostGIS. It stops the services apt starts (tests never use a shared instance), and
# allows unprivileged user namespaces (dev/e2e/db_partition_check.py — Ubuntu 24.04 restricts them).
set -euo pipefail
PG="${PE_PG_MAJOR:-14}"

missing=()
[ -x "/usr/lib/postgresql/$PG/bin/initdb" ] || missing+=("postgresql-$PG")
[ -f "/usr/share/postgresql/$PG/extension/postgis.control" ] || missing+=("postgresql-$PG-postgis-3")
command -v redis-server >/dev/null || missing+=("redis-server")
# The M3 validator (dev/m3qa) and the twin suite's synthetic M3 bundle need the system Python's GDAL bindings.
/usr/bin/python3 -c "from osgeo import gdal, ogr, osr" >/dev/null 2>&1 || missing+=("python3-gdal")
command -v tc >/dev/null || missing+=("iproute2")
command -v gpg >/dev/null || missing+=("gnupg")          # encrypted backups (ops/backup, test_backup_restore.py)

if [ "${1:-}" != "--install" ]; then
  if [ ${#missing[@]} -eq 0 ]; then echo "system deps: PostgreSQL $PG + PostGIS, redis-server, tc, gpg — all present"; exit 0; fi
  echo "system deps missing: ${missing[*]}" >&2
  echo "install (Debian/Ubuntu, PostgreSQL apt repo for postgresql-$PG): sudo apt-get install ${missing[*]}" >&2
  exit 1
fi

[ "${GITHUB_ACTIONS:-}" = "true" ] || { echo "--install is for CI runners (it removes other PostgreSQL servers)" >&2; exit 2; }
sudo apt-get update -qq
sudo apt-get install -y -qq postgresql-common >/dev/null
sudo /usr/share/postgresql-common/pgdg/apt.postgresql.org.sh -y >/dev/null
sudo apt-get install -y -qq --no-install-recommends \
  "postgresql-$PG" "postgresql-$PG-postgis-3" "postgresql-client-$PG" redis-server iproute2 gnupg python3-gdal >/dev/null
for other in $(ls /usr/lib/postgresql | grep -vx "$PG" || true); do
  sudo apt-get purge -y -qq "postgresql-$other" "postgresql-client-$other" >/dev/null || true
  sudo rm -rf "/usr/lib/postgresql/$other"
done
sudo systemctl stop postgresql redis-server >/dev/null 2>&1 || true
sudo sysctl -q -w kernel.apparmor_restrict_unprivileged_userns=0 >/dev/null 2>&1 || true

ls /usr/lib/postgresql
[ "$(ls /usr/lib/postgresql)" = "$PG" ] || { echo "another PostgreSQL major is still installed" >&2; exit 1; }
"/usr/lib/postgresql/$PG/bin/postgres" --version
ls "/usr/share/postgresql/$PG/extension/postgis.control"
redis-server --version
unshare -rn true && echo "unprivileged user namespaces: available"
