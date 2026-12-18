"""`dev/env/upgrade.sh` on DISPOSABLE clusters: a fresh empty cluster becomes fully ready; a re-run changes nothing;
a dry run changes nothing; a wrong credential, a production tap, a missing superuser are refused with what to do."""
from __future__ import annotations

import re

from . import stack
from .stack import show


def _ready(c: stack.Cluster) -> None:
    r = c.tool("doctor")
    assert r.returncode == 0, show(r)
    assert "RESULT: READY" in r.stdout
    assert r.stdout.count("VERDICT     READY") == 3


def test_fresh_empty_cluster_becomes_fully_ready_and_a_rerun_changes_nothing(cluster):
    c = cluster
    c.write_env(extra=c.keys())
    assert c.databases() == ["postgres"] and c.roles() == ["pe"]          # nothing there: no database, no role

    r = c.tool("upgrade")
    assert r.returncode == 0, show(r)
    out = r.stdout
    for step in ("twin: create database twin", "twin: provision the role model", "twin: migrate apply",
                 "commerce: db_migrate apply", "weespas: db_migrate install", "weespas: grants + privilege audit",
                 "register assertion key test-authority-1 (commerce-tenant)",
                 "register assertion key test-authority-1.review (commerce-review)",
                 "register assertion key test-authority-1 (twin-session)",
                 "register assertion key test-weespas-api-1 (weespas-api)"):
        assert step in out, f"missing step {step!r}\n{show(r)}"
    assert "RESULT: READY" in out and "FAILED" not in out
    assert set(c.databases()) == {"postgres", "twin", "commerce", "weespas"}
    # the role model, not a single-role stack: every table is owned by the owner role, the runtime role owns nothing
    for db, owner in (("twin", "twin_owner"), ("commerce", "commerce_owner"), ("weespas", "weespas_owner")):
        owners = {r[0] for r in c.sql(db, """SELECT DISTINCT pg_get_userbyid(c.relowner) FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'public' AND c.relkind = 'r'
            AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = c.oid AND d.deptype = 'e')""")}
        assert owners == {owner}, (db, owners)
    _ready(c)

    before = c.fingerprint()
    again = c.tool("upgrade")
    assert again.returncode == 0, show(again)
    assert "RESULT: READY" in again.stdout
    assert again.stdout.count("not needed") == 3, show(again)             # no superuser step the second time
    assert "create database" not in again.stdout and "already registered" in again.stdout
    assert "weespas: db_migrate upgrade   (current)" in again.stdout
    assert c.fingerprint() == before                                      # schema, roles, bookkeeping: identical


def test_the_output_never_contains_a_credential(ready):
    c = ready
    secret = "s3cr3t-Passw0rd-never-printed"
    # a password inside a URL (discouraged, but people do it): trust authentication ignores it, the tool must not echo it
    text = c.env_file.read_text().replace("//commerce_migrator@", f"//commerce_migrator:{secret}@")
    c.env_file.write_text(text)
    for args in (("upgrade", "--dry-run"), ("upgrade",), ("doctor",)):
        r = c.tool(*args)
        assert secret not in r.stdout + r.stderr, f"{args}: the password was printed"
        assert "[password in URL]" in r.stdout or args == ("doctor",)


def test_dry_run_changes_nothing(cluster):
    c = cluster
    c.write_env()
    r = c.tool("upgrade", "--dry-run")
    assert r.returncode == 0, show(r)
    assert "DRY RUN — nothing was changed" in r.stdout
    assert "WOULD RUN" in r.stdout and "$ python -m PE.twin.migrate apply --database twin" in r.stdout
    assert c.databases() == ["postgres"] and c.roles() == ["pe"]


def test_dry_run_on_a_ready_environment_changes_nothing_and_a_rerun_changes_nothing(ready):
    c = ready
    before = c.fingerprint()
    r = c.tool("upgrade", "--dry-run")
    assert r.returncode == 0, show(r)
    assert "DRY RUN — nothing was changed" in r.stdout and c.fingerprint() == before
    r = c.tool("upgrade")                                                # the real thing, on a ready environment
    assert r.returncode == 0 and "RESULT: READY" in r.stdout, show(r)
    assert r.stdout.count("not needed") == 3 and "already registered" in r.stdout
    assert c.fingerprint() == before


