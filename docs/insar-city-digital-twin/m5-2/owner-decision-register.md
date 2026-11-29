# M5.2 WS1 — owner decision register (acceptance-gap closure)

**Nothing in this register is decided.** Each entry states the decision the owner must take, the alternatives, what
each means technically and operationally, a recommendation, the safe default that is in force until a decision is
recorded, and the evidence a final decision should rest on. It extends — and does not replace — the M5.1 register
(`../m5-1/owner-decisions.md`, D-1 … D-12), which remains open in full. No model, script or test in this repository
authorises production exposure, public access, automatic matching or automatic identity merging.

Status of the M5.1 decisions this work depends on, verified in `../m5-1/owner-decisions.md` on 2026-11-29: **D-1,
D-2, D-3, D-4, D-5, D-6, D-11 — open** (the register says "Nothing in this register is decided here"; no
`identity_policy` or `match_validation` row exists in any migration; `data_source.licence_verified = false` for every
footprint source).

| ID | Decision | Depends on | Safe default in force |
|---|---|---|---|
| OD-1 | Exposure of the twin identity API beyond the internal network | D-4, OD-2, OD-3 | not routed by the gateway; binds 127.0.0.1 |
| OD-2 | Deployment and access boundaries of the API | — | repository templates only; nothing deployed by CI |
| OD-3 | Operational roles and authority (who reviews, who holds which credential) | — | staff / admin review; three separate DB roles |
| OD-4 | Matching automation (automatic-match band) | D-2, D-3, OD-8 | every proposed match is reviewed; no automatic mode exists |
| OD-5 | Production admission policy | D-1 | no policy row: no real candidate becomes an identity |
| OD-6 | Authorisation of physical merges (and splits) | D-1 | reviewer decision only; no reviewer admission policy installed, so refused |
| OD-7 | Service-performance targets for the identity API and operations | D-11 | all targets PROPOSED; no acceptance claimed |
| OD-8 | Real-world reference data: acquisition, labelling, evaluation | D-3, D-4, D-6 | real matching accuracy NOT VERIFIED |
| OD-9 | Dependency risk acceptance (Weespas `pillow`, client `maplibre-gl`) | — | gate fails; baseline dispositions unchanged |
| OD-10 | Security-scan exceptions recorded in this closure, and the bandit ratchet baseline | — | exceptions recorded with evidence; bandit ratchet left failing |
| OD-11 | Acceptance of the intermittent M3 QA native crash as a known risk | — | open reliability concern; diagnostics added to CI |
| OD-12 | Dwelling-level privacy controls (application-only vs. database-enforced) | D-5, D-6 | application gate + audit; no real dwelling data |

## OD-1 — Exposure of the twin identity API

1. **Decision.** Whether, when and to whom `/twin-api/v1/` may be reachable: internal network / staff VPN only (today),
   authenticated Weespas staff on the public gateway, or any signed-in Weespas user on the public gateway.
2. **Alternatives.** (a) internal only; (b) public gateway, reviewer routes only; (c) public gateway, all `/v1/` routes.
3. **Technical implications.** The application authenticates every `/v1` request (RS256 + introspection on every
   call), refuses non-reviewers on review routes, hides dwellings, limits bodies and queries (acceptance report §H).
   The gateway block (`deploy/insar-gateway.conf`) routes `/twin-api/v1/` only; `/readyz`, `/openapi.json`,
   `/docs` stay internal. Geometry and cross-references derived from Google / Microsoft / OpenStreetMap would be
   served — the licence position (D-4) is not cleared.
4. **Consequences.** (b)/(c) before D-4 risk licence breach (ODbL share-alike for OSM-derived assets) and expose the
   identity registry to the internet; (c) additionally exposes building geometry to every user, at a capacity the
   DEV measurements put at about one CPU core per API process (acceptance report §F).
5. **Recommendation.** (a) until D-4 is cleared and OD-2 is implemented in the deployed environment; then (b).
6. **Safe default.** (a): the gateway block is commented out; the API binds 127.0.0.1:8005.
7. **Evidence before deciding.** The D-4 legal review; a review of the deployed configuration (OD-2 items verified on
   the real host, not in the repository); a SRV-REF capacity measurement (OD-7).

## OD-2 — Deployment and access boundaries

