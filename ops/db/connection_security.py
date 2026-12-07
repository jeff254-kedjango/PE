"""Connection security of the PostgreSQL links of the Weespas services (ops/README.md §1.3).

Two layers, kept apart on purpose:

  * APPLICATION-ENFORCED (this module, called by the services' settings validation, the start-up
    verification and the deployment preflight). A production connection that leaves the host must
    use TLS with full certificate verification — `sslmode=verify-full` and an explicit CA file
    (`sslrootcert`: a regular file this process can actually read, holding a loadable PEM
    certificate; or `system`, the OS trust store, only with libpq ≥ 16) — so a man in the middle can
    neither read the traffic nor impersonate the server. Anything weaker (`disable`, `allow`, `prefer`, `require`, `verify-ca`) is refused: there
    is no silent fallback to an unencrypted or unauthenticated link. A loopback / unix-socket
    connection never crosses a network: TLS is NOT APPLICABLE there (reported as such, not as a pass).
  * SERVER / HOST-DEPENDENT (`server_findings`, run with the provisioning credential; and the
    deployment guidance in ops/README.md): `ssl = on`, `password_encryption = scram-sha-256`, no
    `trust` / `password` / `md5` rule in pg_hba for TCP, every non-loopback TCP rule `hostssl` (the
    `samehost` / `samenet` / `all` keywords and host names count as non-loopback),
    connection and disconnection logging on, statement logging that would capture payloads off.
    `listen_addresses` and the firewall are the host's job; this module reports what it can see.

Nothing here prints or returns a password: URLs are parsed, never echoed.
"""
from __future__ import annotations

import ipaddress
import os
import urllib.parse
from dataclasses import dataclass, field
from typing import Mapping, Optional

# libpq sslmode values, weakest first.
SSLMODES = ("disable", "allow", "prefer", "require", "verify-ca", "verify-full")
REQUIRED_REMOTE_SSLMODE = "verify-full"


@dataclass
class LinkPolicy:
    """The effective security parameters of one configured database connection."""
    host: str
    port: int
    database: str
    sslmode: str
    sslrootcert: str
    local: bool                                   # unix socket or loopback address: never on a network
    findings: list[str] = field(default_factory=list)

    @property
    def tls_applicable(self) -> bool:
        return not self.local


def _is_local_host(host: str) -> bool:
    if not host or host.startswith("/") or host.startswith("@"):
        return True                               # unix-domain socket (path or abstract namespace)
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def link_policy(url: str, *, sslmode: str = "", sslrootcert: str = "", production: bool,
                label: str = "DATABASE_URL", check_files: bool = True) -> LinkPolicy:
    """Parse `url` (SQLAlchemy or libpq URL) plus the explicit overrides (the services'
    DATABASE_SSLMODE / DATABASE_SSLROOTCERT settings, which win over the URL's query) and judge it.
    Findings are empty when the link satisfies the policy for its environment."""
    u = urllib.parse.urlsplit(url.replace("postgresql+psycopg2://", "postgresql://", 1))
    q = {k: v[-1] for k, v in urllib.parse.parse_qs(u.query).items()}
    host = u.hostname or q.get("host", "") or ""
    mode = (sslmode or q.get("sslmode", "") or "").strip().lower()
    root = (sslrootcert or q.get("sslrootcert", "") or "").strip()
    try:
        port = u.port or 5432
    except ValueError:
        port = 0
    pol = LinkPolicy(host=host or "unix-socket", port=port, database=u.path.lstrip("/"),
                     sslmode=mode or "prefer (libpq default)", sslrootcert=root, local=_is_local_host(host))
    if mode and mode not in SSLMODES:
        pol.findings.append(f"{label}: unknown sslmode {mode!r}")
        return pol
    if not production or pol.local:
        return pol
    # Production, remote: verified TLS or nothing.
    if mode != REQUIRED_REMOTE_SSLMODE:
        shown = mode or "unset (libpq default prefer: silently unencrypted if the server offers no TLS)"
        pol.findings.append(
            f"{label}: remote host {host} is reached with sslmode={shown}; production requires "
            f"sslmode={REQUIRED_REMOTE_SSLMODE} (encrypted AND the server certificate verified against the "
            "configured CA and host name)")
    if not root:
        pol.findings.append(f"{label}: no CA certificate configured (DATABASE_SSLROOTCERT or sslrootcert=): "
                            "the server certificate cannot be verified against an explicit trust anchor")
    elif root == "system":
        # The operating system's trust store: only libpq ≥ 16 knows the value; an older libpq would
        # treat "system" as a FILE NAME and fail at connect time — refuse it up front instead.
        major = libpq_major()
        if major is None:
            pol.findings.append(f"{label}: sslrootcert=system needs libpq 16 or newer, and the libpq version of "
                                "this process cannot be established")
        elif major < SYSTEM_TRUST_MIN_LIBPQ:
            pol.findings.append(f"{label}: sslrootcert=system needs libpq {SYSTEM_TRUST_MIN_LIBPQ} or newer; this "
                                f"process uses libpq {major} (configure an explicit CA file)")
    elif check_files:
        problem = ca_file_problem(root)
        if problem:
            pol.findings.append(f"{label}: the CA certificate file {root} {problem}")
    return pol


