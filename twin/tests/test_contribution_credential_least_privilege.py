"""M7 — least privilege of the contribution credential (twin 0022; ops/db/privileges.py RoleModel.submitter_reads).

`twin_contributor` is the credential with which the twin API FILES a contributed CSV. Until twin 0022 it read like the
API's read credential (measured on 85389df: SELECT on 83 of 86 tables, 18 of 18 views, the state of 10 of 10
sequences, and SELECT by default on every future table). These tests are direct SQL on the REAL credential in a
disposable PostgreSQL database provisioned and migrated as production:

  * what it can do: file a submission and its bytes under the database-verified session of a designated contributor,
    find that same submission again (the idempotent replay), and read the two readiness records;
  * what it cannot do: read another contributor's submission, any designation but the verified account's own, the
    original bytes, a result, a dataset version, the history, a registry table, a view or a sequence — or switch the
    row security off;
  * the two-credential boundary and the own-submission reads of the API are unchanged (twin_worker, twin_api);
  * a database without the row security, or a credential holding more (or less), is reported — by the readiness check,
    by the role-model audit and by the API's start-up check — and the role model repairs the drift;
  * a database at schema version 21 with the previous release's grants upgrades additively to the schema and the
    privileges of a fresh install, keeping every row.

SYNTHETIC accounts and designations only (tests/conftest.py: "TEST FIXTURE" in every designation row).
"""
from __future__ import annotations

import dataclasses
import io

import psycopg2
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from PE.ops.db import assertions as A
from PE.ops.db import privileges as P
from PE.twin import migrate as M
from PE.twin import schema_check
from PE.twin.api.app import verify_credentials
from PE.twin.contributions import contract as C
from PE.twin.contributions import service as S

from .conftest import twin_assertion
from .identity_support import catalog_lines

ENGINEER, SURVEYOR = "weespas-eng-0100", "weespas-surveyor-0200"          # designated data contributors (conftest)
REVIEWER, USER = "weespas-user-0042", "weespas-user-0007"                 # a designated REVIEWER; an ordinary account
ALLOWED = ("contribution_submission", "twin_database_identity", "twin_operator_designation", "twin_schema_migrations")
DENIED = "permission denied"


def q(engine, sql: str, session: tuple | None = None, **kw) -> list:
    """Rows of `sql` on `engine` — in a transaction that presents the session authority's assertion for `session`
    (subject, role) when one is given, exactly as the API presents it."""
    with engine.connect() as c:
        if session:
            A.establish(c, twin_assertion(*session), A.AUD_TWIN)
        out = [tuple(r) for r in c.execute(text(sql), kw)]
        c.rollback()
    return out


def refused(engine, sql: str, match: str, session: tuple | None = None, **kw) -> None:
    with pytest.raises(DBAPIError, match=match):
        with engine.begin() as c:
            if session:
                A.establish(c, twin_assertion(*session), A.AUD_TWIN)
            c.execute(text(sql), kw)


def all_refused(engine, statements, match: str, session: tuple | None = None) -> int:
    """Every statement is refused — each tried in ONE transaction of the credential (a savepoint each), with the
    assertion of `session` presented when one is given. Returns how many were tried."""
    n = 0
    with engine.connect() as c:
        if session:
            A.establish(c, twin_assertion(*session), A.AUD_TWIN)
        for sql in statements:
            with pytest.raises(DBAPIError, match=match):
                with c.begin_nested():
                    c.execute(text(sql))
            n += 1
        c.rollback()
    return n


def file(engine, who: str, content: bytes = b"record_id\nSYN-1\n", *, dataset_key: str = "synthetic-least-privilege", **kw) -> dict:
    """File a submission as the API does (service.submit on the contribution credential, the assertion of `who`)."""
    return S.submit(engine, contributor_subject=who, contributor_role="user",
                    authorization_evidence={"authority": "TEST", "contribution_grant": "subject"},
                    declaration={"purpose": C.FIELD_OBSERVATIONS, "dataset_key": dataset_key, "notes": "SYNTHETIC"},
                    content=content, filename="synthetic.csv", content_type="text/csv", declared_sha256=None,
                    request_id="req-least-privilege-01", db_assertion=twin_assertion(who, "user"), **kw)


def relations(su) -> dict:
    """Every table, view and sequence of the twin's own schema (extension members excluded), by kind."""
    out: dict = {"r": [], "v": [], "S": []}
    for name, kind in q(su, """SELECT c.relname, c.relkind::text FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                                WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'v', 'm', 'S')
                                  AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = c.oid AND d.deptype = 'e'
                                                  AND d.classid = 'pg_class'::regclass) ORDER BY 1"""):
        out["r" if kind in ("r", "p") else "v" if kind in ("v", "m") else "S"].append(name)
    return out