1. **Decision.** Approve the production configuration of the twin API: `TWIN_ENV=production` explicitly; TLS (or a
   private interface) between the API and the Weespas session authority; the bind address and port; whether
   `/openapi.json` may be served on the API host; uvicorn access-log policy.
2. **Alternatives / implications.**
   - The production template reaches the authority over `http://` (`deploy/twin.env.prod.example`): bearer tokens and
     the service secret cross the internal network in clear text. https or a loopback/Unix-socket path removes that.
   - `TWIN_ENV` unset means development (M2 behaviour): docs on, authority may be disabled, no TLS enforcement to
     the database. The template sets production; a missing variable is not refused.
   - The API now defaults to port 8005 (WS1.a used 8003, already the commerce service's port — changed in this
     closure); the deployed port must match the gateway block.
   - uvicorn's default access log records client address, path and query (coordinates, external identifiers).
3. **Recommendation.** https to the authority; refuse to start without an explicit `TWIN_ENV` in the deployed unit;
   keep `/openapi.json` off the public gateway (as configured); access log without query strings, retention ≤ 30 days.
4. **Safe default.** Nothing is deployed by CI (all workflows are test-only); templates as described.
5. **Evidence.** The deployed unit file / container spec and gateway configuration, reviewed on the host.

## OD-3 — Operational roles and authority

1. **Decision.** Who may decide identity reviews (Weespas roles), who holds the three database credentials, and
   whether the twin API should accept a dedicated token scope.
2. **Facts.** Reviewers are Weespas `staff` or `admin` (configuration refuses any other role, including
   `professional`). `twin_api` reads; `twin_reviewer` may INSERT a request and an audit row only; `twin_worker` applies
   decisions under database rules. The API process is the trust boundary for *who* decided: a holder of the
   `twin_reviewer` credential can file a request in any reviewer's name (the worker re-checks the role recorded, not
   the person). The API accepts the `insar_telemetry` scope the web client holds.
3. **Recommendation.** Named reviewers within `staff`; the `twin_reviewer` and `twin_worker` secrets held only by the
   API and worker hosts respectively, rotated with the Weespas service secrets; a dedicated `twin_review` scope
   (Weespas change — Workstream 2).
4. **Safe default.** As described; the start-up check refuses an API credential that can write, set roles, advance
   sequences, create objects or create temporary tables.
5. **Evidence.** The list of reviewers; secret custody procedure.

## OD-4 — Matching automation

1. **Decision.** Whether any score band may ever attach records or merge identities without a reviewer, and on what
   measured evidence (D-2).
2. **Alternatives.** (a) never — every proposal reviewed (today); (b) automatic-match band for single-source,
   multi-source-consistent groups in counties where the holdout meets the thresholds; (c) per-county, per-stratum.
3. **Implications.** The code has no automatic mode: `canonical_config()` refuses one, a database CHECK keeps every
   `match` proposal `review_required`. Enabling (b) requires a code change, a `match_validation` row approved by
   migration, and real-data evidence. On synthetic data the would-be automatic band has precision 0.94 (26 wrong in
   438) — synthetic, but a warning that the rule baseline is not ready for automation.
4. **Recommendation.** (a) until OD-8 delivers holdout results meeting the proposed thresholds
   (`ground-truth-acquisition-plan.md` §8); then decide per county.
5. **Safe default.** (a).
6. **Evidence.** Holdout precision, false-merge rate and κ per county; an operational-risk review of wrong merges.

## OD-5 — Production admission policy

As D-1 (`../m5-1/owner-decisions.md`). Until a policy row exists no real candidate becomes an identity; the M5.2
registration, matching and review machinery is verified on synthetic data only.

## OD-6 — Authorisation of physical merges and splits

1. **Decision.** Who may record a physical merge (separate structures became one: the old identities end, a new one
   is issued) or a split, and whether a second person must confirm.
2. **Implications.** Both create new permanent identities through an admission under a policy that allows reviewer
   decisions — none is installed, so both are refused today. Once installed, one reviewer can record either; the
   decision is version-bound, all-or-nothing and audited; a merge can only end structures the successor covers.
3. **Recommendation.** Reviewer-only always (never automated, regardless of OD-4); a second reviewer's confirmation
   for physical merges of more than two identities or across parcels.
4. **Safe default.** Refused (no reviewer admission policy).
5. **Evidence.** The volume of merge / split cases in the first labelled sample (OD-8).

