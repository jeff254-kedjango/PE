#!/usr/bin/env bash
# A project-local Redis for the Celery workers — no system package is touched.
#
#   dev/scripts/install-redis-local.sh            # builds into ~/.local/share/pe-redis/7.2.17 (PE_REDIS_PREFIX overrides)
#   dev/scripts/install-redis-local.sh --check    # prints the installed path and version, builds nothing
#
# Why: the locked Kombu (5.7.0, ci/constraints/{weespas,insar}.txt) restores unacknowledged Celery messages with
# `ZRANGE … BYSCORE REV`, a command Redis added in 6.2. Ubuntu 22.04's redis-server is 6.0.16: every Celery worker
# connects and then dies with "ResponseError: value is not an integer or out of range". The API processes do not use
# that command and run on 6.0.16.
#
# Which Redis: 7.2.17 — the newest release of the last line Redis publishes under the BSD-3-Clause licence (Redis 7.4
# and later are RSALv2 / SSPLv1). The tarball is checked against the SHA-256 Redis publishes in
# https://github.com/redis/redis-hashes (pinned below) before anything is unpacked or built.
#
# What it does: downloads into a temporary directory, verifies, builds with the system compiler (no TLS, no systemd),
# installs redis-server / redis-cli under the prefix, removes the temporary directory. It never starts a server.
# Remove it with: rm -rf "$PE_REDIS_PREFIX"   (nothing else is written).
set -euo pipefail

VERSION=7.2.17
SHA256=07c679c013fd82513299733bddf91999bbbc830351ec9ea985a533b09a595d76
URL="https://download.redis.io/releases/redis-$VERSION.tar.gz"
PREFIX="${PE_REDIS_PREFIX:-${XDG_DATA_HOME:-$HOME/.local/share}/pe-redis/$VERSION}"

if [ -x "$PREFIX/bin/redis-server" ]; then
  echo "$PREFIX/bin/redis-server — $("$PREFIX/bin/redis-server" --version | grep -o 'v=[0-9.]*')"
  exit 0
fi
if [ "${1:-}" = "--check" ]; then
  echo "not installed at $PREFIX (run dev/scripts/install-redis-local.sh)" >&2
  exit 1
fi
for tool in curl sha256sum tar make cc; do
  command -v "$tool" >/dev/null || { echo "✗ $tool is required to build Redis" >&2; exit 1; }
done

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
echo "▶ downloading redis-$VERSION"
curl -sSfL --proto '=https' --tlsv1.2 -o "$work/redis.tar.gz" "$URL"
echo "$SHA256  $work/redis.tar.gz" | sha256sum -c --quiet - || { echo "✗ CHECKSUM MISMATCH for $URL — nothing was built" >&2; exit 1; }
tar -xzf "$work/redis.tar.gz" -C "$work"
echo "▶ building (about a minute)"
make -C "$work/redis-$VERSION" -j"$(nproc)" BUILD_TLS=no USE_SYSTEMD=no MALLOC=libc >"$work/build.log" 2>&1 \
  || { tail -n 30 "$work/build.log" >&2; echo "✗ build failed" >&2; exit 1; }
mkdir -p "$PREFIX"
make -C "$work/redis-$VERSION" install PREFIX="$PREFIX" >>"$work/build.log" 2>&1
cp "$work/redis-$VERSION/COPYING" "$PREFIX/COPYING"
echo "✓ $PREFIX/bin/redis-server — $("$PREFIX/bin/redis-server" --version | grep -o 'v=[0-9.]*') (BSD-3-Clause: $PREFIX/COPYING)"