def privilege_lines(su) -> set[str]:
    """Everything a parity check of PRIVILEGES needs beyond catalog_lines: every policy, the row-security switches,
    the default privileges, and each role's effective table / view / sequence privileges."""
    with su.connect() as c:
        return {r[0] for r in c.execute(text("""
            SELECT 'pol ' || c.relname || ' ' || p.polname || ' ' || p.polcmd || ' ' || p.polpermissive || ' '
                   || ARRAY(SELECT CASE WHEN r = 0 THEN 'public' ELSE pg_get_userbyid(r) END FROM unnest(p.polroles) r ORDER BY 1)::text
                   || ' ' || coalesce(pg_get_expr(p.polqual, p.polrelid), '') || ' / ' || coalesce(pg_get_expr(p.polwithcheck, p.polrelid), '')
              FROM pg_policy p JOIN pg_class c ON c.oid = p.polrelid
            UNION ALL SELECT 'rls ' || c.relname || ' ' || c.relrowsecurity || ' ' || c.relforcerowsecurity FROM pg_class c
             WHERE c.relnamespace = 'public'::regnamespace AND c.relkind = 'r'
            UNION ALL SELECT 'dflt ' || d.defaclobjtype || ' ' || pg_get_userbyid(a.grantee) || ' ' || a.privilege_type
              FROM pg_default_acl d, aclexplode(d.defaclacl) a
            UNION ALL SELECT 'priv ' || r.rolname || ' ' || c.relname || ' ' || p.p
              FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
              CROSS JOIN (SELECT rolname FROM pg_roles WHERE rolname LIKE 'twin\\_%') r
              CROSS JOIN (VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('DELETE'), ('TRUNCATE'), ('REFERENCES'), ('TRIGGER')) p(p)
             WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'v', 'm') AND has_table_privilege(r.rolname, c.oid, p.p)
            UNION ALL SELECT 'seq ' || r.rolname || ' ' || c.relname || ' ' || p.p
              FROM pg_sequence s JOIN pg_class c ON c.oid = s.seqrelid JOIN pg_namespace n ON n.oid = c.relnamespace
              CROSS JOIN (SELECT rolname FROM pg_roles WHERE rolname LIKE 'twin\\_%') r
              CROSS JOIN (VALUES ('SELECT'), ('USAGE'), ('UPDATE')) p(p)
             WHERE n.nspname = 'public' AND has_sequence_privilege(r.rolname, s.seqrelid, p.p)"""))}


