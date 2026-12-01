"""Which PostgreSQL the real-process checks of dev/e2e start their throwaway clusters with.

`PE_PG_BIN` when it is set (ci/lib.sh pe_pg_setup exports the server the whole run uses), otherwise the newest
directory under /usr/lib/postgresql that holds a SERVER (initdb and pg_ctl). "The highest directory" alone is wrong on
a machine with a newer client-only installation beside the server (psql 18 next to a PostgreSQL 14 server): it names a
directory with no initdb, and every check then fails before it starts.
"""
from __future__ import annotations

import os
from pathlib import Path

SERVER_TOOLS = ("initdb", "pg_ctl", "postgres")


def _version_key(bin_dir: Path):
    name = bin_dir.parent.name
    return tuple(int(p) if p.isdigit() else -1 for p in name.split("."))


def has_server(bin_dir: Path) -> bool:
    return all(os.access(bin_dir / tool, os.X_OK) for tool in SERVER_TOOLS)


def pg_bin(root: str = "/usr/lib/postgresql", env=None) -> Path:
    env = os.environ if env is None else env
    chosen = (env.get("PE_PG_BIN") or "").strip()
    if chosen:
        path = Path(chosen)
        if not has_server(path):
            raise SystemExit(f"PE_PG_BIN={chosen} holds no PostgreSQL server (initdb, pg_ctl, postgres)")
        return path
    for path in sorted(Path(root).glob("*/bin"), key=_version_key, reverse=True):
        if has_server(path):
            return path
    raise SystemExit(f"no PostgreSQL server found under {root} (initdb, pg_ctl, postgres); set PE_PG_BIN")
