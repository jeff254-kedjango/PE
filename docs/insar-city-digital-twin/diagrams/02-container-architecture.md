# Diagram 2 — Current and proposed container architecture

## 2a. Current (verified in [01](../01-current-state-audit.md))

```mermaid
flowchart LR
  browser["Browser"]
  subgraph current["Single machine today"]
    wfe["Weespas frontend: React, Leaflet"]
    ife["InSAR frontend: React, MapLibre, deck.gl"]
    wapi["Weespas API: FastAPI"]
    auth["Weespas authority app"]
    capi["Commerce API: FastAPI"]
    mapi["Mobility API: FastAPI"]
    iapi["InSAR read API: FastAPI"]
    ictl["InSAR control API"]
    wcel["Weespas Celery workers"]
    icel["InSAR Celery workers"]
    wpg[("Weespas Postgres, no PostGIS")]
    cpg[("Commerce Postgres + PostGIS")]
    duck[("InSAR DuckDB + Parquet generations")]
    redis[("Redis")]
    disk[("Local upload disk")]
  end
  browser --> wfe
  browser --> ife
  wfe --> wapi
  wfe --> capi
  ife --> iapi
  wapi --> wpg
  wapi --> duck
  wapi --> ictl
  wapi --> disk
  auth --> wpg
  capi --> cpg
  capi --> auth
  iapi --> duck
  iapi --> auth
  ictl --> icel
  icel --> duck
  wcel --> wpg
  wapi --> redis
  mapi --> redis
  icel --> redis
  wcel --> redis
```

## 2b. Proposed (M2 to M16)

New containers are marked NEW. Everything else is retained.

```mermaid
flowchart LR
  browser["Browser"]
  gw["Gateway: TLS, routing"]
  subgraph apps["Applications"]
    twinui["Twin client: extended InSAR frontend"]
    wfe["Weespas frontend"]
  end
  subgraph svc["Services"]
    twinapi["NEW twin-api: identify, features, coverage, history, tiles"]
    wapi["Weespas API"]
    auth["Weespas authority"]
    iapi["InSAR read API"]
    capi["Commerce API"]
  end
  subgraph work["Workers"]
    jobs["Celery queues: ingest, raster, vector-batch, tiles, 3D, InSAR"]
  end
  subgraph data["Data"]
    twindb[("NEW twin PostGIS")]
    lake[("GeoParquet + DuckDB generations")]
    obj[("NEW S3-compatible object storage: COG, GeoParquet, PMTiles, 3D Tiles, evidence")]
    stac[("NEW STAC catalogue")]
    wpg[("Weespas Postgres")]
    cpg[("Commerce PostGIS")]
  end
  browser --> gw
  gw --> twinui
  gw --> wfe
  gw --> twinapi
  gw --> wapi
  gw --> capi
  twinui --> twinapi
  twinui --> obj
  twinapi --> twindb
  twinapi --> auth
  iapi --> lake
  iapi --> auth
  wapi --> wpg
  wapi --> twinapi
  capi --> cpg
  jobs --> lake
  jobs --> obj
  jobs --> twindb
  jobs --> stac
```