# ---- what the credential can and cannot do --------------------------------------------------------------------------
def test_the_contribution_credential_files_and_reads_back_only_what_its_verified_session_filed(twin):
    db = twin
    su, con, worker, api, backup = db.superuser(), db.engine("twin_contributor"), db.worker(), db.api(), db.engine("twin_backup")
    try:
        # it FILES: two datasets of one contributor, one of another — each under that account's verified session
        mine = file(con, ENGINEER)
        mine2 = file(con, ENGINEER, b"record_id\nSYN-2\n", dataset_key="synthetic-second")
        theirs = file(con, SURVEYOR)
        assert not mine["replay"] and not mine2["replay"] and not theirs["replay"]
        assert len({mine["submission_uid"], mine2["submission_uid"], theirs["submission_uid"]}) == 3
        assert q(su, "SELECT contributor_subject, submitted_by FROM contribution_submission ORDER BY submitted_at") == [
            (ENGINEER, "twin_contributor"), (ENGINEER, "twin_contributor"), (SURVEYOR, "twin_contributor")]
        assert q(su, "SELECT count(*) FROM contribution_original") == [(3,)]
        # … and finds the SAME submission again: the idempotent replay still works, with no second row anywhere
        again = file(con, ENGINEER)
        assert again == {**mine, "replay": True}
        assert file(con, SURVEYOR) == {**theirs, "replay": True}
        assert q(su, "SELECT count(*) FROM contribution_submission") == [(3,)] and q(su, "SELECT count(*) FROM contribution_original") == [(3,)]

        # WITHOUT a verified session the credential reads no submission and no designation at all
        assert q(con, "SELECT count(*) FROM contribution_submission") == [(0,)]
        assert q(con, "SELECT count(*) FROM twin_operator_designation") == [(0,)]
        # WITH one it reads that account's rows — and no other contributor's, however it asks
        own = q(con, "SELECT submission_uid::text, contributor_subject FROM contribution_submission ORDER BY submitted_at",
                (ENGINEER, "user"))
        assert own == [(mine["submission_uid"], ENGINEER), (mine2["submission_uid"], ENGINEER)]
        their_key = q(su, "SELECT submission_key FROM contribution_submission WHERE submission_uid = CAST(:u AS uuid)",
                      u=theirs["submission_uid"])[0][0]
        for sql, kw in (("SELECT count(*) FROM contribution_submission WHERE submission_uid = CAST(:u AS uuid)", {"u": theirs["submission_uid"]}),
                        ("SELECT count(*) FROM contribution_submission WHERE submission_key = :k", {"k": their_key}),
                        ("SELECT count(*) FROM contribution_submission WHERE contributor_subject = :s", {"s": SURVEYOR}),
                        ("SELECT count(*) FROM contribution_submission WHERE contributor_subject <> :s", {"s": ENGINEER}),
                        ("SELECT count(*) FROM contribution_submission s WHERE EXISTS (SELECT 1 FROM contribution_submission o "
                         "WHERE o.contributor_subject = :s)", {"s": SURVEYOR})):
            assert q(con, sql, (ENGINEER, "user"), **kw) == [(0,)], sql
        assert q(con, "SELECT count(*) FROM contribution_submission", (SURVEYOR, "user")) == [(1,)]
        # the other contributor's row cannot be reached through COPY either
        raw = con.raw_connection()
        try:
            cur = raw.cursor()
            A.establish_cursor(cur, twin_assertion(ENGINEER, "user"), A.AUD_TWIN)
            buf = io.StringIO()
            cur.copy_expert("COPY (SELECT submission_uid, contributor_subject FROM contribution_submission) TO STDOUT", buf)
            raw.rollback()
        finally:
            raw.close()
        assert SURVEYOR not in buf.getvalue() and theirs["submission_uid"] not in buf.getvalue() and buf.getvalue().count(ENGINEER) == 2
        # a verified session of an account that filed nothing — an ordinary user, a designated REVIEWER — reads nothing
        for who, role in ((USER, "user"), (REVIEWER, "staff")):
            assert q(con, "SELECT count(*) FROM contribution_submission", (who, role)) == [(0,)]
            assert q(con, "SELECT count(*) FROM twin_operator_designation", (who, role)) == [(0,)]     # not even its own review designation
        # designations: the verified account's own, for data contribution — it cannot list or probe anyone else's
        assert q(su, "SELECT count(*) FROM twin_operator_designation") == [(4,)]
        assert q(con, "SELECT subject, capability FROM twin_operator_designation", (ENGINEER, "user")) == [(ENGINEER, "data_contribution")]
        assert q(con, "SELECT twin_designation_in_force(:a, 'data_contribution'), twin_designation_in_force(:b, 'data_contribution'), "
                      "twin_designation_in_force(:c, 'identity_review')", (ENGINEER, "user"), a=ENGINEER, b=SURVEYOR, c=REVIEWER) == [
            (True, False, False)]
        assert q(worker, "SELECT twin_designation_in_force(:b, 'data_contribution'), twin_designation_in_force(:c, 'identity_review')",
                 b=SURVEYOR, c=REVIEWER) == [(True, True)]                    # (both ARE designated: the worker sees it)

        # it reads NOTHING else: every other table and every view of the schema, and every sequence, is refused —
        # with a verified session as without one
        rel = relations(su)
        assert sorted(set(rel["r"]) & set(ALLOWED)) == sorted(ALLOWED) and len(rel["r"]) > 80 and len(rel["v"]) >= 18 and len(rel["S"]) >= 10
        reads = [f'SELECT 1 FROM "{name}" LIMIT 1' for name in (*rel["r"], *rel["v"]) if name not in ALLOWED] \
            + [f'SELECT last_value FROM "{name}"' for name in rel["S"]] + [f"SELECT nextval('{name}')" for name in rel["S"]]
        for session in (None, (ENGINEER, "user")):
            assert all_refused(con, reads, DENIED, session) == len(rel["r"]) - len(ALLOWED) + len(rel["v"]) + 2 * len(rel["S"])
        # the readiness records ARE read (every runtime credential must know it is on a twin database of this release)
        assert q(con, "SELECT count(*) FROM twin_schema_migrations") == [(M.latest_version() + 1,)]
        assert q(con, "SELECT purpose FROM twin_database_identity") == [(M.PURPOSE,)]
        with con.connect() as c:
            assert schema_check.ready(c, db.model) == []

        # the original bytes: written, never read back — not directly, not through RETURNING, not its own
        refused(con, "SELECT content FROM contribution_original", DENIED, (ENGINEER, "user"))
        refused(con, "SELECT count(*) FROM contribution_original WHERE submission_uid = CAST(:u AS uuid)", DENIED, (ENGINEER, "user"),
                u=mine["submission_uid"])
        refused(con, "INSERT INTO contribution_original (submission_uid, content, sha256) VALUES (gen_random_uuid(), 'x', 'x') "
                     "RETURNING content", DENIED, (ENGINEER, "user"))
        # it cannot file in another account's name, or without a session, or as an account that is not designated
        row = ("INSERT INTO contribution_submission (submission_uid, submission_key, contributor_subject, contributor_role, "
               "authorization_evidence, purpose, dataset_key, declaration, declaration_sha256, original_filename, declared_content_type, "
               "original_sha256, original_bytes, request_id) VALUES (gen_random_uuid(), :k, :s, :r, '{}', 'p', 'd', '{}', :k, 'f.csv', "
               "'text/csv', :k, 1, 'r')")
        refused(con, row, "names another account or role", (ENGINEER, "user"), k="1" * 64, s=SURVEYOR, r="user")
        refused(con, row, "names another account or role", (ENGINEER, "user"), k="5" * 64, s=ENGINEER, r="admin")      # … or role
        refused(con, row, "no verified session", None, k="2" * 64, s=ENGINEER, r="user")
        refused(con, row, "not designated for data_contribution", (USER, "user"), k="3" * 64, s=USER, r="user")
        refused(con, row, "not designated for data_contribution", (REVIEWER, "staff"), k="4" * 64, s=REVIEWER, r="staff")   # staff is not a contributor
        with pytest.raises(S.SubmissionNotAuthorised):
            file(con, USER)
        # it cannot change or remove what is on file, record a result or an event, register anything, or designate anyone
        for sql in ("UPDATE contribution_submission SET contributor_subject = 'someone-else'", "DELETE FROM contribution_submission",
                    "TRUNCATE contribution_submission", "DELETE FROM contribution_original",
                    f"INSERT INTO contribution_result (submission_uid, status, reasons, report, validator_version) VALUES "
                    f"('{mine['submission_uid']}', 'accepted', '[]', '{{}}', 'forged')",
                    f"INSERT INTO contribution_event (submission_uid, event) VALUES ('{mine['submission_uid']}', 'accepted')",
                    "INSERT INTO twin_operator_designation (subject, capability, action, designated_by, approval_reference) "
                    "VALUES ('weespas-user-0007', 'data_contribution', 'designate', 'forged', 'forged')",
                    "DELETE FROM twin_operator_designation", "INSERT INTO dataset_generation DEFAULT VALUES"):
            refused(con, sql, DENIED, (ENGINEER, "user"))
        assert q(su, "SELECT count(*) FROM contribution_submission") == [(3,)] and q(su, "SELECT count(*) FROM twin_operator_designation") == [(4,)]
        # it cannot switch the row security off or step around it
        refused(con, "SET row_security = off; SELECT count(*) FROM contribution_submission", "query would be affected by row-level security policy")
        for sql, why in (("ALTER TABLE contribution_submission DISABLE ROW LEVEL SECURITY", "must be owner"),
                         ("DROP POLICY contribution_submission_filer ON contribution_submission", "must be owner"),
                         ("CREATE POLICY open_all ON contribution_submission USING (true)", "must be owner"),
                         ("ALTER POLICY twin_operator_designation_filer ON twin_operator_designation USING (true)", "must be owner"),
                         ("SET ROLE twin_worker", "permission denied to set role"), ("SET ROLE twin_api", "permission denied to set role"),
                         ("SET SESSION AUTHORIZATION twin_owner", DENIED),
                         ("CREATE OR REPLACE FUNCTION twin_verified_session() RETURNS jsonb LANGUAGE sql AS "
                          "$$ SELECT '{\"sub\": \"weespas-surveyor-0200\", \"rol\": \"user\", \"pur\": \"session\"}'::jsonb $$",
                          "must be owner|permission denied"),
                         ("SELECT set_config('session_replication_role', 'replica', false)", DENIED)):
            refused(con, sql, why, (ENGINEER, "user"))
        # an assertion is bound to the transaction that presented it: the next transaction of the same connection sees nothing
        with con.connect() as c:
            A.establish(c, twin_assertion(ENGINEER, "user"), A.AUD_TWIN)
            assert c.execute(text("SELECT count(*) FROM contribution_submission")).scalar() == 2
            c.commit()
            assert c.execute(text("SELECT count(*) FROM contribution_submission")).scalar() == 0
            c.rollback()

        # UNCHANGED — the two-credential boundary: the worker reads every submission and its bytes, and judges it
        assert q(worker, "SELECT count(*) FROM contribution_submission") == [(3,)]
        assert S.original(worker, theirs["submission_uid"])["verified"] is True
        assert sorted(r["status"] for r in S.process_pending(worker)) == ["rejected"] * 3      # (synthetic declarations: not a contract)
        assert q(su, "SELECT DISTINCT processed_by FROM contribution_result") == [("twin_worker",)]
        # UNCHANGED — own-submission status reads: the API's read credential, through the view, filtered on the subject
        with api.connect() as c:
            cur = c.connection.cursor()
            got = S.submission(cur, mine["submission_uid"], subject=ENGINEER)
            assert got["status"] == "rejected" and [e["event"] for e in got["events"]][0] == "submitted"
            assert S.submission(cur, theirs["submission_uid"], subject=ENGINEER) is None       # not theirs: as unknown
            assert [s["submission_uid"] for s in S.submissions(cur, subject=SURVEYOR, limit=10)] == [theirs["submission_uid"]]
            c.rollback()
        refused(api, "SELECT content FROM contribution_original", DENIED)                      # … and it reads no bytes either
        # the backup role dumps every row (BYPASSRLS; pg_dump runs with row_security = off)
        with backup.begin() as c:
            c.execute(text("SET row_security = off"))
            assert c.execute(text("SELECT count(*) FROM contribution_submission")).scalar() == 3
            assert c.execute(text("SELECT count(*) FROM twin_operator_designation")).scalar() == 4
        # the role model and both start-up checks agree with all of the above
        with su.connect() as c:
            assert P.audit(c, db.model) == []
        assert verify_credentials(api, None, con) == []
    finally:
        for e in (su, con, worker, api, backup):
            e.dispose()