def test_without_a_superuser_url_a_missing_role_model_is_refused_with_the_exact_commands(cluster):
    c = cluster
    c.write_env(admin=False)
    for db in ("twin", "commerce", "weespas"):
        c.createdb(db)
    before = c.fingerprint()
    r = c.tool("upgrade")
    assert r.returncode == 3, show(r)
    assert "nothing was changed" in r.stderr.lower()
    assert "PE_DEV_DB_ADMIN_URL=postgresql://postgres@127.0.0.1:<port>/postgres" in r.stderr
    for svc in ("twin", "commerce", "weespas"):
        assert re.search(rf"-m PE\.ops\.db provision --service {svc} --database {svc}", r.stderr), show(r)
    assert c.fingerprint() == before and c.roles() == ["pe"]


def test_a_runtime_credential_given_as_the_migration_credential_is_refused_before_anything_changes(ready):
    c = ready
    before = c.fingerprint()
    c.write_env(extra=c.keys(), migration_roles={"commerce": "commerce_app"})
    r = c.tool("upgrade")
    assert r.returncode == 3, show(r)
    assert "PE_COMMERCE_MIGRATION_DATABASE_URL connects as commerce_app — a RUNTIME credential" in r.stderr
    assert "PE_COMMERCE_MIGRATION_DATABASE_URL=postgresql+psycopg2://commerce_migrator@127.0.0.1:" in r.stderr
    assert "migrate apply" not in r.stdout                               # refused at inspection: no step ran
    assert c.fingerprint() == before


def test_missing_migration_credentials_say_exactly_which_lines_to_add(cluster):
    c = cluster
    c.write_env(migration=False)
    r = c.tool("upgrade")
    assert r.returncode == 2, show(r)
    for var in ("PE_TWIN_MIGRATION_DATABASE_URL", "PE_COMMERCE_MIGRATION_DATABASE_URL",
                "PE_WEESPAS_MIGRATION_DATABASE_URL"):
        assert f"{var}=postgresql+psycopg2://" in r.stderr
    assert "env.example" in r.stderr and c.databases() == ["postgres"]


def test_a_production_tap_and_a_remote_server_are_refused(cluster):
    c = cluster
    c.write_env(extra={"COMMERCE_ENV": "production"})
    r = c.tool("upgrade")
    assert r.returncode == 3 and "only runs on the DEVELOPMENT tap" in r.stderr, show(r)
    assert "ops/README.md" in r.stderr
    c.write_env()
    r = c.tool("upgrade", env={"APP_ENV": "production"})                 # the service's own variable wins
    assert r.returncode == 3 and "weespas tap = 'production'" in r.stderr, show(r)
    c.write_env()
    c.env_file.write_text(c.env_file.read_text().replace(f"twin_migrator@127.0.0.1:{c.port}", "twin_migrator@db.example.org:5432"))
    r = c.tool("upgrade", "--dry-run")
    assert r.returncode == 3 and "not this machine" in r.stderr, show(r)
    assert c.databases() == ["postgres"] and c.roles() == ["pe"]


def test_an_unreachable_server_is_a_configuration_error_that_says_how_to_start_it(cluster):
    c = cluster
    c.write_env(admin=False)
    c.stop()
    r = c.tool("upgrade")
    assert r.returncode == 2, show(r)
    assert "cannot connect with the migration credential" in r.stderr and "unreachable" in r.stderr
    assert "pg_lsclusters" in r.stderr
    c.start()


