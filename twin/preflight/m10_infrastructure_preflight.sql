-- M10 infrastructure PRE-FLIGHT (and post-upgrade check) for the twin database — READ-ONLY.
-- docs/insar-city-digital-twin/23-m10-critical-infrastructure.md §10 (runbook). Run with the migration credential
-- (SET ROLE twin_owner is NOT needed: nothing is written), e.g.
--     psql "$TWIN_MIGRATION_DATABASE_URL" -v ON_ERROR_STOP=1 -f twin/preflight/m10_infrastructure_preflight.sql
-- Every statement runs inside ONE read-only transaction that is rolled back: the script cannot change the database
-- (PostgreSQL refuses any write in a READ ONLY transaction). It works on a version-25 database (before 0026 / 0027)
-- and on a version-27 database (after): tables that do not exist yet are reported as NULL, never queried.
BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY;
-- the migration credential acts as the owner (its only membership; NOINHERIT): row security shows the owner every row,
-- and the owner may call pe_auth.key_status. A role prefix of a test cluster is NOT applied here.
SET LOCAL ROLE twin_owner;

-- 1. schema version and the checksum of every applied migration (compare with docs/…/23 §10: 0026, 0027 expected)
SELECT version, name, sha256, applied_at FROM twin_schema_migrations ORDER BY version;

-- 2. assets of an infrastructure kind that exist BEFORE the upgrade (expected: no row). Such an asset has no class;
--    after 0026 it is kept but hidden from every credential but the registrar — decide what it is before upgrading.
SELECT kind, origin_class::text, status, count(*) AS assets
  FROM asset WHERE kind IN ('road_segment', 'bridge', 'dam_reservoir', 'utility_asset', 'facility')
 GROUP BY 1, 2, 3 ORDER BY 1, 2, 3;

-- 3. infrastructure sources registered in data_source (expected before: none; after 0027: exactly the three SIMULATED
--    m10.synthetic_* rows — no real source)
SELECT source_id, origin_class::text, licence_verified, internal_use
  FROM data_source
 WHERE source_id LIKE 'm10.%' OR catalogue_ref LIKE 'DS-INF%' OR catalogue_ref LIKE '%DS-FLD-011%' OR catalogue_ref LIKE '%DS-FLD-012%'
 ORDER BY 1;

-- 4. rows in the M10 tables (NULL = the table does not exist at this version). STOP condition of 0027: any row in a
--    0026 table (0027 refuses to run; review first).
SELECT t AS m10_table,
       CASE WHEN to_regclass('public.' || t) IS NULL THEN NULL
            ELSE (xpath('/row/n/text()', query_to_xml(format('SELECT count(*) AS n FROM public.%I', t), false, true, '')))[1]::text::bigint
       END AS rows_now
  FROM unnest(ARRAY['infrastructure_dataset', 'infrastructure_asset', 'infrastructure_public_generalised',
                    'infrastructure_access_grant', 'infrastructure_read_request', 'twin_owner_decision',
                    'infrastructure_disclosure_policy', 'infrastructure_component', 'infrastructure_observation']) AS t
 ORDER BY 1;

-- 5. identity integrity counts to compare BEFORE and AFTER the upgrade (must be equal: 0026 / 0027 add no identity)
SELECT (SELECT count(*) FROM asset) AS assets, (SELECT count(*) FROM wsp_identity_ledger) AS ledger_entries,
       (SELECT count(*) FROM asset_geometry_version) AS geometry_versions, (SELECT count(*) FROM asset_xref) AS xrefs,
       (SELECT count(*) FROM coverage_record WHERE layer LIKE 'infrastructure\_%') AS infrastructure_coverage_records,
       (SELECT md5(string_agg(wsp_id || ':' || asset_uid::text || ':' || kind, ',' ORDER BY wsp_id)) FROM asset) AS identity_digest;

-- 6. the database assertion verifier and the Project-Owner keys (expected in production: verifier present, NO
--    pe-project-owner key — every Owner decision is then unverifiable and every C4 path stays closed)
SELECT to_regprocedure('pe_auth.claims(text)') IS NOT NULL AS verifier_claims,
       to_regprocedure('pe_auth.key_status(text)') IS NOT NULL AS verifier_key_status;
SELECT kid, issuer, purposes, in_force FROM pe_auth.key_status('pe-db:twin') WHERE issuer = 'pe-project-owner' ORDER BY kid;

-- 7. one line: what the operator must do (nested CASE: a table that does not exist is never queried)
SELECT CASE
         WHEN (SELECT max(version) FROM twin_schema_migrations) NOT IN (25, 26, 27) THEN 'STOP: unexpected schema version'
         WHEN to_regclass('public.infrastructure_dataset') IS NULL THEN
              CASE WHEN EXISTS (SELECT 1 FROM asset WHERE kind IN ('road_segment', 'bridge', 'dam_reservoir', 'utility_asset', 'facility'))
                   THEN 'REVIEW: unclassified infrastructure-kind assets exist; they will be hidden (kept) after 0026'
                   ELSE 'OK: version 25, ready for 0026 + 0027' END
         WHEN to_regclass('public.twin_owner_decision') IS NULL THEN
              CASE WHEN (xpath('/row/n/text()', query_to_xml('SELECT (SELECT count(*) FROM public.infrastructure_dataset) + (SELECT count(*) FROM public.infrastructure_asset) + (SELECT count(*) FROM public.infrastructure_public_generalised) + (SELECT count(*) FROM public.infrastructure_access_grant) + (SELECT count(*) FROM public.infrastructure_read_request) AS n', false, true, '')))[1]::text::bigint > 0
                   THEN 'STOP: 0026 tables hold rows; 0027 will refuse — review them'
                   ELSE 'OK: version 26, ready for 0027' END
         ELSE 'OK: 0027 applied' END AS preflight_verdict;

ROLLBACK;
