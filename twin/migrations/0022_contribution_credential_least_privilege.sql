-- twin 0022 — the contribution credential reads the rows its verified session filed, and nothing else (M7 least
-- privilege, 2026-12-06). Forward-only; 0001–0021 and their checksums are untouched. No table, column, view, function
-- or row of an earlier migration is removed or rewritten; nothing is installed (no submission, no designation).
--
-- The residual this closes (16-m7-csv-data-contribution.md §12, recorded with 0016): twin_contributor — the credential
-- with which the twin API FILES a contributed CSV — read like the API's read credential: every table of the twin but
-- the three restricted-read ones, every view, every sequence's state. Measured on 85389df: SELECT on 83 of 86 tables,
-- 18 of 18 views, 10 of 10 sequences, and SELECT by default on whatever a future migration creates. It needs none of
-- that. A process holding it could read every contributor's declaration and authorisation evidence, every Owner
-- designation, and the registry.
--
-- Two halves, one rule:
--   * the ROLE MODEL (ops/db/privileges.py: RoleModel.submitter_reads, TWIN_CONTRIBUTOR_READS; applied by apply_grants
--     after this migration, audited by audit()) takes away every SELECT the credential does not need. What stays is
--     what its one transaction reads:
--         twin_database_identity, twin_schema_migrations   the readiness gate of every runtime credential
--                                                          (twin/schema_check.py): is this a twin database, of this
--                                                          release;
--         contribution_submission                          the idempotent replay lookup (the submission of the same
--                                                          contributor, declaration and bytes that is already on
--                                                          file), INSERT … RETURNING, and 0016's trigger that checks
--                                                          the bytes against the submission they belong to;
--         twin_operator_designation                        0021's trigger: the verified account must be a designated
--                                                          data contributor.
--   * THIS MIGRATION makes those last two readable by ROW: twin_contributor sees a submission only when the
--     database-verified session of the transaction (twin_verified_session(), 0021 — the Weespas session authority's
--     assertion, never a column value or an argument) is the contributor who filed it, and a designation only when it
--     is that account's own designation for data contribution. Without a verified session it sees no row at all.
--
-- What does not change:
--   * the two-credential boundary: twin_contributor files (INSERT on contribution_submission and
--     contribution_original, as before); twin_worker validates and registers. The worker reads and writes as before
--     (policy `…_registrar`);
--   * 0021's verified-filer trigger (trg_contribution_submission_verified_contributor): it fires BEFORE the row is
--     checked against the policy below, so its refusals — no verified session, another account, not designated — are
--     the answers a caller gets, as before. The policy's WITH CHECK states the same binding a second time;
--   * the API's read credential (twin_api) and the reviewer credential (twin_reviewer) read these two tables as they
--     did (policy `…_readers`): a contributor's own-submission reads go through twin_api and v_contribution_submission,
--     filtered by the API on the authenticated subject. twin_api presents no database assertion (it is not a presenter
--     of the twin-session profile), so the database cannot bind those reads to a verified subject without a change to
--     that profile and row security on four more tables: recorded as a residual in 16 §12, not attempted here;
--   * the original bytes stay unreadable for every credential of the API (RoleModel.restricted_read);
--   * the migration credential (the tables' owner: fixtures, reviewed corrections) and the owner's views are not bound
--     — row security is ENABLED, not FORCED: no restricted credential holds any view. The backup role has BYPASSRLS: a
--     dump is complete.
--
-- Run as <prefix>twin_owner.

DO $check$
BEGIN
    IF right(current_user, length('twin_owner')) <> 'twin_owner' THEN
        RAISE EXCEPTION 'twin 0022: run as the twin owner role (SET ROLE <prefix>twin_owner), not as %', current_user;
    END IF;
    IF to_regprocedure('public.twin_verified_session()') IS NULL THEN
        RAISE EXCEPTION 'twin 0022: twin_verified_session() (twin 0021) is missing';
    END IF;
END
$check$;

DO $policies$
DECLARE
    prefix      text := left(current_user, length(current_user) - length('twin_owner'));
    contributor text := prefix || 'twin_contributor';
    worker      text := prefix || 'twin_worker';
    api         text := prefix || 'twin_api';
    reviewer    text := prefix || 'twin_reviewer';
    missing     text;
BEGIN
    SELECT string_agg(r, ', ') INTO missing
      FROM unnest(ARRAY[contributor, worker, api, reviewer]) AS r
     WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r);
    IF missing IS NOT NULL THEN
        RAISE EXCEPTION 'twin 0022: role(s) % do not exist — provision the role model first (python -m PE.ops.db provision --service twin)', missing;
    END IF;

    -- ---- 1. a submission is read by the contributor who filed it ---------------------------------------------------
    -- (FOR ALL: the same binding for the row the credential inserts; it holds no UPDATE / DELETE to use it for.)
    EXECUTE format($p$CREATE POLICY contribution_submission_filer ON public.contribution_submission
                          AS PERMISSIVE FOR ALL TO %I
                          USING (contributor_subject = (public.twin_verified_session() ->> 'sub'))
                          WITH CHECK (contributor_subject = (public.twin_verified_session() ->> 'sub'))$p$, contributor);
    EXECUTE format('CREATE POLICY contribution_submission_registrar ON public.contribution_submission '
                   'AS PERMISSIVE FOR ALL TO %I USING (true) WITH CHECK (true)', worker);
    EXECUTE format('CREATE POLICY contribution_submission_readers ON public.contribution_submission '
                   'AS PERMISSIVE FOR SELECT TO %I, %I USING (true)', api, reviewer);
    ALTER TABLE public.contribution_submission ENABLE ROW LEVEL SECURITY;

    -- ---- 2. a designation is read by the account it designates, for the capability this credential files under -------
    EXECUTE format($p$CREATE POLICY twin_operator_designation_filer ON public.twin_operator_designation
                          AS PERMISSIVE FOR SELECT TO %I
                          USING (capability = 'data_contribution'
                                 AND subject = (public.twin_verified_session() ->> 'sub'))$p$, contributor);
    EXECUTE format('CREATE POLICY twin_operator_designation_readers ON public.twin_operator_designation '
                   'AS PERMISSIVE FOR SELECT TO %I, %I, %I USING (true)', api, reviewer, worker);
    ALTER TABLE public.twin_operator_designation ENABLE ROW LEVEL SECURITY;

    -- ---- 3. what the credential held and does not need (the role model re-applies and audits this after every
    --         migration; stated here too, so that the migration alone leaves no window on an upgraded database) ------
    EXECUTE format('REVOKE SELECT ON ALL TABLES IN SCHEMA public FROM %I', contributor);
    EXECUTE format('REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM %I', contributor);
    EXECUTE format('ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON TABLES FROM %I', contributor);
    EXECUTE format('ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON SEQUENCES FROM %I', contributor);
    EXECUTE format('GRANT SELECT ON public.twin_database_identity, public.twin_schema_migrations, '
                   'public.contribution_submission, public.twin_operator_designation TO %I', contributor);
END
$policies$;

COMMENT ON POLICY contribution_submission_filer ON contribution_submission IS
    'twin 0022: the contribution credential reads and files only rows of the database-verified session subject.';
COMMENT ON POLICY twin_operator_designation_filer ON twin_operator_designation IS
    'twin 0022: the contribution credential reads only the verified account''s own data_contribution designation.';
