"""REAL TLS handshakes against a disposable TLS-enabled PostgreSQL (report §10, finding G3).

A private test CA (tests/tls_certs.py) signs a server certificate for `pe-db.test`; a throwaway
cluster runs with `ssl=on`, that certificate, and a pg_hba that accepts only `hostssl` + SCRAM (and
REJECTS `hostnossl`). The application connects through its PRODUCTION code path — Settings with
APP_ENV=production (the TLS policy), then core/database.make_request_engine (the connect arguments) —
as a "remote" host: `pe-db.test` is not loopback, so the policy applies in full; libpq's `hostaddr`
routes it to 127.0.0.1 without any DNS, and the certificate is verified against the name `pe-db.test`.

Proven:
  * the right CA and matching host name → the session is encrypted (pg_stat_ssl.ssl, TLS ≥ 1.2);
  * a different CA → refused (certificate verify failed); a host name the certificate does not
    name → refused; an unreadable / non-certificate CA → refused at settings load, before connecting;
  * no silent fallback: verify-full against a server WITHOUT TLS fails instead of connecting in clear;
    a remote production URL with a weaker sslmode is refused at settings load; and this server rejects
    a non-TLS client outright;
  * server-check judges this cluster's pg_hba as it is reported (IPv6 ::1 as address + netmask).

Nothing external: no public CA, no DNS, no production database. The password is generated per run and
passed through PGPASSWORD in the child's environment only (never in a URL, argv or output).
"""
from __future__ import annotations

import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from PE.ops.db import connection_security as CS

from ..tls_certs import TestCA
from .conftest import _free_port, _pg_bin, _require_or_skip
from .test_migration_upgrade import _import_root

HOST = "pe-db.test"


class TlsCluster:
    def __init__(self, ssl: bool):
        self.bin = _pg_bin()
        self.dir = Path(tempfile.mkdtemp(prefix="wtls"))
        self.port = _free_port()
        self.ssl = ssl
        self.password = secrets.token_urlsafe(24)
        self.ca = TestCA(self.dir / "pki")
        self.wrong_ca = TestCA(self.dir / "pki-other", name="unrelated-ca")
        self.server = self.ca.issue_server([HOST])

    def start(self):
        data = self.dir / "data"
        subprocess.run([self.bin / "initdb", "-D", data, "-U", "pgtls", "--auth=trust", "-E", "UTF8", "--locale=C"],
                       check=True, capture_output=True)
        (data / "pg_hba.conf").write_text(
            "local   all  all                 trust\n"
            "hostssl all  all  127.0.0.1/32    scram-sha-256\n"
            "hostssl all  all  ::1/128         scram-sha-256\n"
            "hostnossl all all 0.0.0.0/0       reject\n"
            "hostnossl all all ::/0            reject\n" if self.ssl else
            "local   all  all                 trust\n"
            "host    all  all  127.0.0.1/32    scram-sha-256\n")
        opts = (f"-p {self.port} -c listen_addresses=127.0.0.1 -k {self.dir} -c fsync=off "
                f"-c password_encryption=scram-sha-256")
        if self.ssl:
            opts += (f" -c ssl=on -c ssl_cert_file={self.server.cert} -c ssl_key_file={self.server.key}"
                     " -c ssl_min_protocol_version=TLSv1.2")
        r = subprocess.run([self.bin / "pg_ctl", "-D", data, "-w", "-l", self.dir / "log", "-o", opts, "start"],
                           capture_output=True, text=True)
        if r.returncode:
            raise RuntimeError("TLS test cluster did not start: " + (self.dir / "log").read_text()[-1500:])
        self.local_sql(f"CREATE ROLE tls_app LOGIN PASSWORD '{self.password}'")  # over the unix socket only
        self.local_sql("CREATE DATABASE tlsdb OWNER tls_app")
        return self

    def local_sql(self, sql: str) -> None:
        eng = create_engine(f"postgresql+psycopg2://pgtls@/postgres?host={self.dir}&port={self.port}",
                            isolation_level="AUTOCOMMIT")
        with eng.connect() as c:
            c.execute(text(sql))
        eng.dispose()

    def url(self, host: str = HOST, **q) -> str:
        query = "&".join(f"{k}={v}" for k, v in {"hostaddr": "127.0.0.1", **q}.items())
        return f"postgresql+psycopg2://tls_app@{host}:{self.port}/tlsdb?{query}"

    def stop(self):
        subprocess.run([self.bin / "pg_ctl", "-D", self.dir / "data", "-m", "immediate", "stop"], capture_output=True)
        shutil.rmtree(self.dir, ignore_errors=True)


