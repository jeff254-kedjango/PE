"""M7 — the initial Weespas professional CSV data contribution (the first slice of ADR-0014).

    python -m PE.twin.contributions --help

An authenticated, explicitly authorised contributor submits a CSV file for a DECLARED purpose through the twin API
(POST /v1/contributions). The file is stored verbatim with its SHA-256, validated against the contract of its purpose,
and — only when nothing is wrong with it — registered as an immutable dataset version that the workflow of that
purpose can read. An upload is never a dataset by itself, and a dataset is never ground truth because it was uploaded.

    contract.py   the M7 CSV contract (schema ids, columns, limits) and every check that needs no database
    service.py    submit (twin_contributor) · process / serve (twin_worker) · read
    schema        twin/migrations/0016_csv_contribution.sql
    API           twin/api/contributions.py
    document      docs/insar-city-digital-twin/16-m7-csv-data-contribution.md

Purposes of this slice: `match_reference_labels` (same / different … labels over pairs of source footprints of an
imported M4 run, as a CALIBRATION or an EVALUATION set — never both) and `field_observations` (structured field
observations and reference measurements). The wider ADC platform (ADC-01 … ADC-12), the professional credential
workflow and the D-3 real-world evaluation are NOT part of it.
"""