# sslrootcert=system (the OS trust store) exists since libpq 16.
SYSTEM_TRUST_MIN_LIBPQ = 16
_CA_READ_LIMIT = 4 * 1024 * 1024        # a CA bundle is kilobytes; refuse to slurp something huge


def libpq_major() -> Optional[int]:
    """Major version of the libpq THIS process links (psycopg2), or None if it cannot be established."""
    try:
        from psycopg2.extensions import libpq_version
        return int(libpq_version()) // 10000
    except Exception:                    # noqa: BLE001 — "unknown" is reported, never assumed
        return None


def _read_ca(path: str) -> bytes:
    """Open and read the file AS this process (the real readability test: permission bits, ACLs,
    mandatory access control, or a privileged user bypassing them all included). Separate so tests
    can inject a failure deterministically."""
    with open(path, "rb") as f:
        return f.read(_CA_READ_LIMIT + 1)


def ca_file_problem(path: str) -> Optional[str]:
    """Why `path` is not a usable CA trust anchor for libpq, or None. It must be (after symlinks — a
    CA bundle in /etc/ssl is commonly one) a regular file, actually readable by this process, and
    contain at least one PEM certificate that the TLS library loads. The message names the reason
    only: never the file's contents."""
    import stat
    try:
        st = os.stat(path)
    except FileNotFoundError:
        return "does not exist"
    except OSError as exc:
        return f"cannot be examined ({type(exc).__name__})"
    if stat.S_ISDIR(st.st_mode):
        return "is a directory, not a certificate file"
    if not stat.S_ISREG(st.st_mode):
        return "is not a regular file"
    try:
        data = _read_ca(path)
    except OSError as exc:
        return f"is not readable by this process ({type(exc).__name__})"
    if not data.strip():
        return "is empty"
    if len(data) > _CA_READ_LIMIT:
        return "is too large to be a CA certificate bundle"
    if b"-----BEGIN CERTIFICATE-----" not in data:
        return "contains no PEM certificate"
    import ssl
    try:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.load_verify_locations(cadata=data.decode("ascii", errors="strict"))
    except (ssl.SSLError, ValueError, UnicodeDecodeError) as exc:
        return f"does not contain a certificate the TLS library can load ({type(exc).__name__})"
    if not ctx.get_ca_certs():
        return "contains no usable certificate"
    return None


def connect_args_for(sslmode: str, sslrootcert: str) -> dict:
    """libpq keyword arguments that carry the explicit TLS settings to psycopg2 (empty = keep the
    URL's own parameters). Passed as connect_args, so they apply to every pooled connection."""
    out: dict = {}
    if sslmode:
        out["sslmode"] = sslmode.strip().lower()
    if sslrootcert:
        out["sslrootcert"] = sslrootcert.strip()
    return out


