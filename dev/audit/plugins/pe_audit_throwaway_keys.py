"""pytest plugin of the audit runner (`-p pe_audit_throwaway_keys`): a THROWAWAY RS256 pair for a test process.

dev/keys/insar_jwt_{private,public}.pem is the signing pair of a developer's local stack and is usually absent from
the checkout. Suites that read the pair by path get a throwaway one, generated in the run's private temp directory and
served for exactly those two file names. Nothing is written into the repository; the key signs nothing but this pytest
process's own synthetic tokens. Used only when dev/keys holds no pair (dev/audit/runner.sh).
(Same mechanism as the runner plugin of the 2026-12-15 WP-C9 evidence, kept in the repository so the audit does not
depend on an evidence directory.)
"""
import os
import pathlib
import subprocess  # nosec B404 — fixed openssl argv
import tempfile

_dir = pathlib.Path(os.environ.get("PE_TMP") or tempfile.mkdtemp(prefix="peauditk")) / "throwaway-keys"
_dir.mkdir(parents=True, exist_ok=True)
_priv, _pub = _dir / "insar_jwt_private.pem", _dir / "insar_jwt_public.pem"
if not _priv.exists():
    subprocess.run(["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", str(_priv)],  # nosec B603 B607
                   check=True, capture_output=True)
    subprocess.run(["openssl", "rsa", "-in", str(_priv), "-pubout", "-out", str(_pub)], check=True, capture_output=True)  # nosec B603 B607
    os.chmod(_priv, 0o600)
os.environ["COMMERCE_JWT_PUBLIC_KEY_PATH"] = str(_pub)
_MAP = {"insar_jwt_private.pem": _priv, "insar_jwt_public.pem": _pub}
_orig_read_text = pathlib.Path.read_text
_orig_read_bytes = pathlib.Path.read_bytes
_orig_exists = pathlib.Path.exists


def _redirect(p):
    if p.name in _MAP and p.parent.name == "keys" and p.parent.parent.name == "dev":
        return _MAP[p.name]
    return None


def _read_text(self, *a, **k):
    r = _redirect(self)
    return _orig_read_text(r if r is not None else self, *a, **k)


def _read_bytes(self, *a, **k):
    r = _redirect(self)
    return _orig_read_bytes(r if r is not None else self, *a, **k)


def _exists(self, *a, **k):
    r = _redirect(self)
    return _orig_exists(r if r is not None else self, *a, **k)


pathlib.Path.read_text = _read_text
pathlib.Path.read_bytes = _read_bytes
pathlib.Path.exists = _exists