# ---- drift is reported, refused and repaired ------------------------------------------------------------------------
BREAKS = {
    "ALTER TABLE contribution_submission DISABLE ROW LEVEL SECURITY": (
        "ALTER TABLE contribution_submission ENABLE ROW LEVEL SECURITY", "row-level security is not enabled on contribution_submission"),
    "ALTER TABLE twin_operator_designation DISABLE ROW LEVEL SECURITY": (
        "ALTER TABLE twin_operator_designation ENABLE ROW LEVEL SECURITY", "row-level security is not enabled on twin_operator_designation"),
    "CREATE POLICY open_all ON contribution_submission USING (true)": (
        "DROP POLICY open_all ON contribution_submission", "unexpected row-security policy open_all on contribution_submission"),
    "ALTER POLICY contribution_submission_filer ON contribution_submission USING (true)": (
        "ALTER POLICY contribution_submission_filer ON contribution_submission "
        "USING (contributor_subject = (public.twin_verified_session() ->> 'sub'))",
        "row-security policy contribution_submission_filer on contribution_submission is not bound to the verified session"),
    "ALTER POLICY twin_operator_designation_filer ON twin_operator_designation USING (capability = 'data_contribution')": (
        "ALTER POLICY twin_operator_designation_filer ON twin_operator_designation "
        "USING (capability = 'data_contribution' AND subject = (public.twin_verified_session() ->> 'sub'))",
        "row-security policy twin_operator_designation_filer on twin_operator_designation is not bound to the verified session"),
    "ALTER POLICY contribution_submission_readers ON contribution_submission TO twin_api, twin_reviewer, twin_contributor": (
        "ALTER POLICY contribution_submission_readers ON contribution_submission TO twin_api, twin_reviewer",
        "row-security policy contribution_submission_readers on contribution_submission applies to"),
    "DROP POLICY contribution_submission_registrar ON contribution_submission": (
        "CREATE POLICY contribution_submission_registrar ON contribution_submission FOR ALL TO twin_worker USING (true) WITH CHECK (true)",
        "row-security policy contribution_submission_registrar on contribution_submission is missing"),
}