## OD-7 — Service-performance targets

1. **Decision.** Approve targets for the identity API and operations, and the environment they are measured on.
2. **Proposed (PENDING OWNER APPROVAL).** Acceptance report §F.6, T-1 … T-7: spatial lookup P95 ≤ 250 ms / P99 ≤
   750 ms at the P-02 load (= P-01); identity reads P95 ≤ 300 ms / P99 ≤ 800 ms (= P-03); reviewer reads P95 ≤ 750
   ms at 20 reviewers; a decision applied within P95 ≤ 2 s at 20 reviewers; registration ≥ 55 candidates/s (a real
   run in a day — DEV measures 11.9, bound by commit latency); matching of a real run ≤ 2 h; 0 % errors below the
   target load. All on SRV-REF at county scale.
3. **Implications.** Without approved targets every performance statement stays a measurement. SRV-REF (05 §1.2)
   does not exist; DEV results are never acceptance evidence.
4. **Safe default.** No performance acceptance is claimed.
5. **Evidence.** A SRV-REF run of the benchmark (`dev/m5/identity_ops_compare.py`) at county-scale data volume.

## OD-8 — Real-world reference data

As D-3; the concrete plan, sample sizes and proposed thresholds are in `ground-truth-acquisition-plan.md`. Key input:
demonstrating ≥ 0.97 precision of an automatic band *per county* needs ≈ 300–600 automatic-band holdout pairs per
county (≈ 2 000–3 000 labelled pairs), more than the ≥ 500-per-county minimum of D-3.

## OD-9 — Dependency risk acceptance

1. **Decision.** (a) Weespas `pillow 12.3.0`: a newly published HIGH advisory (GHSA-xcvg-w56q-r89m, heap overflow
   saving TIFF) joins 28 CRITICAL/HIGH (and 13 MODERATE) pillow advisories already accepted "pending upgrade" — all fixed in 13.0.0;
   Weespas decodes user-uploaded images. (b) Twin web client `maplibre-gl 4.7.1` (CRITICAL XSS-sanitiser bypass,
   runtime, fixed in 6.4.1 — a major upgrade of the map library).
2. **Recommendation.** Schedule the pillow 13 upgrade in Weespas now (reachable by user uploads); schedule the
   maplibre upgrade with the next map-client milestone. Neither is a WS1 change.
3. **Safe default.** The dependency gate fails on (a) until it is fixed or a disposition is recorded; (b) stays
   accepted in the baseline.

## OD-10 — Security-scan exceptions and the bandit baseline

1. **Facts.** This closure records two verified secret-scan false positives in `.gitleaksignore` (both predate WS1,
   evidence beside each entry), and makes the dependency gate lock-aware. The bandit ratchet fails on 82 (file, rule)
   pairs, all introduced before WS1 (M2 – M5.1); it was not regenerated.
2. **Decision.** Accept the two ignore entries; decide whether the bandit baseline is regenerated after the per-finding
   review (acceptance report §D: no REAL RISK among the reviewed MEDIUM findings is claimed unless listed there).
3. **Safe default.** Bandit ratchet left failing — the debt stays visible.

## OD-11 — The intermittent M3 QA crash

1. **Facts.** One SIGSEGV (exit 139) in the system Python running the GDAL-based M3 QA tests, inside the interpreter's
   garbage collector, during test 28 of 58; not reproduced in the stability campaign (acceptance report §E). No WS1
   code runs in that process.
2. **Decision.** Accept as a known intermittent risk of the M3 QA step on GDAL 3.4.1, or commission the M3 follow-up
   (core-dump capture, a newer GDAL).
3. **Safe default.** Open reliability concern; the CI step now prints the Python stack on a native crash.

## OD-12 — Dwelling-level privacy controls

1. **Facts.** Dwellings are hidden from non-reviewers and every reviewer read is audited — in the application. The
   read-only database role can technically read dwelling rows (no row-level security, no column grants).
2. **Decision.** Accept application-level enforcement for the pilot, or require database-enforced controls
   (row-level security / a separate schema) before any real dwelling data is loaded (D-5 / D-6, DPIA).
3. **Recommendation.** Database-enforced controls before real dwelling data; none exists today.
4. **Safe default.** No real dwelling data; synthetic units only.
