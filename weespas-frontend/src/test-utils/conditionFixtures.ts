// Fixtures for the building-condition / BIM component tests: answers shaped like
// weespas/routers/property_condition.py (which passes the twin's pe-m12-condition/1 payload through).
// They are hand-written test data, not recordings of a running twin.
import type {
  Assertion, AttributeView, BimLinked, BimProduct, ConditionLinked, ConditionNotLinked,
} from '../api/propertyCondition';

export const PROPERTY_ID = 'p-1';
export const CONDITION = `/properties/${PROPERTY_ID}/condition`;
export const ASSERTIONS = `${CONDITION}/assertions`;
export const BIM = `/properties/${PROPERTY_ID}/bim`;
export const BIM_PROFILE = `${BIM}/profile`;

export const DISCLAIMER =
  'An assertion recorded here is a statement by its source. It is not a professional certification, not a '
  + 'regulatory determination and not a safety guarantee. Absence of a record is not evidence of good condition.';
export const DEVELOPMENT_NOTE =
  'Development data: this building identity is a development identity for a candidate footprint — it is not a '
  + 'real-data admission, and nothing recorded against it is evidence about a real building.';
export const NOT_LINKED_MESSAGE =
  'This property is not linked to a building identity yet, so no condition record or BIM model can be attached '
  + 'to it. Nothing is guessed: the link is made by the building registry.';

export function assertion(over: Partial<Assertion> = {}): Assertion {
  return {
    assertion_uid: 'a-1',
    attribute: 'construction_year',
    value: 1998,
    unit: 'year',
    confidence: null,
    confidence_label: 'unknown',
    evidence_state: 'submitted',
    evidence_state_label: 'Submitted — not verified',
    verified: false,
    source_category: 'owner_submitted',
    source_category_label: 'Owner-submitted assertion (declared by the verified owner; unchecked)',
    origin_class: 'field_observation',
    precedence_tier: 2,
    valid_from: null,
    valid_to: null,
    recorded_at: '2026-12-01T09:30:00Z',
    superseded_at: null,
    live: true,
    provenance: {
      state: 'present', present: true, source_id: 'owner.property_condition', source_name: 'Owner statement',
      source_version: '1', method: 'owner submission', limitations: ['Declared by the owner; unchecked.'],
    },
    provenance_state: 'present',
    limitations: ['Declared by the owner; unchecked.'],
    submission: {
      submission_uid: 's-1', submitted_by_caller: true, basis: 'owner_knowledge', evidence_items: 0,
      submitted_at: '2026-12-01T09:30:00Z', development_data: false,
    },
    ...over,
  };
}

export function attribute(over: Partial<AttributeView> = {}): AttributeView {
  return {
    attribute: 'construction_year',
    label: 'Year construction was completed',
    unit: 'year',
    value_kind: 'integer',
    allowed_values: null,
    data_class: 'C2',
    owner_submittable: true,
    note: 'a calendar year, not later than the current year',
    state: 'not_recorded',
    current: null,
    has_conflict: false,
    conflicts: [],
    history: [],
    ...over,
  };
}

/** The vocabulary with nothing recorded: one attribute of every value kind, and one the owner may not submit. */
export const emptyAttributes = (): AttributeView[] => [
  attribute(),
  attribute({
    attribute: 'construction_material', label: 'Main structural material', unit: '1', value_kind: 'category',
    allowed_values: ['reinforced_concrete', 'stone_masonry', 'timber'], note: 'what the building is built of, as stated',
  }),
  attribute({
    attribute: 'last_inspection_date', label: 'Date of the last inspection the owner knows of', unit: 'date',
    value_kind: 'date', note: null,
  }),
  attribute({
    attribute: 'floor_area', label: 'Gross floor area', unit: 'm2', value_kind: 'number', note: null,
  }),
  attribute({
    attribute: 'registry_height', label: 'Height from the registry', unit: 'm', value_kind: 'number',
    owner_submittable: false, note: null,
  }),
];

