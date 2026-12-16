"""M11 Core — urban planning and living-conditions intelligence (docs/insar-city-digital-twin/25-m11-urban-planning-
and-commerce-discovery.md): geometric sunlight / shadow, building separation, building-to-parcel-boundary distance,
ward indicators and the privacy / overlooking evidence gate. Every output is a GEOMETRIC measurement with an explicit
quality envelope (contract.py) — never a statutory or legal determination.

    solar.py     deterministic solar position (NOAA GML / Meeus), tested against published reference values
    geometry.py  local metric frame and polygon operations (pure Python)
    contract.py  the quality / label contract and the gates (σ ≤ 1.5 m, RMSE ≤ 1 m — provisional)
    analysis.py  shadows, direct-sun hours, separation, parcel-boundary distance
    realdata.py  a read-only computation over genuine files (no database), for real-data evidence
"""