def test_a_twin_database_without_the_contribution_row_security_is_not_ready(twin):
    db = twin
    su = db.superuser()
    engines = {r: db.engine(r) for r in ("twin_api", "twin_reviewer", "twin_contributor", "twin_worker")}
    try:
        file(engines["twin_contributor"], ENGINEER)
        file(engines["twin_contributor"], SURVEYOR)
        for name, eng in engines.items():
            with eng.connect() as c:
                assert schema_check.ready(c, db.model) == [], name
        for brk, (fix, finding) in BREAKS.items():
            with su.begin() as c:
                c.execute(text(brk))
            try:
                for name, eng in engines.items():                    # every runtime credential refuses to start on it
                    with eng.connect() as c:
                        found = schema_check.ready(c, db.model)
                    assert [f for f in found if f.startswith(finding)] and len(found) == 1, (brk, name, found)
                if brk.startswith("ALTER TABLE contribution_submission DISABLE"):
                    # why it matters: the credential reads every contributor's submission — and the API says so too
                    assert q(engines["twin_contributor"], "SELECT count(*) FROM contribution_submission") == [(2,)]
                    assert any("contribution_submission has no row-level security" in p
                               for p in verify_credentials(engines["twin_api"], None, engines["twin_contributor"]))
            finally:
                with su.begin() as c:
                    c.execute(text(fix))
        for name, eng in engines.items():
            with eng.connect() as c:
                assert schema_check.ready(c, db.model) == [], name
        assert q(engines["twin_contributor"], "SELECT count(*) FROM contribution_submission") == [(0,)]
    finally:
        for e in (su, *engines.values()):
            e.dispose()