def session_findings(conn, *, expect_tls: bool) -> tuple[list[str], dict]:
    """What THIS session's link actually is, from the server's side (pg_stat_ssl): readable by any
    role for its own backend. expect_tls: the configured policy says the link is remote."""
    from sqlalchemy import text
    row = conn.execute(text("""
        SELECT s.ssl, s.version, s.cipher, COALESCE(host(inet_server_addr()), 'unix-socket'),
               current_setting('password_encryption')
          FROM pg_stat_ssl s WHERE s.pid = pg_backend_pid()""")).first()
    info = {"ssl": bool(row[0]) if row else False, "tls_version": row[1] if row else None,
            "server_addr": row[3] if row else None, "password_encryption": row[4] if row else None}
    out = []
    if expect_tls and not info["ssl"]:
        out.append("the database session is NOT encrypted although the link is remote")
    if info["ssl"] and info["tls_version"] in ("TLSv1", "TLSv1.1"):
        out.append(f"the database session uses obsolete {info['tls_version']}")
    if (info["password_encryption"] or "").lower() != "scram-sha-256":
        out.append(f"server password_encryption is {info['password_encryption']!r}; new passwords must be "
                   "stored as SCRAM-SHA-256 verifiers")
    return out, info


# pg_hba address keywords. None of them is loopback-only:
#   samehost  ANY address of the server itself — every interface, not only 127.0.0.1 / ::1: a client
#             on the network that connects to the server's LAN address matches it;
#   samenet   any address of any subnet the server is directly connected to;
#   all       every address.
# Which concrete addresses samehost / samenet match depends on the host's interfaces at connection
# time, which this audit cannot reliably observe, so they are classified conservatively: NOT loopback.
_HBA_KEYWORDS = ("samehost", "samenet", "all")


def _hba_network(addr: Optional[str], mask: Optional[str]):
    """The IP network of a pg_hba rule, from pg_hba_file_rules' address / netmask columns, or None.
    The view reports `::1/128` as address '::1' + netmask 'ffff:…:ffff' — a form `ipaddress` does not
    accept for IPv6 — so a netmask is converted to its prefix length first."""
    if not addr or addr in _HBA_KEYWORDS:
        return None
    try:
        if "/" in addr or not mask:
            return ipaddress.ip_network(addr, strict=False)
        host = ipaddress.ip_address(addr)
        m = ipaddress.ip_address(mask)
        if m.version != host.version:
            return None
        bits = bin(int(m))[2:].zfill(m.max_prefixlen)
        if "01" in bits:                  # not a contiguous mask
            return None
        return ipaddress.ip_network(f"{addr}/{bits.count('1')}", strict=False)
    except ValueError:
        return None


def _addr_is_loopback(addr: Optional[str], mask: Optional[str]) -> bool:
    """True only for an explicit network that lies entirely inside 127.0.0.0/8 or ::1/128. Host
    names and the samehost / samenet / all keywords are never loopback (see _HBA_KEYWORDS)."""
    net = _hba_network(addr, mask)
    if net is None:
        return False
    if net.version == 4:
        return net.subnet_of(ipaddress.ip_network("127.0.0.0/8"))
    return net.subnet_of(ipaddress.ip_network("::1/128"))


def _addr_is_world(addr: Optional[str], mask: Optional[str]) -> bool:
    if addr in ("all", "samenet"):
        return True
    net = _hba_network(addr, mask)
    return net is not None and net.prefixlen == 0


def hba_findings(rules) -> list[str]:
    """Judge pg_hba rules (rows of pg_hba_file_rules: line_number, type, database, user_name,
    address, netmask, auth_method, error). Pure function: unit-testable without a server."""
    out = []
    for line, typ, _db, _users, addr, mask, method, err in rules:
        where = f"pg_hba line {line}"
        if err:
            out.append(f"{where}: the rule has an error ({err}) and is ignored by the server")
            continue
        if method in ("trust",) and typ != "local":
            out.append(f"{where}: {typ} {addr or ''} uses trust (no authentication) over TCP")
        if method in ("password", "md5"):
            out.append(f"{where}: {typ} uses {method}; require scram-sha-256")
        if method == "trust" and typ == "local":
            out.append(f"{where}: local connections use trust (any OS user may log in as any role)")
        if typ in ("host", "hostnossl") and not _addr_is_loopback(addr, mask) and method != "reject":
            out.append(f"{where}: non-loopback {typ} rule for {addr or '?'} accepts unencrypted connections "
                       "(use hostssl)")
        if typ.startswith("host") and _addr_is_world(addr, mask) and method != "reject":
            out.append(f"{where}: {typ} rule open to every address ({addr}); restrict it to the approved "
                       "application / administration networks")
    return out