export function linkedCondition(over: Partial<ConditionLinked> = {}): ConditionLinked {
  return {
    property_id: PROPERTY_ID,
    linked: true,
    link_status: 'linked',
    contract: 'pe-m12-condition/1',
    wsp_id: 'WSP-KE-0001',
    scope: 'owner',
    building: { eligible: true, environment: 'production', development_data: false, origin_class: 'field_observation', reasons: [] },
    development_data: false,
    development_label: null,
    development_note: null,
    disclaimer: DISCLAIMER,
    precedence: [
      { tier: 1, name: 'professionally verified', rule: 'evidence_state = professionally_verified (M13 — not installed)' },
      { tier: 2, name: 'surveyed or authoritative source', rule: 'origin field_observation or external_reference' },
    ],
    recency_rule: 'within a tier the most recently recorded live assertion is the current value',
    professional_verification: { available: false, reason: 'Professional verification needs a verified professional credential (M13). Neither is installed.' },
    unknown_confidence: 'unknown',
    provenance_missing_label: 'PROVENANCE MISSING',
    remote_sensing: {
      insar: {
        state: 'synthetic_only',
        detail: 'Only synthetic InSAR series are linked to this building.',
        dependency: 'M3',
        rule: 'InSAR measures line-of-sight motion with stated uncertainty: a screening indicator — not a safety certification.',
      },
    },
    attributes: emptyAttributes(),
    submissions: [],
    audited: true,
    note: 'Every read of these records is audited.',
    ...over,
  };
}

export const notLinkedCondition = (over: Partial<ConditionNotLinked> = {}): ConditionNotLinked => ({
  property_id: PROPERTY_ID,
  linked: false,
  link_status: 'unchecked',
  not_linked: { code: 'building_not_linked', message: NOT_LINKED_MESSAGE },
  configured: true,
  ...over,
});

export const SHA_A = 'a'.repeat(64);
export const SHA_B = 'b1c2d3e4f5a6'.padEnd(64, '0');

export function product(over: Partial<BimProduct> = {}): BimProduct {
  return {
    product_uid: 'bim-1',
    status: 'accepted',
    reasons: [],
    ifc_sha256: SHA_B,
    ifc_bytes: 2 * 1024 * 1024,
    profile: 'pe-ifc-profile/1',
    converter: 'pe-ifc-tiles',
    converter_version: '1.0.0',
    facts: {
      schema: 'IFC4', storeys: 3, element_counts: { IfcWall: 12, IfcSlab: 4 }, exterior_elements: 9, interior_elements: 7,
      triangle_count: 480, originating_system: 'TestCAD 1',
    },
    recorded_at: '2026-12-10T08:00:00Z',
    submitted_by_caller: true,
    current: true,
    published: true,
    original_retained: true,
    development_data: false,
    provenance: {
      state: 'present', source_id: 'owner.bim_ifc', source_name: 'Owner IFC upload', method: 'IFC to 3D Tiles conversion',
      limitations: ['Heights are used as the file declares them and are not verified against any datum.'],
      processing_run: { tool: 'pe-ifc-tiles', tool_version: '1.0.0', config_id: 'cfg-1', inputs: [{ role: 'ifc_original', sha256: SHA_B, bytes: 2097152 }] },
    },
    ...over,
  };
}

export function linkedBim(over: Partial<BimLinked> = {}): BimLinked {
  return {
    property_id: PROPERTY_ID,
    linked: true,
    max_bytes: 32 * 1024 * 1024,
    development_data: false,
    development_label: null,
    disclaimer: DISCLAIMER,
    contract: 'pe-m12-bim/1',
    current_product_uid: null,
    current: null,
    products: [],
    access: 'Owner only. There is no public BIM product.',
    note: null,
    configured: true,
    ...over,
  };
}

export const bimProfile = () => ({
  profile: {
    profile: 'pe-ifc-profile/1',
    schemas: ['IFC2X3', 'IFC4'],
    units: { length: 'IfcSIUnit LENGTHUNIT METRE', rejected: 'conversion-based length units (foot, inch)' },
    georeferencing: {
      options: [{ method: 'map_conversion', schema: 'IFC4' }, { method: 'site_reference', schema: 'IFC2X3, IFC4' }],
      rejected: 'no georeferencing; any other CRS',
    },
    geometry: { items: { IfcExtrudedAreaSolid: 'rectangle or polyline profiles' }, rejected: 'IfcBooleanResult, CSG solids' },
    a_key_added_later: { nested: ['x', 'y'] },
  },
  max_bytes: 32 * 1024 * 1024,
  configured: true,
  note: 'It states what is implemented and tested — nothing more.',
});