DRIFT = {
    # a hand-made grant → (what the role-model audit says, what the API's start-up check says)
    "GRANT SELECT ON asset TO twin_contributor": ("twin_contributor has SELECT on asset", "may read 1 relation(s) it does not need"),
    "GRANT SELECT ON contribution_result TO twin_contributor": ("twin_contributor has SELECT on contribution_result",
                                                              "may read 1 relation(s) it does not need"),
    "GRANT SELECT ON v_contribution_submission TO twin_contributor": (
        "twin_contributor holds a privilege on view v_contribution_submission", "may read 1 relation(s) it does not need"),
    "GRANT SELECT (wsp_id) ON asset TO twin_contributor": ("twin_contributor holds a column-level privilege on asset",
                                                         "may read 1 relation(s) it does not need"),
    "GRANT SELECT ON SEQUENCE contribution_event_event_seq_seq TO twin_contributor": (
        "twin_contributor holds a privilege on sequence contribution_event_event_seq_seq", "may read the state of 1 sequence(s)"),
    "ALTER DEFAULT PRIVILEGES FOR ROLE twin_owner IN SCHEMA public GRANT SELECT ON TABLES TO twin_contributor": (
        "default privileges grant SELECT on new tables to twin_contributor", None),
    "REVOKE SELECT ON contribution_submission FROM twin_contributor": (
        "twin_contributor lacks SELECT on contribution_submission", "cannot read contribution_submission"),
    "GRANT SELECT ON contribution_original TO twin_contributor": ("twin_contributor has SELECT on contribution_original",
                                                                "may read the original bytes of contributed files"),
    "GRANT UPDATE ON contribution_submission TO twin_contributor": ("twin_contributor has UPDATE on contribution_submission",
                                                                  "holds write privileges it must not have"),
}


def test_a_contribution_credential_that_reads_more_or_less_is_reported_refused_and_repaired(twin):
    db = twin
    su, con, api = db.superuser(), db.engine("twin_contributor"), db.api()
    try:
        with su.connect() as c:
            assert P.audit(c, db.model) == []
        assert verify_credentials(api, None, con) == []
        for grant, (finding, problem) in DRIFT.items():
            with su.begin() as c:
                c.execute(text(grant))
                found = P.audit(c, db.model)
                assert any(f.startswith(finding) for f in found), (grant, found)
            if problem:
                problems = verify_credentials(api, None, con)
                assert any(problem in p and "TWIN_CONTRIBUTION_DATABASE_URL" in p for p in problems), (grant, problems)
            with su.begin() as c:
                P.apply_grants(c, db.model)                                  # … and the role model repairs it
                assert P.audit(c, db.model) == [], grant
            assert verify_credentials(api, None, con) == [], grant
        # a table a FUTURE migration creates is not readable by the credential until the role model says so — while the
        # read credential reads it at once (default privileges)
        owner = db.migration_engine()
        try:
            with owner.begin() as c:
                c.execute(text("CREATE TABLE future_table_of_a_later_migration (x int)"))
            assert q(api, "SELECT count(*) FROM future_table_of_a_later_migration") == [(0,)]
            refused(con, "SELECT count(*) FROM future_table_of_a_later_migration", DENIED)
        finally:
            with owner.begin() as c:
                c.execute(text("DROP TABLE future_table_of_a_later_migration"))
            owner.dispose()
        # the read credential and the reviewer credential are not accepted as the contribution credential, nor the reverse
        review = db.engine("twin_reviewer")
        try:
            assert any("TWIN_CONTRIBUTION_DATABASE_URL" in p for p in verify_credentials(api, None, api))
            assert any("TWIN_CONTRIBUTION_DATABASE_URL" in p and "may read" in p for p in verify_credentials(api, None, review))
            assert any("TWIN_REVIEW_DATABASE_URL" in p for p in verify_credentials(api, con, None))
        finally:
            review.dispose()
    finally:
        for e in (su, con, api):
            e.dispose()


