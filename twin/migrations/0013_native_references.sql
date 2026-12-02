-- twin 0013 — native application references (M5.2 Workstream 2): Weespas listings, Commerce shops and InSAR building
-- records are tied to the permanent building identity through asset_xref — the contract of 12 §11 and ADR-0003
-- ("External IDs stored only in asset_xref"). Forward-only; 0001–0012 and their checksums are untouched. No table,
-- column, view or row of an earlier migration is removed or rewritten; no grant is issued.
--
-- 1. Three data sources (reference data: written here, by the migration owner, never by a runtime credential). Each
--    is an IDENTIFIER NAMESPACE of an application of this platform, not a dataset:
--      weespas.property    properties.id of the Weespas backend (a listing)
--      commerce.shop       shops.id of the Commerce backend (a shop / business location)
--      insar.building_id   the InSAR producer's subject key insar:<aoi>:building:<n> — the value observation.subject_ref
--                          already carries. The building number is an AOI-scoped row index of ONE dataset generation
--                          (04 §1), so such a reference always names its generation in source_version.
--    A native identifier is a REFERENCE to a building. It is never a permanent identity, and registering one creates,
--    changes, merges or retires no asset.
-- 2. One OPEN reference per native identifier: a listing, a shop or an InSAR building record refers to at most one
--    building at a time (history stays in the closed rows). Many identifiers may refer to the same building — several
--    shops and listings in one building is the normal case. A retried registration therefore cannot create a duplicate.
-- 3. A native reference names an ACTIVE BUILDING — never a dwelling (restricted: OD-12 / D-6), never a parcel or a
--    part, never an identity that has ended. Enforced here for every caller, not only by twin/identity/references.py.

INSERT INTO data_source (source_id, name, origin_class, provider, catalogue_ref, licence, licence_verified,
                         permitted_use, notes, internal_use, distribution_clearance, legal_review) VALUES
 ('weespas.property', 'Weespas listing identifier (properties.id)', 'external_reference', 'Weespas (this platform)',
  'NOT APPLICABLE', 'NOT APPLICABLE — an identifier issued by this platform, not a dataset', true,
  'identity cross-reference only',
  'RESTRICTED reference: which building a listing is in is private by default (privacy policy PRIV-DEF-02) — shown to '
  'identity reviewers only; the listing''s own access rules are enforced by Weespas',
  'authorized_internal_engineering', 'restricted', 'pending'),
 ('commerce.shop', 'Commerce shop identifier (shops.id)', 'external_reference', 'Commerce (this platform)',
  'NOT APPLICABLE', 'NOT APPLICABLE — an identifier issued by this platform, not a dataset', true,
  'identity cross-reference only',
  'a shop is a business in a building, not a building: several shops may refer to one building',
  'authorized_internal_engineering', 'not_applicable', 'pending'),
 ('insar.building_id', 'InSAR building record key (insar:<aoi>:building:<n>) of one dataset generation',
  'external_reference', 'InSAR (this platform)', 'NOT APPLICABLE',
  'NOT APPLICABLE — an identifier issued by this platform, not a dataset', true, 'identity cross-reference only',
  'AOI- and generation-scoped: source_version is the dataset generation id; an observation is not an identity',
  'authorized_internal_engineering', 'not_applicable', 'pending');

CREATE UNIQUE INDEX ux_asset_xref_open_native_reference ON asset_xref (source_id, external_id)
    WHERE valid_to IS NULL AND source_id IN ('weespas.property', 'commerce.shop', 'insar.building_id');

CREATE FUNCTION twin_asset_xref_native_reference_check() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    a asset%ROWTYPE;
BEGIN
    IF NEW.source_id NOT IN ('weespas.property', 'commerce.shop', 'insar.building_id') THEN
        RETURN NEW;
    END IF;
    IF NEW.external_id LIKE 'srk1:%' OR NEW.external_id !~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}$' THEN
        RAISE EXCEPTION 'twin references: % is not a native identifier of %', left(NEW.external_id, 60), NEW.source_id
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.source_id = 'insar.building_id'
       AND (NEW.external_id !~ '^insar:[a-z0-9_]+:building:[0-9]+$' OR NEW.source_version = 'UNKNOWN') THEN
        RAISE EXCEPTION 'twin references: an InSAR building reference is insar:<aoi>:building:<n> and names its dataset generation'
            USING ERRCODE = 'check_violation';
    END IF;
    SELECT * INTO a FROM asset WHERE asset_uid = NEW.asset_uid;
    IF a.kind <> 'building' THEN
        RAISE EXCEPTION 'twin references: a % reference names a building; % is a %', NEW.source_id, a.wsp_id, a.kind
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF a.status <> 'active' THEN
        RAISE EXCEPTION 'twin references: % is % — a reference is opened on an active identity only', a.wsp_id, a.status
            USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER trg_asset_xref_native_reference BEFORE INSERT ON asset_xref
    FOR EACH ROW EXECUTE FUNCTION twin_asset_xref_native_reference_check();