@pytest.fixture(scope="module")
def tls_server():
    if _pg_bin() is None:
        _require_or_skip("PostgreSQL (initdb / pg_ctl) not installed")
    c = TlsCluster(ssl=True).start()
    yield c
    c.stop()


@pytest.fixture(scope="module")
def plain_server():
    c = TlsCluster(ssl=False).start()
    yield c
    c.stop()


# The production path: Settings (APP_ENV=production → the TLS policy), then the request engine.
_CONNECT = textwrap.dedent("""
    import json, sys
    try:
        from PE.weespas.core.config import Settings
        Settings()                                          # the production validators, incl. the TLS policy
    except Exception as exc:
        print("REFUSED-AT-SETTINGS " + type(exc).__name__ + ": " + str(exc)[:600]); sys.exit(4)
    from PE.weespas.core.database import make_request_engine
    from sqlalchemy import text
    from PE.weespas.core.config import settings
    eng = make_request_engine(settings.database_url)
    try:
        with eng.connect() as c:
            row = c.execute(text("SELECT ssl, version, cipher FROM pg_stat_ssl WHERE pid = pg_backend_pid()")).one()
            print("CONNECTED " + json.dumps({"ssl": row[0], "version": row[1], "cipher": row[2]}))
    except Exception as exc:
        print("CONNECT-FAILED " + type(exc).__name__ + ": " + str(getattr(exc, "orig", exc))[:600]); sys.exit(5)
""")


def _connect(cluster: TlsCluster, url: str, **env) -> subprocess.CompletedProcess:
    e = {k: v for k, v in os.environ.items() if not k.startswith(("DATABASE_", "PG", "ALEMBIC_"))}
    e.update({"PYTHONPATH": _import_root(), "APP_ENV": "production", "SECRET_KEY": secrets.token_urlsafe(48),
              "DATABASE_URL": url, "PGPASSWORD": cluster.password, "PYTHONDONTWRITEBYTECODE": "1",
              "LEGACY_STORE_FENCE_ON_STARTUP": "false", **env})
    r = subprocess.run([sys.executable, "-c", _CONNECT], env=e, capture_output=True, text=True, timeout=120,
                       cwd=tempfile.gettempdir())
    assert cluster.password not in r.stdout + r.stderr            # the credential never reaches any output
    return r


def test_the_policy_treats_the_test_host_as_remote(tls_server):
    pol = CS.link_policy(tls_server.url(), sslmode="verify-full", sslrootcert=str(tls_server.ca.cert_path),
                         production=True)
    assert not pol.local and pol.findings == []


def test_verify_full_with_the_right_ca_and_host_name_succeeds(tls_server):
    r = _connect(tls_server, tls_server.url(), DATABASE_SSLMODE="verify-full",
                 DATABASE_SSLROOTCERT=str(tls_server.ca.cert_path))
    assert r.returncode == 0 and "CONNECTED" in r.stdout, r.stdout + r.stderr[-2000:]
    import json
    info = json.loads(r.stdout.split("CONNECTED ", 1)[1])
    assert info["ssl"] is True and info["version"] in ("TLSv1.2", "TLSv1.3") and info["cipher"]


def test_a_wrong_ca_is_refused(tls_server):
    r = _connect(tls_server, tls_server.url(), DATABASE_SSLMODE="verify-full",
                 DATABASE_SSLROOTCERT=str(tls_server.wrong_ca.cert_path))
    assert r.returncode == 5 and "certificate verify failed" in r.stdout, r.stdout + r.stderr[-1500:]


