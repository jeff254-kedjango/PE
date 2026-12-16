"""PE development-data seeder (DEVELOPMENT / DISPOSABLE DATABASES ONLY) — docs/commerce/development-seed.md.

    python -m PE.dev.seed --dry-run  [--profile test|small|default] [--target ENTITY=N ...]
    python -m PE.dev.seed --apply    [--profile ...] [--batch-size N] [--phase all|accounts|commerce|financial]
    python -m PE.dev.seed --simulate-browsing --duration S [--concurrency N] [--rate R]

Nothing in any service imports this package: it is never on a production start-up path. It writes ONLY through the
real application code (Weespas account model + bcrypt hasher; the Commerce FastAPI application in-process) and only
to databases it has positively identified as disposable development targets (safety.py). It never creates Owner
decisions, keys, approvals, roles, permissions or delegations, never invents geography or building identities, and
never contacts a provider (SMS / WhatsApp / e-mail / voice / payment / eTIMS).

Modules
    config     profiles, targets, environment (secrets only from the environment), counting definitions
    ids        the dedicated uuid5 namespace and every deterministic synthetic value (names, phones, catalogue)
    safety     refusals (production, remote / unexpected hosts, superuser), target identification, the network
               and provider tripwires, read-only probes
    plan       requested → planned per county × entity, with the reasons something cannot be planned
    manifest   the resumable run manifest (stable run id; per county × entity counters; completed chunks)
    accounts   phase 1, Weespas virtualenv: synthetic accounts written exactly as complete_registration writes them
    commerce   phase 2, Commerce virtualenv: owners → businesses → shops → Managers → Staff → listings → orders
    financial  phase 3, Commerce virtualenv: paid sales ONLY through the protected financial workflow — BLOCKED
               unless an Owner-approved financial authority is in force
    browsing   the OPT-IN storefront heartbeat simulator (off by default, bounded, self-cleaning)
"""

NAMESPACE_VERSION = "pe-dev-seed/v1"
