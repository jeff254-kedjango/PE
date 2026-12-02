-- twin 0014 — corrects the status columns of the three reference namespaces that 0013 added to data_source.
-- Forward-only; 0001–0013 and their checksums are untouched (0013 is applied in existing databases).
--
-- 0013 wrote, for `weespas.property`, `commerce.shop` and `insar.building_id`:
--     licence_verified = true, internal_use = 'authorized_internal_engineering'
-- Both statements say more than anyone decided. The rule of this catalogue (0004, 0006; ADR-0008) is that
-- `licence_verified` stays FALSE for every source until a legal review is completed, and that `internal_use` is
-- 'authorized_internal_engineering' only where an owner authorisation of a data source is on record (the M3 sources,
-- 0005; the rainfall providers, 0011). These three rows are identifier namespaces of the platform's own applications:
-- they carry no third-party licence ("NOT APPLICABLE" stays in `licence`), no legal review was made, and no
-- authorisation of a data source exists for them. They therefore keep the catalogue's defaults.
-- Found by twin/tests/test_ingest_m3.py ("nothing outside M3 is touched by the M3 authorisation") on the first run of
-- the twin suite with 0013 (2026-12-02).
--
-- Nothing else changes: the rows stay, `distribution_clearance` ('restricted' for listing references,
-- 'not_applicable' for the other two) and `legal_review` ('pending') are as 0013 wrote them, no reference
-- (asset_xref) is touched, and the trigger and the index of 0013 are unchanged.

UPDATE data_source
   SET licence_verified = false,
       internal_use = 'not_authorized'
 WHERE source_id IN ('weespas.property', 'commerce.shop', 'insar.building_id');
