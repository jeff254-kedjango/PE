# Diagram 3 — Geospatial data acquisition and processing lifecycle

Each stage writes a provenance record. Stages map to coverage states from
[02 §4.4](../02-target-architecture.md#44-coverage-model).

```mermaid
flowchart TD
  A["Catalogue entry and licence verified"] --> B["Acquisition requested"]
  B --> C["Acquired: raw file to object storage, checksum, licence record"]
  C --> D["Processing: reproject, clip to processing extent, tile or partition"]
  D --> E["Automated validation: schema, CRS, geometry validity, nodata, counts"]
  E -->|fail| X["Quarantine with reason"]
  E -->|pass| F["Processed, awaiting QC"]
  F --> G["Reference-sample QC per county and stratum"]
  G -->|meets thresholds| H["Validated"]
  G -->|partial| I["Validated with limitations"]
  G -->|fails| X
  H --> J["Publish generation: GeoParquet, COG, STAC item, PostGIS summary, tiles"]
  I --> J
  J --> K["Coverage registry updated per county, sub-county, ward"]
  K --> L["Freshness monitor"]
  L -->|SLA exceeded| M["Outdated"]
  M --> B
```