def test_the_role_model_field_is_generic_and_fails_closed():
    """RoleModel.submitter_reads: only a submitter can be narrowed; a prefixed model carries the allow-list; a table of
    restricted_read stays unreadable even if a model listed it."""
    m = P.TWIN
    assert m.narrow_submitters == ("twin_contributor",) and m.submitter_read_tables("twin_contributor") == P.TWIN_CONTRIBUTOR_READS
    assert m.submitter_read_tables("twin_reviewer") is None and m.submitter_read_tables("twin_api") is None
    assert not set(P.TWIN_CONTRIBUTOR_READS) & set(m.restricted_read)
    assert set(P.TWIN_CONTRIBUTION_ROW_SECURITY) == {"contribution_submission", "twin_operator_designation"} < set(P.TWIN_CONTRIBUTOR_READS)
    p = m.with_prefix("t1_")
    assert p.submitter_reads == (("t1_twin_contributor", P.TWIN_CONTRIBUTOR_READS),) and p.narrow_submitters == ("t1_twin_contributor",)
    with pytest.raises(ValueError, match="not a submitter role"):
        dataclasses.replace(m, submitter_reads=(("twin_api", ("asset",)),))
    for other in (P.WEESPAS, P.COMMERCE):                                   # no other service's model changed
        assert other.submitter_reads == () and other.narrow_submitters == ()


