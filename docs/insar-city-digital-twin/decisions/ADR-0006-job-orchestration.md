# ADR-0006: Retain Celery + Redis for pipeline orchestration

- **Decision ID:** ADR-0006
- **Status:** Recommended — awaiting validation (P-11)
- **Date:** 2026-11-24 (Milestone 1)

## Problem
Ingestion needs retries, scheduling and observability. Celery is already used by InSAR (`pipeline/celery_app.py`, `pipeline/tasks.py`) and Weespas (`weespas/core/celery_app.py`).

## Decision
Extend Celery with dedicated queues: ingest, raster, vector-batch, tiles, 3D. Each job writes a `processing_run` provenance record. Re-evaluate only if P-11 fails or DAG dependencies become unmanageable.

## Alternatives considered
(a) Airflow / Dagster / Prefect. (b) Cron scripts.

## Reasons for selection
No new platform without evidence. The team already operates Celery and its monitoring (`ops/monitoring/probe.py`).

## Trade-offs
Celery is weak at DAG visibility.

## Dependencies
Redis availability.

## Risks
Long-running raster jobs and worker memory.

## Evidence
01 §2.1.