def test_a_host_name_mismatch_is_refused(tls_server):
    # The certificate names pe-db.test only; the same server reached as other-db.test (and as its IP).
    for host in ("other-db.test", "127.0.0.2.nip.invalid"):
        r = _connect(tls_server, tls_server.url(host=host), DATABASE_SSLMODE="verify-full",
                     DATABASE_SSLROOTCERT=str(tls_server.ca.cert_path))
        assert r.returncode == 5 and "does not match host name" in r.stdout, (host, r.stdout + r.stderr[-1500:])


def test_an_unusable_ca_is_refused_before_any_connection(tls_server, tmp_path):
    d = tmp_path / "ca-dir"
    d.mkdir()
    junk = tmp_path / "junk.crt"
    junk.write_text("not a certificate")
    for bad, expect in ((d, "is a directory"), (junk, "contains no PEM certificate"),
                        (tmp_path / "absent.crt", "does not exist")):
        r = _connect(tls_server, tls_server.url(), DATABASE_SSLMODE="verify-full", DATABASE_SSLROOTCERT=str(bad))
        assert r.returncode == 4 and "REFUSED-AT-SETTINGS" in r.stdout and expect in r.stdout, r.stdout


def test_no_silent_fallback_to_an_unencrypted_connection(tls_server, plain_server):
    # 1. verify-full against a server that offers NO TLS: the connection fails — it is not made in clear.
    r = _connect(plain_server, plain_server.url(), DATABASE_SSLMODE="verify-full",
                 DATABASE_SSLROOTCERT=str(plain_server.ca.cert_path))
    assert r.returncode == 5 and "server does not support SSL" in r.stdout, r.stdout + r.stderr[-1500:]
    # (control: the same server is reachable in clear — so the failure above IS the refusal to fall back)
    e = create_engine(plain_server.url(sslmode="disable"), connect_args={"password": plain_server.password})
    with e.connect() as c:
        assert c.execute(text("SELECT ssl FROM pg_stat_ssl WHERE pid = pg_backend_pid()")).scalar() is False
    e.dispose()
    # 2. a weaker mode for a remote production link is refused at settings load, before connecting
    for mode in ("prefer", "require", "verify-ca", "disable"):
        r = _connect(plain_server, plain_server.url(), DATABASE_SSLMODE=mode,
                     DATABASE_SSLROOTCERT=str(plain_server.ca.cert_path))
        assert r.returncode == 4 and "production requires sslmode=verify-full" in r.stdout, (mode, r.stdout)
    # 3. the TLS server itself rejects a non-TLS client (hostnossl … reject)
    e = create_engine(tls_server.url(sslmode="disable"), connect_args={"password": tls_server.password})
    from sqlalchemy.exc import OperationalError
    with pytest.raises(OperationalError, match="no encryption"):
        e.connect()
    e.dispose()


def test_server_check_on_the_tls_cluster(tls_server):
    """The real pg_hba of this cluster (hostssl loopback IPv4 + IPv6, hostnossl reject) as the server
    reports it — ::1 arrives as address + netmask — produces no clear-text or open-rule finding."""
    eng = create_engine(f"postgresql+psycopg2://pgtls@/postgres?host={tls_server.dir}&port={tls_server.port}")
    with eng.connect() as c:
        rules = list(c.execute(text("SELECT line_number, type, database, user_name, address, netmask, auth_method, "
                                    "error FROM pg_hba_file_rules ORDER BY line_number")))
        findings, not_verified, st = CS.server_findings(c)
    eng.dispose()
    assert any(r[4] == "::1" and r[5] == "ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff" for r in rules), rules
    assert st["ssl"] == "on" and not not_verified
    joined = " | ".join(findings)
    assert "accepts unencrypted" not in joined and "open to every address" not in joined, findings
    assert "ssl is" not in joined and "password_encryption" not in joined
    # what remains is the honest truth about this throwaway cluster: local trust, logging off
    assert "local connections use trust" in joined