# ---- upgrade ---------------------------------------------------------------------------------------------------------
def test_a_version_21_database_upgrades_additively_to_the_privileges_of_a_fresh_install(new_twin):
    """Schema version 21 with the PREVIOUS release's grants (the role model without the read allow-list — what
    85389df provisioned): the contribution credential reads every contributor's submission, every designation and the
    registry. After 0022 and the role model of this release it reads its own rows only; every row is kept; the schema,
    the policies and every role's privileges are those of a fresh install; a second run applies nothing."""
    db = new_twin(target=21)
    # the role model of the PREVIOUS release: no read allow-list — and none of the tables a migration after 21 adds
    # (twin 0023, M8: flood_product, an append-only table with its guard; twin 0024, M8 closure: the flood validation
    # approvals and evidence, and the guard 0024 adds to coverage_record — a table that exists at version 21), which a
    # version-21 database does not have
    later = frozenset(t for v, tables in schema_check.TABLES_BY_VERSION.items() if v > 21 for t in tables)
    previous = dataclasses.replace(db.model, submitter_reads=(),
                                   # twin 0026 (M10): its two restricted-read tables do not exist at version 21 either
                                   restricted_read=tuple(t for t in db.model.restricted_read if t not in later),
                                   append_only=tuple(t for t in db.model.append_only if t not in later),
                                   # twin 0024: flood_validation_approval is migration-only as well as append-only
                                   migration_only=tuple(t for t in db.model.migration_only if t not in later),
                                   guards=tuple(g for g in db.model.guards if g.table not in later
                                                and g.function not in ("twin_flood_coverage_validated_check",
                                                                       # twin 0025, M9: the guard on coverage_record
                                                                       "twin_landslide_coverage_never_validated",
                                                                       # twin 0026, M10: the guards on coverage_record
                                                                       # and on asset (tables that exist at version 21)
                                                                       "twin_infrastructure_coverage_check",
                                                                       "twin_asset_infrastructure_required")))
    su, con, api, worker = db.superuser(), db.engine("twin_contributor"), db.api(), db.worker()
    try:
        with su.begin() as c:
            P.apply_grants(c, previous)                                       # the grants of the previous release
            assert P.audit(c, previous) == []
        with con.connect() as c:
            assert M.applied(c).keys() == set(range(0, 22))
        mine, theirs = file(con, ENGINEER), file(con, SURVEYOR)
        assert S.process(worker, mine["submission_uid"])["status"] == "rejected"          # one judged, one still pending
        # THE RESIDUAL, reproduced on version 21: no session at all, and it reads everyone's rows and the registry
        assert q(con, "SELECT count(*) FROM contribution_submission") == [(2,)]
        assert q(con, "SELECT count(*) FROM twin_operator_designation") == [(4,)]
        assert q(con, "SELECT count(*) FROM contribution_result") == [(1,)]
        for t in ("asset", "match_label", "observation", "adjudication_request", "v_contribution_submission", "identity_policy"):
            assert q(con, f"SELECT count(*) FROM {t}")[0][0] >= 0, t                      # readable
        assert q(con, "SELECT last_value FROM contribution_event_event_seq_seq")[0][0] >= 1
        tables = ("contribution_submission", "contribution_original", "contribution_result", "contribution_event",
                  "twin_operator_designation")
        digest = {t: q(su, f"SELECT count(*), md5(string_agg(md5(x::text), '' ORDER BY md5(x::text))) FROM {t} x") for t in tables}
        before = catalog_lines(su)

        # the MIGRATION ALONE (before the role model re-applies its grants) already closes it
        eng = db.migration_engine()
        try:
            # (23 — M8 flood screening — and 24 — M8 closure: formal flood validation — are later migrations applied by
            # the same run; they add flood tables, one reference row and a guard on flood coverage records, and touch
            # nothing of the contribution path; 25 — M9 landslide screening — likewise: one register, one reference row
            # and a guard on landslide coverage records)
            # (26 — M10 infrastructure — likewise: its own tables, one synthetic reference row, guards on asset and on
            # infrastructure coverage records; nothing of the contribution path)
            assert M.apply(eng.begin, db.model, database=db.name, log=lambda *_: None) == [22, 23, 24, 25, 26, 27]
        finally:
            eng.dispose()
        assert q(con, "SELECT count(*) FROM contribution_submission") == [(0,)]
        assert q(con, "SELECT count(*) FROM twin_operator_designation") == [(0,)]
        for t in ("asset", "match_label", "contribution_result", "v_contribution_submission", "identity_policy"):
            refused(con, f"SELECT count(*) FROM {t}", DENIED)
        refused(con, "SELECT last_value FROM contribution_event_event_seq_seq", DENIED)
        assert db.migrate() == []                                             # nothing is applied twice; grants re-applied
        assert db.migrate() == []

        # additive: every row as it was; nothing of the catalogue removed or replaced (0022 adds policies and switches)
        assert {t: q(su, f"SELECT count(*), md5(string_agg(md5(x::text), '' ORDER BY md5(x::text))) FROM {t} x") for t in tables} == digest
        after = catalog_lines(su)
        gone = {x for x in before - after if not x.startswith("acl ")}
        assert gone == set(), gone
        # … and it ends in the schema, the policies and the privileges of a fresh install
        fresh = new_twin()
        fresh_su = fresh.superuser()
        try:
            assert catalog_lines(su) == catalog_lines(fresh_su)
            assert privilege_lines(su) == privilege_lines(fresh_su)
            with fresh_su.connect() as c:
                assert P.audit(c, fresh.model) == [] and schema_check.findings(c, fresh.model) == []
        finally:
            fresh_su.dispose()
        with su.connect() as c:
            assert P.audit(c, db.model) == [] and schema_check.findings(c, db.model) == []
        for eng_ in (con, api, worker):
            with eng_.connect() as c:
                assert schema_check.ready(c, db.model) == []
        assert verify_credentials(api, None, con) == []

        # what was filed before the upgrade is still the contributor's own — replayed, read back by its owner only,
        # and the pending one is judged by the worker as before
        assert file(con, ENGINEER) == {**mine, "replay": True} and file(con, SURVEYOR) == {**theirs, "replay": True}
        assert q(con, "SELECT submission_uid::text FROM contribution_submission", (SURVEYOR, "user")) == [(theirs["submission_uid"],)]
        assert [r["submission_uid"] for r in S.process_pending(worker)] == [theirs["submission_uid"]]
        new = file(con, ENGINEER, b"record_id\nSYN-9\n", dataset_key="synthetic-after-upgrade")
        assert new["replay"] is False and q(su, "SELECT count(*) FROM contribution_submission") == [(3,)]
    finally:
        for e in (su, con, api, worker):
            e.dispose()


def test_psycopg2_reports_the_refusals_as_insufficient_privilege(twin):
    """The API maps SQLSTATE 42501 to 403 (service.SubmissionNotAuthorised): a read the credential may not make and a
    row the policy refuses are that class — never a 500."""
    con = twin.engine("twin_contributor")
    try:
        raw = con.raw_connection()
        try:
            cur = raw.cursor()
            with pytest.raises(psycopg2.Error) as exc:
                cur.execute("SELECT 1 FROM contribution_result")
            assert exc.value.pgcode == "42501"
            raw.rollback()
        finally:
            raw.close()
    finally:
        con.dispose()
