"""dev/e2e/pgbin.py — the PostgreSQL the real-process checks start. On a machine with a newer client-only installation
beside the server (psql 18 next to a PostgreSQL 14 server) "the highest directory" has no initdb: the cross-service
checks failed there before they started (2026-12-01)."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "dev" / "e2e"))
import pgbin  # noqa: E402


def install(root: Path, major: str, tools) -> Path:
    d = root / major / "bin"
    d.mkdir(parents=True)
    for t in tools:
        (d / t).write_text("#!/bin/sh\n")
        (d / t).chmod(0o755)
    return d


class PgBin(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))

    def test_a_newer_client_only_installation_is_not_chosen(self):
        server = install(self.tmp, "14", ("initdb", "pg_ctl", "postgres", "psql"))
        install(self.tmp, "18", ("psql", "pg_dump", "createdb"))                  # client tools only
        self.assertEqual(pgbin.pg_bin(str(self.tmp), env={}), server)

    def test_the_newest_server_wins_by_number_not_by_spelling(self):
        install(self.tmp, "9.6", pgbin.SERVER_TOOLS)
        install(self.tmp, "14", pgbin.SERVER_TOOLS)
        newest = install(self.tmp, "16", pgbin.SERVER_TOOLS)
        self.assertEqual(pgbin.pg_bin(str(self.tmp), env={}), newest)

    def test_pe_pg_bin_is_used_and_must_hold_a_server(self):
        install(self.tmp, "16", pgbin.SERVER_TOOLS)
        chosen = install(self.tmp, "14", pgbin.SERVER_TOOLS)
        self.assertEqual(pgbin.pg_bin(str(self.tmp), env={"PE_PG_BIN": str(chosen)}), chosen)
        client = install(self.tmp, "18", ("psql",))
        with self.assertRaises(SystemExit) as ctx:
            pgbin.pg_bin(str(self.tmp), env={"PE_PG_BIN": str(client)})
        self.assertIn("holds no PostgreSQL server", str(ctx.exception))

    def test_no_server_at_all_is_an_error_that_says_so(self):
        install(self.tmp, "18", ("psql",))
        with self.assertRaises(SystemExit) as ctx:
            pgbin.pg_bin(str(self.tmp), env={})
        self.assertIn("no PostgreSQL server found", str(ctx.exception))

    def test_a_tool_that_is_not_executable_does_not_count(self):
        d = install(self.tmp, "15", pgbin.SERVER_TOOLS)
        os.chmod(d / "initdb", 0o644)
        with self.assertRaises(SystemExit):
            pgbin.pg_bin(str(self.tmp), env={})


if __name__ == "__main__":
    unittest.main()
