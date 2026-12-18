"""ops/db/migration_preflight.explain and dev/env/config: pure functions (no database)."""
from __future__ import annotations

import pytest

from PE.dev.env import config as C
from PE.ops.db import migration_preflight as MP
from PE.ops.db import privileges as P


class _PgError(Exception):
    def __init__(self, msg, pgcode=None):
        super().__init__(msg)
        self.pgcode = pgcode


URL = "postgresql+psycopg2://commerce_app:hunter2-secret@127.0.0.1:5433/commerce"


@pytest.mark.parametrize("message,code,needle", [
    ("permission denied for schema public", "42501", "COMMERCE_MIGRATION_DATABASE_URL=postgresql+psycopg2://commerce_migrator@127.0.0.1:5433/commerce"),
    ("must be owner of table listings", "42501", "COMMERCE_MIGRATION_SET_ROLE=commerce_owner"),
    ("no schema has been selected to create in", "3F000", "commerce_migrator"),
    ('permission denied to set role "commerce_owner"', "42501", "it is not the migration credential"),
    ('role "commerce_weesstock" does not exist', "42704", "provision --service commerce --database commerce"),
    ("canceling statement due to lock timeout", "55P03", "pg_stat_activity"),
    ('connection to server at "127.0.0.1", port 5433 failed: Connection refused', None, "pg_lsclusters"),
    ('FATAL:  password authentication failed for user "commerce_migrator"', "28P01", "127.0.0.1:5433:commerce:<role>:<password>"),
    ("fe_sendauth: no password supplied", None, "~/.pgpass"),
    ('FATAL:  database "commerce" does not exist', "3D000", "createdb"),
    ('FATAL:  permission denied for database "commerce"', "42501", "grants CONNECT"),
])
def test_every_natural_failure_gets_a_cause_and_a_fix(message, code, needle):
    lines = MP.explain(_PgError(message, code), P.COMMERCE, url_env="COMMERCE_MIGRATION_DATABASE_URL", url=URL,
                       set_role_env="COMMERCE_MIGRATION_SET_ROLE")
    joined = "\n".join(lines)
    assert lines and "cause:" in lines[0] and "fix" in joined, joined
    assert needle in joined, joined
    assert "hunter2-secret" not in joined                                 # never the password of the URL


def test_an_unrelated_error_gets_no_invented_advice():
    assert MP.explain(_PgError("division by zero", "22012"), P.COMMERCE, url_env="X", url=URL) == []


def test_describe_never_shows_a_password():
    assert "hunter2-secret" not in C.describe(URL)
    assert C.describe(URL) == "commerce_app@127.0.0.1:5433/commerce [password in URL]"
    assert C.describe(None) == "(not set)"


def test_dev_env_is_parsed_not_executed(tmp_path):
    f = tmp_path / "dev.env"
    f.write_text("# comment\nexport A=1\nB='two words'\nC=\"x\"\nD=$(touch %s/pwned)\nE=plain # trailing\n\n" % tmp_path)
    v = C.parse_env_file(f)
    assert v == {"A": "1", "B": "two words", "C": "x", "D": "$(touch %s/pwned)" % tmp_path, "E": "plain"}
    assert not (tmp_path / "pwned").exists()


def test_the_environment_wins_over_the_file_and_the_services_own_tap_wins(tmp_path):
    f = tmp_path / "dev.env"
    f.write_text("PE_COMMERCE_DATABASE_URL=postgresql://commerce_app@127.0.0.1:1/a\nPE_WEESPAS_APP_ENV=development\n")
    cfg = C.load({"PE_DEV_ENV_FILE": str(f)})
    assert cfg.services["commerce"].runtime_url.endswith("/a") and cfg.taps["weespas"] == "development"
    C.refuse_production(cfg)
    cfg = C.load({"PE_DEV_ENV_FILE": str(f), "PE_COMMERCE_DATABASE_URL": "postgresql://commerce_app@127.0.0.1:1/b",
                  "APP_ENV": "production"})
    assert cfg.services["commerce"].runtime_url.endswith("/b")
    with pytest.raises(C.Refused, match="DEVELOPMENT tap"):
        C.refuse_production(cfg)
    for tap in ("prod", "staging", "live"):
        with pytest.raises(C.Refused):
            C.refuse_production(C.load({"PE_DEV_ENV_FILE": str(f), "COMMERCE_ENV": tap}))
    with pytest.raises(C.Refused, match="not this machine"):
        C.refuse_production(C.load({"PE_DEV_ENV_FILE": str(f),
                                    "PE_TWIN_MIGRATION_DATABASE_URL": "postgresql://twin_migrator@10.0.0.5:5432/twin"}))
    # a unix socket is local
    C.refuse_production(C.load({"PE_DEV_ENV_FILE": str(f),
                                "PE_DEV_DB_ADMIN_URL": "postgresql:///postgres?host=/var/run/postgresql&port=5433"}))