def server_findings(conn) -> tuple[list[str], list[str], dict]:
    """Server-side connection security, read with a superuser (pg_hba_file_rules needs it).
    Returns (findings, not_verified, settings): `not_verified` lists checks the connected role
    could not perform (they must NOT be read as passing)."""
    from sqlalchemy import text
    names = ("ssl", "password_encryption", "listen_addresses", "log_connections", "log_disconnections",
             "log_statement", "ssl_min_protocol_version")
    st = {}
    for n in names:
        try:
            st[n] = conn.execute(text("SELECT current_setting(:n, true)"), {"n": n}).scalar()
        except Exception:          # noqa: BLE001 — reported as not verified, never as passing
            st[n] = None
    out, nv = [], []
    if st["ssl"] != "on":
        out.append(f"ssl is {st['ssl']!r}: the server offers no TLS, so every remote connection is clear text")
    if (st["password_encryption"] or "").lower() != "scram-sha-256":
        out.append(f"password_encryption is {st['password_encryption']!r} (require scram-sha-256)")
    la = (st["listen_addresses"] or "").replace(" ", "")
    if la in ("*", "0.0.0.0", "::") or "*" in la.split(","):  # nosec B104  # compares the server's listen_addresses setting (read with current_setting above) to report a finding; nothing is bound here
        out.append(f"listen_addresses={st['listen_addresses']!r}: the server listens on every interface; "
                   "bind only the interfaces the approved networks reach (host firewall still required)")
    # PostgreSQL < 18: a boolean; 18: a list of aspects ('' = off). Anything else is on.
    if (st["log_connections"] or "").lower() in ("off", "", "false"):
        out.append("log_connections is off: successful and failed authentications are not audited")
    if (st["log_disconnections"] or "").lower() not in ("on", "true"):
        out.append("log_disconnections is off: session ends (and durations) are not audited")
    if (st["log_statement"] or "").lower() in ("all", "mod"):
        out.append(f"log_statement={st['log_statement']!r} writes statement text — tokens, contact data and "
                   "payloads — to the server log; use 'ddl' or 'none'")
    if st.get("ssl_min_protocol_version") and st["ssl_min_protocol_version"] in ("TLSv1", "TLSv1.1"):
        out.append(f"ssl_min_protocol_version={st['ssl_min_protocol_version']} allows obsolete TLS")
    try:
        with conn.begin_nested():
            rules = list(conn.execute(text(
                "SELECT line_number, type, database, user_name, address, netmask, auth_method, error "
                "FROM pg_hba_file_rules ORDER BY line_number")))
        out += hba_findings([(r[0], r[1], r[2], r[3], r[4], r[5], r[6], r[7]) for r in rules])
    except Exception as exc:       # noqa: BLE001
        nv.append(f"pg_hba rules not readable by this role ({type(exc).__name__}): connect as a superuser")
    return out, nv, st


def describe(pol: LinkPolicy) -> str:
    if pol.local:
        return f"{pol.host}:{pol.port}/{pol.database} local link (TLS not applicable)"
    return (f"{pol.host}:{pol.port}/{pol.database} sslmode={pol.sslmode} "
            f"CA={'set' if pol.sslrootcert else 'unset'}")


def env_policy(env: Mapping[str, str], url_var: str, *, production: bool) -> Optional[LinkPolicy]:
    url = env.get(url_var, "")
    if not url:
        return None
    return link_policy(url, sslmode=env.get("DATABASE_SSLMODE", ""), sslrootcert=env.get("DATABASE_SSLROOTCERT", ""),
                       production=production, label=url_var)
