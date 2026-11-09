"""Regression tests (no server) for the PostgreSQL connection-audit corrections of
docs/production-readiness/DATABASE_REMEDIATION_REPORT.md §10 (findings G1, G2):

  G1  pg_hba classification — `samehost` (and `samenet`, `all`, host names) is NEVER loopback, so a
      `host` / `hostnossl` rule using it is reported as accepting unencrypted network connections;
      explicit IPv4 / IPv6 loopback rules stay loopback — including `::1` as pg_hba_file_rules REPORTS
      it (address '::1' + netmask 'ffff:…:ffff', which the previous code could not parse).
  G2  the CA trust anchor of a remote production link — a regular file this process can actually
      read, holding a certificate the TLS library loads; `sslrootcert=system` only with libpq ≥ 16.

The live-server counterparts are tests/postgres/test_tls_connections.py.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from PE.ops.db import connection_security as CS

from .tls_certs import TestCA

V6_FULL = "ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff"
REMOTE = "postgresql+psycopg2://u@db.internal/weespas?sslmode=verify-full"


def _rule(typ, addr, mask=None, method="scram-sha-256", line=1):
    return (line, typ, ["all"], ["all"], addr, mask, method, None)


def _clear_text(findings) -> bool:
    return any("accepts unencrypted connections" in f for f in findings)


# ---- G1: samehost and loopback classification ----------------------------------------------------

@pytest.mark.parametrize("typ", ["host", "hostnossl"])
def test_a_non_tls_rule_using_samehost_is_flagged(typ):
    found = CS.hba_findings([_rule(typ, "samehost")])
    assert _clear_text(found), found
    assert any("samehost" in f for f in found)


def test_a_hostssl_rule_using_samehost_is_not_reported_as_clear_text():
    assert not _clear_text(CS.hba_findings([_rule("hostssl", "samehost")]))
    # a hostssl rule is still judged on its authentication method
    assert any("uses md5" in f for f in CS.hba_findings([_rule("hostssl", "samehost", method="md5")]))


@pytest.mark.parametrize("addr, mask", [
    ("127.0.0.1", "255.255.255.255"), ("127.0.0.0", "255.0.0.0"), ("127.0.0.1/32", None),
    ("::1", V6_FULL), ("::1/128", None), ("::1", None),
])
def test_explicit_loopback_rules_stay_loopback(addr, mask):
    assert CS._addr_is_loopback(addr, mask) is True
    assert not _clear_text(CS.hba_findings([_rule("host", addr, mask)]))


@pytest.mark.parametrize("addr, mask", [
    ("samehost", None), ("samenet", None), ("all", None), ("db.internal", None), ("", None), (None, None),
    ("10.0.0.5", "255.255.255.255"), ("0.0.0.0", "0.0.0.0"), ("127.0.0.0", "254.0.0.0"),   # 126/7 ⊄ 127/8
    ("::", "::"), ("::1", "ffff:ffff:ffff:ffff:ffff:ffff:ffff:fffe"), ("fe80::1", V6_FULL),
    ("::1", "255.255.255.255"),                                                         # family mismatch
    ("127.0.0.1", "255.0.255.0"),                                                       # non-contiguous
])
def test_everything_else_is_not_loopback(addr, mask):
    assert CS._addr_is_loopback(addr, mask) is False
    assert _clear_text(CS.hba_findings([_rule("host", addr, mask)]))


def test_reject_all_and_samenet_handling_is_preserved():
    assert CS.hba_findings([_rule("host", "samehost", method="reject")]) == []
    assert CS.hba_findings([_rule("host", "all", method="reject")]) == []
    found = CS.hba_findings([_rule("hostssl", "samenet")])
    assert any("open to every address (samenet)" in f for f in found) and not _clear_text(found)
    found = CS.hba_findings([_rule("hostnossl", "all")])
    assert _clear_text(found) and any("open to every address (all)" in f for f in found)
    assert CS._addr_is_world("0.0.0.0", "0.0.0.0") and CS._addr_is_world("::", "::")
    assert not CS._addr_is_world("samehost", None) and not CS._addr_is_world("::1", V6_FULL)


# ---- G2: the CA trust anchor ---------------------------------------------------------------------

@pytest.fixture
def ca(tmp_path):
    return TestCA(tmp_path / "pki")


def test_a_valid_readable_ca_file_is_accepted(ca):
    assert CS.ca_file_problem(str(ca.cert_path)) is None
    assert CS.link_policy(REMOTE, sslrootcert=str(ca.cert_path), production=True).findings == []
    link = ca.cert_path.parent / "link.crt"                 # a symlinked bundle (as in /etc/ssl) is fine
    link.symlink_to(ca.cert_path)
    assert CS.link_policy(REMOTE, sslrootcert=str(link), production=True).findings == []


def _make(d: Path, kind: str) -> Path:
    p = d / f"{kind}.crt"
    if kind == "dir":
        p.mkdir()
    elif kind == "fifo":
        os.mkfifo(p)
    elif kind == "empty":
        p.write_text("")
    elif kind == "text":
        p.write_text("not a certificate\n")
    elif kind == "bad-pem":
        p.write_text("-----BEGIN CERTIFICATE-----\nnot-base64!!\n-----END CERTIFICATE-----\n")
    return p                                               # "missing": never created


@pytest.mark.parametrize("kind, expect", [
    ("missing", "does not exist"), ("dir", "is a directory"), ("empty", "is empty"),
    ("text", "contains no PEM certificate"), ("bad-pem", "does not contain a certificate the TLS library can load"),
    ("fifo", "is not a regular file"),
])
def test_unusable_ca_files_are_rejected(tmp_path, kind, expect):
    path = _make(tmp_path, kind)
    pol = CS.link_policy(REMOTE, sslrootcert=str(path), production=True)
    assert any(expect in f for f in pol.findings), pol.findings


def test_an_unreadable_ca_file_is_rejected_deterministically(ca, monkeypatch):
    """Readability is established by OPENING the file as this process, not by reading mode bits, so it
    holds for a privileged process too. The denial is injected at the open — deterministic whoever
    runs the test — and, where the test user is subject to permissions, also produced for real."""
    def denied(_path):
        raise PermissionError(13, "Permission denied")
    monkeypatch.setattr(CS, "_read_ca", denied)
    pol = CS.link_policy(REMOTE, sslrootcert=str(ca.cert_path), production=True)
    assert any("is not readable by this process (PermissionError)" in f for f in pol.findings), pol.findings
    monkeypatch.undo()
    if os.geteuid() != 0:                                    # a real, permission-based denial as well
        ca.cert_path.chmod(0)
        try:
            assert "not readable" in (CS.ca_file_problem(str(ca.cert_path)) or "")
        finally:
            ca.cert_path.chmod(0o644)
    assert CS.ca_file_problem(str(ca.cert_path)) is None


def test_no_certificate_content_or_credential_reaches_the_findings(tmp_path):
    secret_body = "-----BEGIN CERTIFICATE-----\nU0VDUkVULUNPTlRFTlQ=\n-----END CERTIFICATE-----\n"
    p = tmp_path / "x.crt"
    p.write_text(secret_body)
    pol = CS.link_policy("postgresql+psycopg2://app:s3cr3t-pw@db.internal/w?sslmode=verify-full",
                         sslrootcert=str(p), production=True)
    text_ = " ".join(pol.findings)
    assert pol.findings and "U0VDUkVU" not in text_ and "s3cr3t-pw" not in text_


def test_missing_ca_configuration_is_rejected_for_remote_production():
    pol = CS.link_policy(REMOTE, production=True)
    assert any("no CA certificate configured" in f for f in pol.findings)


def test_system_trust_store_depends_on_the_linked_libpq(monkeypatch):
    monkeypatch.setattr(CS, "libpq_major", lambda: 16)
    assert CS.link_policy(REMOTE, sslrootcert="system", production=True).findings == []
    monkeypatch.setattr(CS, "libpq_major", lambda: 15)
    assert any("needs libpq 16 or newer; this process uses libpq 15" in f
               for f in CS.link_policy(REMOTE, sslrootcert="system", production=True).findings)
    monkeypatch.setattr(CS, "libpq_major", lambda: None)
    assert any("cannot be established" in f
               for f in CS.link_policy(REMOTE, sslrootcert="system", production=True).findings)
    monkeypatch.undo()
    assert CS.libpq_major() is not None and CS.libpq_major() >= 9    # the real linked libpq is readable


def test_loopback_and_non_production_behaviour_is_unchanged(tmp_path):
    bogus = str(tmp_path / "nope.crt")
    for url in ("postgresql+psycopg2://u@127.0.0.1/w", "postgresql+psycopg2://u@localhost/w",
                "postgresql+psycopg2://u@[::1]/w", "postgresql+psycopg2://u@/w?host=/run/postgresql"):
        pol = CS.link_policy(url, sslrootcert=bogus, production=True)
        assert pol.local and pol.findings == []              # TLS not applicable: the CA is not consulted
    assert CS.link_policy("postgresql://u@db.internal/w", sslrootcert=bogus, production=False).findings == []
    # explicit opt-out of the file checks (callers that judge another host's file) is preserved
    assert CS.link_policy(REMOTE, sslrootcert=bogus, production=True, check_files=False).findings == []


def test_weespas_settings_refuse_an_unusable_ca_at_start_up(tmp_path, ca):
    import secrets
    from pydantic import ValidationError
    from PE.weespas.core.config import Settings
    (tmp_path / "d.crt").mkdir()
    with pytest.raises(ValidationError, match="is a directory"):
        Settings(_env_file=None, database_url="postgresql+psycopg2://u@db.internal/w", secret_key=secrets.token_urlsafe(48),
                 app_env="production", database_sslmode="verify-full", database_sslrootcert=str(tmp_path / "d.crt"))
    Settings(_env_file=None, database_url="postgresql+psycopg2://u@db.internal/w", secret_key=secrets.token_urlsafe(48),
             app_env="production", database_sslmode="verify-full", database_sslrootcert=str(ca.cert_path))


def test_the_test_ca_is_a_real_ca(ca):
    import ssl
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.load_verify_locations(cafile=str(ca.cert_path))
    assert ctx.get_ca_certs() and Path(ca.issue_server(["pe-db.test"]).key).stat().st_mode & 0o077 == 0
