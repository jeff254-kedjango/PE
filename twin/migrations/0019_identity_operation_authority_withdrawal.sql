-- twin 0019 — how an authority for a destructive identity operation is WITHDRAWN (M7 engineering hardening, 2026-12-05).
-- Forward-only; 0001–0018 and their checksums are untouched. One function of 0017 is re-defined (CREATE OR REPLACE;
-- same name, arguments and result): twin_identity_operation_authorised(text, text). No table, column, row, grant or
-- trigger changes. NO AUTHORITY IS INSTALLED — OD-6 / OD-16 stay open and both operations stay refused.
--
-- The defect (reproduced on f5f7030 by twin/tests/test_identity_destructive_authority.py
-- ::test_a_withdrawal_is_a_new_version_and_ends_an_authority_that_had_no_end and ::test_a_withdrawn_authority_…):
-- identity_operation_authority is append-only for every credential, the migration credential included, so an authority
-- cannot be withdrawn by UPDATE. 0017 asked whether ANY row was in force. Once a row without `withdrawn_at` existed, no
-- later row could end it: an authority, once granted, could only be revoked by disabling a guard.
--
-- The rule now: per operation and scope, the LATEST version that has started (effective_from <= now(), database time)
-- decides, and it authorises only while it is not withdrawn. So
--   * a withdrawal is a new version whose period is already over (withdrawn_at <= now()) — it ends what came before;
--   * a version dated in the future changes nothing until its effective_from;
--   * a later grant re-authorises; every version stays on record;
--   * a version never authorises another operation or another scope (unchanged).
CREATE OR REPLACE FUNCTION twin_identity_operation_authorised(p_operation text, p_scope text) RETURNS boolean
LANGUAGE sql STABLE AS $$
    SELECT coalesce((SELECT a.withdrawn_at IS NULL OR a.withdrawn_at > now()
                       FROM identity_operation_authority a
                      WHERE a.operation = p_operation AND a.scope = p_scope AND a.effective_from <= now()
                      ORDER BY a.authority_version DESC
                      LIMIT 1), false)
$$;

COMMENT ON FUNCTION twin_identity_operation_authorised(text, text) IS
    'OD-6 / OD-16: the latest started version of identity_operation_authority for the operation and scope decides; it '
    'authorises while not withdrawn. Withdrawal = a new version whose withdrawn_at has passed (the table is append-only).';
