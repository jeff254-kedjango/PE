# Diagram 1 — System context and external integrations

Proposed target. Dashed lines are external dependencies whose access is not yet verified
(see [03](../03-data-source-catalogue.md)).

```mermaid
flowchart TB
  public["Public users and everyday Kenyans"]
  owner["Property owners"]
  pro["Engineers and professionals"]
  inst["County authorities and infrastructure operators"]

  subgraph PE["Weespas PE platform"]
    twin["Digital twin: spatial API, tiles, 3D, coverage, identity"]
    weespas["Weespas: identity, roles, listings, flags"]
    insar["InSAR pipeline and read API"]
    commerce["Commerce"]
  end

  esa["Copernicus Sentinel-1 and Sentinel-2 via ASF and CDSE"]
  hyp3["ASF HyP3 processing"]
  gacos["GACOS atmospheric correction"]
  open["Open vector sources: geoBoundaries, COD-AB, Overture, OSM, Google and Microsoft buildings"]
  env["Environmental sources: Copernicus DEM, HydroSHEDS, WorldCover, SoilGrids; rainfall: TAMSAT 3.1, NASA GPM IMERG V07B (CHIRPS: accepted M3 record only)"]
  gov["Survey of Kenya, counties, KeNHA, KURA, NWHSA, WRA, utilities"]
  prof["Professional registration bodies"]
  sms["SMS provider"]

  public --> twin
  owner --> weespas
  pro --> weespas
  inst --> twin
  weespas --> twin
  twin --> insar
  weespas --> insar
  commerce --> weespas
  esa --> hyp3
  hyp3 --> insar
  gacos --> insar
  open --> twin
  env --> twin
  gov -.-> twin
  prof -.-> weespas
  weespas --> sms
```
