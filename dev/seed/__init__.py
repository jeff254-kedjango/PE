"""PE development-data seeder (DEVELOPMENT DATABASES ONLY) — docs/commerce/development-seed.md.

    python -m PE.dev.seed --dry-run  [--profile test|small|default] [--target ENTITY=N ...]
    python -m PE.dev.seed --apply    [--profile ...] [--batch-size N] [--workers N]
                                     [--phase all|accounts|identities|commerce|links|sales|financial]
    python -m PE.dev.seed --status   (read-only: databases + manifests, per entity × county, timing, progress)
    python -m PE.dev.seed --simulate-browsing --duration S [--concurrency N] [--rate R]
    dev/seed/standing.sh dry-run|apply|status      (the operator's path for the standing development environment)

Nothing in any service imports this package: it is never on a production start-up path. It writes ONLY through the
real application code (Weespas account model + bcrypt hasher; the Commerce FastAPI application in-process; the
twin's own identity pathway; the real building-reference workflow) and only to databases positively marked for
development data (safety.py). It never creates Owner decisions, keys, approvals, roles, permissions or delegations,
never invents geography, never issues an identity itself and never writes a wsp_id itself, and never contacts a
provider (SMS / WhatsApp / e-mail / voice / payment / eTIMS).

The two-tap rule (Owner direction, 2026-12-17). DEVELOPMENT tap: the twin issues DEVELOPMENT building identities for
the genuine M4 candidate footprints the seeded shops are placed in (twin/identity/development.py — origin
`simulated`, not a real-data admission), and the seeded shops are linked to them by the real reference workflow
(Commerce export → twin resolve → Commerce apply). Everything is labelled development data (synthetic_provenance).
PRODUCTION tap: every part of this is refused.

Modules
    config      profiles, targets, environment (secrets only from the environment), counting definitions
    ids         the dedicated uuid5 namespace and every deterministic synthetic value (names, phones, catalogue)
    safety      refusals (production, remote / unexpected hosts, superuser), target identification, the markers and
                the standing-development opt-in, the network and provider tripwires, read-only probes
    plan        requested → planned per county × entity, with the reasons something cannot be planned
    manifest    the resumable run manifest (stable run id; per county × entity counters; completed chunks; snapshots)
    locations   twin virtualenv: the M6-tile location source — verified interior points of genuine M4 footprints
    accounts    Weespas virtualenv: synthetic accounts written exactly as complete_registration writes them
    identities  twin virtualenv: the plan's candidates → the twin's development identity pathway
    commerce    Commerce virtualenv: owners → businesses → shops → Managers → Staff → listings → orders → fulfilment
    links       Commerce virtualenv: the reference round (export → twin → apply) and the development-link labels
    sales       Commerce virtualenv: SIMULATED sales (dev_simulated_sales only — never a payment)
    financial   Commerce virtualenv: paid sales ONLY through the protected financial workflow — BLOCKED unless an
                Owner-approved financial authority is in force
    verify      the placement / link verification table (Commerce rows × plan × PostGIS on the twin, read-only)
    devdata     the only writer of the development-data tables (migration credential) + reconciliation reads
    browsing    the OPT-IN storefront heartbeat simulator (off by default, bounded, self-cleaning)
"""

NAMESPACE_VERSION = "pe-dev-seed/v1"
