# Diagram 4 — Spatial asset identity and entity relationships

Detail: [04-spatial-asset-data-model.md](../04-spatial-asset-data-model.md).

```mermaid
erDiagram
  COUNTRY ||--|{ COUNTY : contains
  COUNTY ||--|{ SUB_COUNTY : contains
  SUB_COUNTY ||--|{ WARD : contains
  WARD ||--o{ LOCALITY : overlaps
  WARD ||--o{ PARCEL : locates
  PARCEL |o--o{ BUILDING : contains
  WARD ||--o{ BUILDING : locates
  BUILDING ||--o{ BUILDING_PART : has
  BUILDING ||--o{ DWELLING : has
  BUILDING_PART |o--o{ DWELLING : hosts
  BUILDING |o--o{ BUSINESS_LOCATION : hosts
  BUILDING |o--o{ FACILITY : hosts
  ROAD_SEGMENT ||--o{ BRIDGE : carries
  NATURAL_UNIT }o--o{ COUNTY : intersects
  NATURAL_UNIT ||--o{ DAM_RESERVOIR : contains
  UTILITY_ASSET }o--o{ WARD : located_in
  ASSET ||--o{ ASSET_XREF : has
  ASSET ||--o{ ATTRIBUTE_ASSERTION : has
  ASSET ||--o{ GEOMETRY_VERSION : has
  ASSET ||--o{ LINEAGE_EVENT : participates
  SATELLITE_OBSERVATION }o--o{ ASSET : observes
  ANALYTICAL_RESULT }o--|| ASSET : describes
  ANALYTICAL_RESULT }o--o{ SATELLITE_OBSERVATION : derived_from
  INSPECTION }o--|| ASSET : examines
  INSPECTION ||--o{ FIELD_OBSERVATION : contains
  PROFESSIONAL_VERIFICATION }o--|| INSPECTION : verifies
  PROVENANCE ||--o{ ATTRIBUTE_ASSERTION : sources
  PROVENANCE ||--o{ GEOMETRY_VERSION : sources
  PROVENANCE ||--o{ ANALYTICAL_RESULT : sources

  ASSET {
    string wsp_id PK
    string kind
    string status
    date valid_from
    date valid_to
  }
  ASSET_XREF {
    string wsp_id FK
    string source_id
    string external_id
    float match_confidence
    string review_state
  }
  ATTRIBUTE_ASSERTION {
    string wsp_id FK
    string attribute
    string value
    float confidence
    string evidence_state
    string provenance_id FK
  }
  PROVENANCE {
    string provenance_id PK
    string source_id
    string source_version
    date observed_at
    string licence_id
    string review_state
    string access_class
  }
```

`ASSET` is the supertype for every entity kind. Each concrete entity shown above (COUNTY,
BUILDING, DWELLING, and so on) is an `ASSET` with that `kind`.