def test_a_wrong_password_names_the_pgpass_line(ready):
    """Password authentication for ONE role (scram), the rest of the cluster stays trust."""
    c = ready
    c.sql("postgres", "SET password_encryption = 'scram-sha-256'", "ALTER ROLE twin_migrator PASSWORD 'right-password'")
    hba = c.dir / "data" / "pg_hba.conf"
    hba.write_text("host all twin_migrator 127.0.0.1/32 scram-sha-256\n" + hba.read_text())
    c.sql("postgres", "SELECT pg_reload_conf()")
    wrong = c.dir / "pgpass-wrong"
    wrong.write_text(f"127.0.0.1:{c.port}:twin:twin_migrator:wrong-password\n")
    wrong.chmod(0o600)
    r = c.tool("upgrade", env={"PGPASSFILE": str(wrong)})
    assert r.returncode == 2, show(r)
    assert "credential" in r.stderr and f"127.0.0.1:{c.port}:twin:twin_migrator:<password>" in r.stderr
    assert "wrong-password" not in r.stdout + r.stderr
    right = c.dir / "pgpass-right"
    right.write_text(f"127.0.0.1:{c.port}:twin:twin_migrator:right-password\n")
    right.chmod(0o600)
    r = c.tool("upgrade", env={"PGPASSFILE": str(right)})
    assert r.returncode == 0, show(r)
    assert "right-password" not in r.stdout + r.stderr


def test_a_role_added_by_a_newer_release_triggers_the_superuser_step_automatically(ready):
    """The environment was provisioned by an earlier release (one role of today's model does not exist yet)."""
    c = ready
    c.sql("commerce", "DROP OWNED BY commerce_weesstock")
    c.sql("postgres", "DROP ROLE commerce_weesstock")
    r = c.tool("doctor")
    assert r.returncode == 1 and "MISSING: commerce_weesstock" in r.stdout, show(r)
    r = c.tool("upgrade")
    assert r.returncode == 0, show(r)
    assert "commerce: provision the role model   (superuser; reasons: role(s) of this release's model are missing: " \
           "commerce_weesstock" in r.stdout
    assert r.stdout.count("not needed") == 2
    _ready(c)


def test_a_legacy_weespas_database_is_never_adopted_without_the_explicit_flag(cluster):
    c = cluster
    c.write_env(extra=c.keys())
    c.createdb("weespas")
    c.provision("weespas", "weespas")
    # the observed pre-Alembic `commercial` shape (synthetic rows; weespas/tests/postgres/legacy_fixture.py), owned
    # by the owner role as after `provision`
    r = c.run("weespas", ["-c", "import sys; from PE.weespas.tests.postgres import legacy_fixture as LF; "
                                "LF.build(sys.argv[1], 'observed')", c.url("pe", "weespas")],
              {"SECRET_KEY": "t" * 64, "APP_ENV": "test", "DATABASE_URL": c.url("pe", "weespas")})
    assert r.returncode == 0, show(r)
    # A real pre-Alembic database cannot hold columns that later revisions add; the fixture builds `users` from
    # TODAY's model and removes the post-baseline columns it knows — make that hold for the newest revision too.
    c.sql("weespas", "ALTER TABLE users DROP COLUMN IF EXISTS shop_presence_visibility",
          "ALTER TABLE users DROP COLUMN IF EXISTS share_phone_with_shops")
    c.provision("weespas", "weespas", findings_ok=True)                  # moves the legacy tables to weespas_owner
    rows = c.scalar("weespas", "SELECT count(*) FROM users")
    before = c.fingerprint()

    r = c.tool("upgrade")
    assert r.returncode == 3, show(r)
    assert "weespas: adopt-legacy --dry-run" in r.stdout and "dry run: nothing was changed" in r.stdout
    assert "run this command again with --adopt-legacy" in r.stderr and "pg_dump" in r.stderr
    assert c.fingerprint()["schema:weespas"] == before["schema:weespas"]
    assert c.scalar("weespas", "SELECT to_regclass('public.alembic_version')") is None

    r = c.tool("upgrade", "--adopt-legacy")
    assert r.returncode == 0, show(r)
    assert "adopted the legacy database" in r.stdout and "RESULT: READY" in r.stdout
    assert c.scalar("weespas", "SELECT count(*) FROM users") == rows     # every legacy row kept
    _ready(c)
    v = c.weespas_startup_verify()                                       # the API's own start-up check, verify mode
    assert v.returncode == 0 and "verify: OK" in v.stdout, show(v)
    again = c.tool("upgrade")                                            # now an ordinary Alembic database
    assert again.returncode == 0 and "weespas: db_migrate upgrade   (current)" in again.stdout, show(again)


