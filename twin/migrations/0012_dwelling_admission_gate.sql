-- twin 0012 — dwelling privacy: the admission gate moves into the database (privacy requirement PRIV-DWL-02 of
-- docs/privacy/privacy-traceability.md; owner decisions OD-12 and D-6 are OPEN). Forward-only; 0001–0011 and their
-- checksums are untouched. No table, column, index, view or row is added, removed or rewritten; no grant is issued;
-- no row-security policy is created.
--
-- What it does. Until now only the application refused a real dwelling record (twin/identity/hierarchy.py
-- register_unit): a holder of the twin_worker credential could insert one with plain SQL. From this migration the
-- DATABASE refuses every dwelling asset that does not rest on simulation, whoever the caller is and whatever the
-- application passes. Simulated dwellings (every fixture of this repository) are registered exactly as before.
--
-- What it does NOT do. It decides nothing about who may READ a dwelling row: twin_api, twin_reviewer and
-- twin_worker still hold table-level SELECT, and that gap is owner decision OD-12 (recommended: row-level security).
-- It is the safe default of both registers ("no real dwelling data") enforced at the level the privacy policy
-- requires, not an access policy.
--
-- How it ends. The migration that implements the owner's OD-12 decision (database-level read restriction, tested
-- independently) and follows the approved DPIA (D-6) replaces or drops this trigger. A runtime credential cannot:
-- only the table owner can disable or drop a trigger, and no login role is a member of the owner
-- (ops/db/privileges.py; twin/tests/test_database_privilege_boundary.py).
--
-- asset.kind and asset.origin_class cannot be changed after the insert (trg_asset_guard, 0002: an UPDATE touches
-- status and valid_to only), and a dwelling registration or relation names an asset of kind 'dwelling' (0009), so
-- the INSERT on asset is the one door.

CREATE FUNCTION twin_real_dwelling_gate() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'twin privacy: a real dwelling record is not admitted — the database-level access restriction (owner decision OD-12) and the DPIA (D-6) are not decided; only simulated dwelling records are accepted'
        USING ERRCODE = 'insufficient_privilege';
END $$;

CREATE TRIGGER trg_asset_real_dwelling_gate BEFORE INSERT ON asset
    FOR EACH ROW WHEN (NEW.kind = 'dwelling' AND NEW.origin_class <> 'simulated')
    EXECUTE FUNCTION twin_real_dwelling_gate();