PREVIOUS_RELEASE = "f224fb2"                 # the baseline this increment started from (Weespas head d2e3f4a5b6c7)


def test_a_weespas_database_of_the_previous_release_upgrades_to_this_head_and_starts_under_verify(cluster, tmp_path):
    """Installed by the PREVIOUS release's own code (git archive of its weespas/ + ops/), holding a row, then upgraded
    by this checkout's one command — the path every existing Weespas database takes."""
    import subprocess
    c = cluster
    old = tmp_path / "old" / "PE"
    old.mkdir(parents=True)
    ar = subprocess.run(f"git -C {stack.REPO} archive {PREVIOUS_RELEASE} weespas ops | tar -x -C {old}", shell=True,  # nosec B602 B607 — fixed arguments
                        capture_output=True, text=True)
    assert ar.returncode == 0, ar.stderr
    c.write_env(extra=c.keys())
    c.createdb("weespas")
    c.provision("weespas", "weespas")
    env = {"SECRET_KEY": "t" * 64, "APP_ENV": "development", "DATABASE_URL": c.url("weespas_app", "weespas"),
           "ALEMBIC_DATABASE_URL": c.url("weespas_migrator", "weespas"), "ALEMBIC_SET_ROLE": "weespas_owner",
           "PYTHONPATH": str(old.parent)}
    r = c.run("weespas", ["-m", "PE.weespas.scripts.db_migrate", "install"], env, cwd=str(old / "weespas"))
    assert r.returncode == 0, show(r)
    before_rev = c.scalar("weespas", "SELECT version_num FROM alembic_version")
    assert before_rev == "d2e3f4a5b6c7"
    role = c.scalar("weespas", "SELECT e.enumlabel FROM pg_enum e JOIN pg_attribute a ON a.atttypid = e.enumtypid "
                               "JOIN pg_class k ON k.oid = a.attrelid WHERE k.relname = 'users' AND a.attname = 'role' "
                               "ORDER BY e.enumsortorder LIMIT 1")
    c.sql("weespas", "INSERT INTO users (id, name, email, phone, hashed_password, role, notify_inquiries_sms, "
                     "notify_inquiries_email, notify_digest_email, notify_push) VALUES ('u-prev-1', 'Development "
                     f"Person', 'u-prev-1@example.invalid', '+254199000001', 'x', '{role}', true, false, false, false)")  # nosec B608
    d = c.tool("doctor")
    assert d.returncode == 1 and "this release requires" in d.stdout and "BEHIND" in d.stdout, show(d)
    v = c.weespas_startup_verify()
    assert v.returncode != 0 and "DatabaseNotReady" in v.stderr           # what the service says before the upgrade

    r = c.tool("upgrade")
    assert r.returncode == 0, show(r)
    assert "weespas: db_migrate upgrade   (behind)" in r.stdout and "RESULT: READY" in r.stdout
    head = c.scalar("weespas", "SELECT version_num FROM alembic_version")
    assert head != before_rev and f"schema      {head} — this release: {head} — CURRENT" in r.stdout
    assert c.scalar("weespas", "SELECT count(*) FROM users WHERE id = 'u-prev-1'") == 1   # the row is still there
    v = c.weespas_startup_verify()
    assert v.returncode == 0 and "verify: OK" in v.stdout, show(v)
    fp = c.fingerprint()
    assert c.tool("upgrade").returncode == 0 and c.fingerprint() == fp    # re-run: no change


def test_mark_development_sets_the_marker_once_and_only_on_request(ready):
    c = ready
    assert c.fingerprint()["comment:twin"] is None
    r = c.tool("upgrade", "--mark-development")
    assert r.returncode == 0, show(r)
    for db in ("twin", "commerce", "weespas"):
        assert c.fingerprint()[f"comment:{db}"] == "pe-demo-seed:development"
    r = c.tool("upgrade", "--mark-development")
    assert r.returncode == 0 and r.stdout.count("already marked (pe-demo-seed:development)") == 3, show(r)
    r = c.tool("doctor")
    assert "database marker: pe-demo-seed:development" in r.stdout and "is not marked" not in r.stdout
