# M5.2 WS1 — owner decision register (acceptance-gap closure)

> **Update of 2026-12-04 — identity decisions of the Project Owner (identity entries only; the Commerce and platform
> entries OD-27, OD-28, OD-30 … are recorded where they stand).**
>
> - **D-1 — APPROVED, 4 December 2026** — Any qualifying building footprint represented in Google Maps, Microsoft Maps
>   or project-held documents is eligible for permanent `wsp_id` issuance without requiring a second source or D-3
>   confirmation. Incorrect footprints can be removed from active use through the identity lifecycle while preserving
>   identity history and audit records.
> - **D-2 — APPROVED, 4 December 2026** — Automatic real-world building matching is authorised across eligible source
>   evidence. Matching must retain evidence, scores, configuration and version information and support review,
>   reconciliation, correction and later calibration.
> - **D-3 — DEFERRED** — Independent real-world matching-quality evaluation using authorised staff/engineer reference
>   data remains scheduled for the post-engineering evaluation phase.
>
> Consequences for this register: **OD-5** (production admission policy, "as D-1") is **DECIDED by D-1**;
> **OD-4** (matching automation) is **DECIDED by D-2** — automatic matching is authorised; its numeric quality
> criteria are not, and stay provisional; **OD-8** (real-world reference data, "as D-3") stays **DEFERRED**.
> **OD-6** and **OD-16** (who may record a physical merge or split; a second person) are **not** decided by D-1 / D-2
> and stay open — a reviewer admission policy now exists for the adjudication path (`owner.d-1.reviewer/1`), see the
> notes at those entries. Implementation and verification: [12 §14](../12-m5-2-identity-operations.md#14-owner-decisions-d-1-and-d-2-2026-12-04),
> [M5.1 register](../m5-1/owner-decisions.md). Every statement below that says "nothing is decided", "open" or
> "unchanged" about D-1, D-2, OD-4 or OD-5 is the record of its date.

**Nothing in this register is decided.** *(Written 2026-11-29; see the update of 2026-12-04 above.)* Each entry states the decision the owner must take, the alternatives, what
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
| OD-4 | Matching automation (automatic-match band) | D-2, D-3, OD-8 | every proposed match is reviewed; no automatic mode exists — **DECIDED 2026-12-04 by D-2 (approved)**: automatic matching authorised; operating mode `automatic_unambiguous_match` for production evidence (migration `0015`) |
| OD-5 | Production admission policy | D-1 | no policy row: no real candidate becomes an identity — **DECIDED 2026-12-04 by D-1 (approved)**: five policy rows installed by migration `0015` |
| OD-6 | Authorisation of physical merges (and splits) | D-1 | reviewer decision only; no reviewer admission policy installed, so refused — *2026-12-04: `owner.d-1.reviewer/1` is installed, so the path is no longer refused for want of a policy; the decision itself (who, second person) is still open* |
| OD-7 | Service-performance targets for the identity API and operations | D-11 | all targets PROPOSED; no acceptance claimed |
| OD-8 | Real-world reference data: acquisition, labelling, evaluation | D-3, D-4, D-6 | real matching accuracy NOT VERIFIED — **2026-12-04: DEFERRED with D-3** (post-engineering evaluation phase); the evaluation plumbing is prepared (12 §14.5) |
| OD-9 | Dependency risk acceptance (Weespas `pillow`, client `maplibre-gl`) | — | gate fails; baseline dispositions unchanged |
| OD-10 | Security-scan exceptions recorded in this closure, and the bandit ratchet baseline | — | exceptions recorded with evidence; bandit ratchet left failing |
| OD-11 | Acceptance of the intermittent M3 QA native crash as a known risk | — | open reliability concern; diagnostics added to CI |
| OD-12 | Dwelling-level privacy controls (application-only vs. database-enforced) | D-5, D-6 | application gate + audit; no real dwelling data |
| OD-13 | The token contract between Weespas and its consumers: issuer / audience claims, a dedicated twin scope, one signing key for every service | OD-1, OD-3 | verifiers unchanged in what they accept today; the twin API can check `iss` / `aud` once told to; nothing is switched on |
| OD-14 | Shared request limits for the twin API (gateway rates) | OD-1, OD-7 | per-process backstops in the API; gateway block commented out; proposed rates not approved |
| OD-15 | Revocation for Mobility tokens (offline verification today) | — | Mobility unchanged; no issuer of Mobility tokens exists in this repository |
| OD-16 | Second-person authorisation and audit policy for destructive identity operations | OD-3, OD-6 | one reviewer decides; physical merge and split refused (no reviewer admission policy) |
| OD-17 | Review of the suppressed static-analysis findings that predate M5.2 (72 `# nosec`) | OD-10 | recorded so they cannot grow; not reviewed, not accepted |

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

> **DECIDED 2026-12-04 — by D-2 (APPROVED, 4 December 2026).** Automatic real-world building matching is authorised
> across eligible source evidence. In the terms of item 2 this is neither (a) nor a per-county holdout gate (b)/(c):
> the Owner authorised automatic matching without waiting for OD-8 / D-3. Implemented as (12 §14.2 – §14.4): the
> automatic outcome applies only to a candidate that is an *unambiguous* automatic-band match of ONE active building
> under the promoted configuration; it attaches the candidate's records to that identity, is reversible and recorded;
> two existing identities are never merged automatically; review-band, conflicting and one-to-many cases stay with
> the reviewers. Items 3 – 5 below are superseded as statements of the present ("the code has no automatic mode",
> "safe default (a)"); the warning in item 3 is **not** superseded — on synthetic data the automatic band had
> precision 0.94, and no real-world figure exists: accuracy stays NOT VERIFIED until D-3. The thresholds were not
> changed and no numeric acceptance criterion was approved.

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

> **DECIDED 2026-12-04 — by D-1 (APPROVED, 4 December 2026).** Policies installed by migration `0015`:
> `owner.d-1.google/1`, `owner.d-1.microsoft/1`, `owner.d-1.project-held/1` (one qualifying source is sufficient),
> `owner.d-1-d-2.cross-source/1` (groups matched across those sources) and `owner.d-1.reviewer/1`. OpenStreetMap is
> not named by D-1 and is not admitted. No real candidate has been admitted yet — the full-scale registration is
> post-engineering data population. The sentence below is the record of 2026-11-29.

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
   *(2026-12-04: no longer accurate as a description of the mechanism. D-2 routes ambiguous and conflicting cases
   to the existing adjudication, so migration `0015` installs `owner.d-1.reviewer/1`, limited to the D-1 sources;
   a split or a physical merge of real evidence is therefore no longer refused for want of a policy. Who may record
   one, and whether a second reviewer must confirm, is still THIS open decision and OD-16; until it is taken the
   controls are the existing ones — staff / admin reviewers only, version-bound, all-or-nothing, audited.)*
   *(2026-12-05, M7 hardening: the safe default is RESTORED as a rule of its own. Migration `0017` adds
   `identity_operation_authority` — migration-only, no row installed — and the database refuses a split or a
   physical merge without an authority in force for the scope, whoever asks (API, worker, lifecycle functions, direct
   SQL). `owner.d-1.reviewer/1` stays: it is the policy a successor identity would be admitted under, not an
   authority to end identities. THIS decision is still open; nothing was decided. 12 §15.)*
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

> **2026-12-04 — DEFERRED with D-3** (independent real-world matching-quality evaluation using authorised
> staff/engineer reference data: post-engineering evaluation phase). Not started. Prepared and verified on synthetic
> labels only: the separation of calibration and evaluation data, measurement, versioned configurations, promotion and
> rollback (12 §14.5); a proposal — not an approval — of promotion criteria is in 12 §14.6.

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

---

# Update — M5.2 WS1 residual hardening (2026-11-30)

**Still nothing in this register is decided.** No entry above is closed, renamed or merged; the text of OD-1 … OD-12
is unchanged. This update records, per entry, what the residual-hardening work changed in the *safe default* (never
in the decision), and adds OD-13 … OD-17. Evidence: `ws1-residual-hardening-report.md` (same directory) and
`.ci-work/m5-2/ws1-residual-hardening/`. For every entry the seven points asked of this register are given: the exact
decision, why it is needed, the alternatives, the recommendation, consequences and risks, the evidence needed to
approve, and whether implementation is blocked.

## Status of OD-1 … OD-12 after this work

| ID | What changed technically (the decision itself is still open) | Implementation blocked pending approval? |
|---|---|---|
| OD-1 | Nothing about exposure. The gateway block is still commented out; the API still binds 127.0.0.1:8005. Added to the (disabled) block: proposed `limit_req` directives (OD-14). | Yes — exposure stays off |
| OD-2 | Three of its recommendations are now enforced by the code rather than left to the operator: the API refuses to start without an explicit `TWIN_ENV`; production refuses plain `http://` to the session authority unless it is a loopback address (the template now uses `https://`, with an optional private-CA bundle; verification cannot be disabled); production serves no `/docs`, `/redoc` **or `/openapi.json`**. Still to decide and to verify on the real host: bind address, port, access-log policy, the TLS termination in front of the authority. **Deployed environment: NOT VERIFIED — DEPLOYED ENVIRONMENT NOT INSPECTED.** | No for the code; yes for the deployment |
| OD-3 | A reviewer **role is no longer sufficient in production**: `TWIN_IDENTITY_REVIEW_GRANT=explicit` is the only value production accepts, and the list of granted subjects ships empty — nobody reviews in production until the owner names who does (or Weespas reports the capability `twin:identity_review` for an account, which it does not do today). No reviewer grant was created. Development keeps the role mapping, stated explicitly. | Yes — who reviews is the owner's to name |
| OD-4 | Unchanged: no automatic mode exists; every proposed match is reviewed. *(2026-12-04: decided by D-2 — see OD-4.)* | Yes |
| OD-5 | Unchanged: no production policy row. *(2026-12-04: decided by D-1 — see OD-5.)* | Yes |
| OD-6 | Unchanged: physical merge and split are refused without a reviewer admission policy. See OD-16 for the approval design. | Yes |
| OD-7 | The paired measurements were audited against their raw files (report §13): every figure reproduces; the measured candidate tree is byte-identical to commit `616a882`. New observation: registration throughput was bimodal across rounds (≈ 11.7 /s in rounds 1–7, ≈ 20.6 /s in rounds 8–10, on both sides) — the 4.4-day extrapolation is the median of that, 2.6 days at the faster mode. The API as hardened here was **not** re-measured. Targets T-1 … T-7 remain PROPOSED. | Yes — no target, no reference environment |
| OD-8 | Both labelling plans were recalculated (report §14). Neither sample size is sufficient as published: A's are the first point of a saw-tooth power curve (stable figures are ≈ 13 % larger; ≈ 30 % with an exact bound); B's have about 53 % power. Real-world accuracy: **NOT VERIFIED — APPROVED LABELLED DATA NOT AVAILABLE.** | Yes — no labelled data |
| OD-9 | Re-scanned (report §9). The gate itself was corrected (legacy entries, severity changes, incomplete scans, `--write-baseline`). `pillow` and `maplibre-gl` are unchanged: no compatible fixed release / owner decision. | Yes for the upgrades |
| OD-10 | The two working-tree fingerprints recorded in the gap closure were found to be weaker than described (a credential-shaped value on the same line was ignored) and were replaced by content-bound allowlists (`.gitleaks.toml`: one rule AND one file AND the exact text). They remain scanner exceptions for text that is not a secret — **not owner-approved**. The bandit ratchet still fails on the inherited pairs; the baseline was not regenerated. New: a suppression gate and inventory (OD-17). | No for the controls; yes for accepting the baseline |
| OD-11 | 32 more fresh-process runs, including forced garbage collection with memory debugging: none failed. The crash was in test 28 (both archived copies of the original log are byte-identical and show 27 completed tests). **NOT REPRODUCED — ROOT CAUSE UNRESOLVED.** | No (nothing to implement without a reproduction) |
| OD-12 | The gap is now pinned by a test (the API's read credential reads every dwelling row straight from the database) and a row-security design was prototyped and tested on a disposable database (report §7). The safest default available without the decision was implemented: **a real dwelling record is refused at registration** (only simulated records are accepted) until D-6 and OD-12 are decided. No migration was added. | Yes — the database-enforced separation needs the decision |

## OD-13 — The token contract between Weespas and its consumers

1. **Decision.** Whether to (a) add `iss` and `aud` claims to the tokens Weespas mints for other services and require
   them in each verifier; (b) give the twin API its own scope (and token) instead of accepting the InSAR telemetry
   token; (c) sign each service's tokens with its own key pair instead of the single `insar_jwt_*` pair; (d) make
   RS256 mandatory in production for downstream tokens (today a missing private key silently falls back to HS256
   with `SECRET_KEY`).
2. **Why.** Today (report §4): no token carries `iss`, `aud`, `iat`, `nbf`, `jti` or a type; one RS256 key pair signs
   the InSAR, commerce and (future) mobility tokens; what separates services is a scope string. The token the InSAR
   web client receives in a URL (`?wt=`) is accepted by the twin API — including reviewer writes for an account
   that may review. A minter bug, or anyone able to use the one private key, crosses every service boundary.
3. **Alternatives.** (i) keep the contract and rely on scope + session authority (today); (ii) staged claims
   migration: every verifier is told the expected issuer and audience and accepts their absence (implemented and
   tested in the twin API: `TWIN_JWT_ISSUER`, `TWIN_JWT_AUDIENCE`, `TWIN_JWT_REQUIRE_ISS_AUD=false`), then Weespas
   mints the claims, then — after the longest token lifetime (120 minutes) — verifiers require them; (iii) as (ii)
   plus a dedicated `twin_identity` scope and token route; (iv) as (iii) plus one key pair per audience.
4. **Recommendation.** (iii) now, (iv) when a key-management process exists. Order matters: a verifier that requires
   a claim before the issuer mints it refuses every session; a token that carries an audience a verifier was not
   told about is refused by the twin API by design.
5. **Consequences and risks.** Staying at (i): cross-service replay within the InSAR/twin pair is by design, and a
   leaked telemetry token of a staff account is a reviewer session until it expires or the session is revoked.
   Moving: a coordinated release of Weespas, Commerce, InSAR, Mobility and the twin API; a mis-ordered step is an
   outage, not a breach.
6. **Evidence needed to approve.** The trust matrix of report §4; the twin API's tests of all three stages; an
   inventory of every deployed verifier (the deployed environment was not inspected); a rollback plan.
7. **Blocked?** The global contract — yes. The twin API's side is implemented, tested and switched **off**.

**Corrected without waiting for this decision** (a verification defect, not a contract change): Weespas accepted any
correctly signed token whose scope was not on a two-entry deny-list — including an RS256 token with no scope — as a
full access token. It now accepts only what it mints as an access token (HS256, no scope). Report §4.

## OD-14 — Shared request limits for the twin API

1. **Decision.** The request rates the gateway enforces for `/twin-api/v1/` (per client address; a stricter rate for
   the decision endpoint), and whether a shared store (Redis) is to back application-level limits.
2. **Why.** The API runs as several processes; a counter in one process cannot enforce a shared limit. The API now
   has per-process backstops only (failed authentications per client address, decisions per reviewer) and says so.
3. **Alternatives.** (a) gateway `limit_req` only (proposed directives are in the disabled block of
   `deploy/insar-gateway.conf`: 20 requests/s per address, 30 decisions/minute — PROPOSED values); (b) gateway plus a
   Redis-backed limiter in the API keyed on the authenticated subject; (c) per-process backstops only.
4. **Recommendation.** (a) at exposure, (b) if reviewer traffic is ever routed through shared addresses (NAT).
5. **Consequences and risks.** (c) alone: with N workers the effective limit is N times the configured one, and
   expensive spatial queries are bounded only by the pool, the statement timeout and the query-size limits.
6. **Evidence needed.** A capacity measurement on the reference environment (OD-7); the gateway's real topology
   (which addresses the API sees: `TWIN_API_TRUSTED_PROXIES`).
7. **Blocked?** The rates — yes. The backstops are implemented and tested.

## OD-15 — Revocation for Mobility tokens

1. **Decision.** Whether Mobility keeps verifying tokens offline only, and if so with what maximum token lifetime —
   or consults the session authority like Commerce, InSAR and the twin API.
2. **Why.** Mobility checks a signature and a scope and nothing else: no introspection, no credential epoch, no
   session. A disabled account, a revoked session or a withdrawn eligibility keeps working until the token expires.
   No code in this repository issues Mobility tokens, so their lifetime is undefined; the verifier imposes no
   maximum. A Redis deny-list covers ride requests only.
3. **Alternatives.** (a) offline, with an enforced maximum lifetime in the verifier (for example 5–10 minutes) and
   the deny-list extended to every authenticated route; (b) introspection on every request (the Commerce client is
   the model; Weespas must add a `mobility` caller and secret); (c) introspection on connect and periodically for
   the long-lived event stream; (d) unchanged.
4. **Recommendation.** (b) for request/response routes, (c) for the event stream; until then (a).
5. **Consequences and risks.** (d): the revocation window equals the token lifetime nobody has defined. (b) adds a
   network call per request to a service designed for none.
6. **Evidence needed.** Who will mint Mobility tokens and with what lifetime; latency budget of the dispatch path.
7. **Blocked?** Yes — the authentication model of a service is not changed without its owner. Nothing in Mobility
   was modified; its suite was **NOT RUN** here (it needs the development key pair, which is absent from this
   checkout and was not generated).

## OD-16 — Second-person authorisation and audit policy for destructive identity operations

1. **Decision.** Whether a split, a physical merge or a retirement needs two people; who may be the second; how
   long security audit events are kept and where they are shipped.
2. **Why.** One reviewer's decision changes permanent identities. The database records who decided
   (`adjudication_request`, `identity_adjudication`); nothing requires a second person.
3. **Alternatives.** (a) one reviewer (today); (b) two-person rule for `split` and `physical_merge`: the first
   reviewer files a request, a second — a different subject, also granted — files an approval bound to the same
   evidence fingerprint; the worker applies only a request with a matching approval; (c) as (b) for every outcome.
4. **Recommendation.** (b). Proposed design (not implemented): an `adjudication_approval` table (request,
   approver subject ≠ requester, evidence fingerprint, authorisation evidence), INSERT-only for the reviewer
   credential; a database trigger on `identity_adjudication` refusing `applied` for the two outcomes without an
   approval; an API route `POST /v1/adjudications/{request_uid}/approvals`; both people in the lineage evidence.
5. **Consequences and risks.** (a): one compromised or mistaken reviewer session ends identities — bounded today
   by the refusal of both destructive outcomes while no reviewer admission policy exists (OD-6). (b) needs a
   forward migration and doubles reviewer effort for those outcomes.
6. **Evidence needed.** The reviewer staffing (OD-3); the expected volume of splits and merges (unknown without
   real data, OD-8).
7. **Blocked?** Yes. No second-person rule was introduced. What exists now: structured audit events for every
   refusal and every reviewer operation (logs, for detection), beside the durable database records.
   *(2026-12-05, M7 hardening: still no second-person rule, and none was designed further. Split and physical merge
   are refused until an authority is recorded (OD-6 note, migration `0017`). Retirement of an incorrect footprint
   (approved by D-1) and duplicate correction remain one-person operations: whether either needs a second person is
   THIS open decision. Duplicate correction is not reversible by `reinstate` — the Owner may want it covered.)*

## OD-17 — The suppressed static-analysis findings that predate M5.2

1. **Decision.** Who reviews the 72 findings that `# nosec` comments hid before M5.2 WS1 (36 of them without a
   stated reason), and by when.
2. **Why.** A suppression is invisible to the bandit ratchet. M5.2 WS1 added 39 (all reviewed in this work: 38
   retained with a rule and a reason, 1 removed by changing the code); the 72 older ones were never listed anywhere.
3. **Alternatives.** (a) review them file by file (dev/bench, ops/backup, twin/identity/importer.py, weespas
   scripts); (b) accept them as recorded; (c) leave them recorded and unreviewed (today).
4. **Recommendation.** (a), starting with `ops/backup` (it runs with backup credentials).
5. **Consequences and risks.** (c): unknown; one is HIGH severity (reviewed here: a `tarfile.extractall` of the
   repository's own `git archive` in a benchmark — low risk).
6. **Evidence needed.** `ci/security/nosec-inventory.json` (every pair, with its disposition).
7. **Blocked?** No — it is review work. The gate that keeps the number from growing is in place.

---

# Update — M5.2 WS1 final security closure (2026-11-30)

**Still nothing in this register is decided by engineering.** No entry is closed, renamed or merged; the text above is
unchanged. This update records what the final security closure changed technically, and adds OD-18 and OD-19.
Evidence: `ws1-final-security-closure-report.md` (same directory) and
`.ci-work/m5-2/ws1-final-security-closure/`.

| ID | What changed technically (the decision itself stays the owner's) | Still needs the owner? |
|---|---|---|
| OD-9 | **`pillow` is fixed, not accepted**: Weespas moved to Python 3.12 and Pillow 13.0.0 (the only release that fixes GHSA-xcvg-w56q-r89m); tornado 6.6.1; the twin lock's pytest 9.2.0. The dependency gate passes with nothing new; 44 baseline entries were removed as resolved. The other inherited runtime advisories (PyJWT 2.9.0, python-jose, starlette / fastapi, maplibre-gl, the Weespas frontend toolchain — 82 entries) are unchanged and still rest on the CI author's "ACCEPTED pending upgrade", **not on an owner approval** | Yes — the 82 inherited entries; and OD-19 |
| OD-10 | The bandit backlog was worked through finding by finding: 267 findings above the baseline → 46 fixed, 216 verified false positives with a reviewed suppression, **5 not closed** (OD-18). The ratchet baseline was not raised. The gitleaks exceptions are unchanged | Yes — OD-18; approval of the two secret-scan exceptions |
| OD-12 | The role-by-table privilege matrix was measured (85 relations × 6 roles; report §17): `twin_api`, `twin_reviewer` and `twin_worker` can each SELECT all 11 relations that hold or expose a dwelling record. A least-privilege design is recommended in the report. **No grant, policy or migration was changed** | Yes — the access policy |
| OD-14 | The per-process limits are now exact under concurrency (atomic admission; reservations for authentication attempts) and never fail open when their table is full. They are still per-process backstops; the gateway directives are still proposals; the route is still disabled | Yes — the shared limit and its rates |
| OD-17 | The review asked for here was carried out: the 72 inherited suppressions were read one by one (66 verified, 6 fixed in code — e.g. a git option-injection path and an unescaped manifest identifier in a benchmark); every suppression in the scanned tree now names its rule and reason, and the audit fails on any pair that is not `REVIEWED`. The record is `ci/security/bandit-closure-ledger.json` | Acknowledgement only: the dispositions are engineering conclusions, open to challenge — not risk acceptances |

## OD-18 — Changing `dev/scripts/download_m3_inputs.py` (the last five Bandit findings)

1. **Decision.** Whether the M3 input downloader may be modified by 4 lines of code and 5 comments.
2. **Why it is needed.** The file was to be preserved, and the edit was refused when attempted in this task; it is
   byte-identical to `d55b59e`. Five findings of the inherited backlog are in it, so `sast-bandit` still exits 1 on
   exactly three (file, rule) pairs. Two of the five are a real, low-severity weakness: `head_size()` (line 149)
   and `download_resumable()` (line 296) open URLs that remote responses name — the geoBoundaries API's
   `staticDownloadLink` and the hrefs of the CHIRPS directory index (`urljoin` keeps an absolute href's scheme and
   host) — with no scheme check, so a hostile or compromised response could point the tool at `file://` or `ftp://`.
   The other three are false positives (a Retry-After header that does not parse falls through to the computed
   backoff; `random.uniform` is retry jitter; `fetch_bytes` is only called with https constants).
3. **Alternatives.** (a) apply the prepared patch
   (`.ci-work/m5-2/ws1-final-security-closure/…/evidence/owner-decisions/PROPOSED-download_m3_inputs.patch`: one
   http/https check in `make_request()`, which all three `urlopen` calls go through, and five `# nosec B###: reason`
   annotations; verified on a scratch copy: 0 findings); (b) annotations only, without the check — the two real
   findings would then be suppressed, not fixed (not recommended); (c) leave the file and accept that the SAST gate
   fails on it; (d) record the three pairs in the bandit baseline — that is raising the baseline to pass the gate
   and was not done.
4. **Recommendation.** (a). Behaviour is identical for every URL the tool legitimately fetches (all are https).
5. **Consequences and risks.** (a): the file's bytes change (nothing records its checksum: M3 provenance refers to
   its log and lock names only); the M3 QA suite must be re-run. (c): the gate stays red and the scheme weakness
   stays.
6. **Evidence needed.** The patch; the M3 QA suite after applying it.
7. **Blocked?** Yes — D8 / D9 of the final security closure stay BLOCKED on this alone.

## OD-19 — The Weespas production runtime (Python 3.12)

1. **Decision.** Move the deployed Weespas (API and Celery workers) to Python 3.12 together with this lock.
2. **Why it is needed.** `weespas/requirements.txt` now pins Pillow 13.0.0, which does not install on Python 3.10.
   CI and the lock are on 3.12 (`ci/lib.sh pe_python_version`); the other services stay on 3.10. A deployment that
   keeps Python 3.10 cannot install this lock — it fails at install time, it does not run with the old Pillow
   silently.
3. **Alternatives.** (a) deploy Weespas on Python 3.12 (recommended; 3.12 receives security fixes until 2028-10);
   (b) Python 3.11 (also satisfies Pillow 13; shorter support); (c) keep 3.10 and Pillow 12.3.0 — reopens one HIGH
   and 42 other advisories.
4. **Recommendation.** (a).
5. **Consequences and risks.** Verified here: the full Weespas suite and the Weespas-PostgreSQL suite on 3.12 with
   every other pin unchanged; flower, celery, uvloop and httptools import. **Not verified:** the deployed
   environment, production process managers, any host-level package that assumes 3.10.
6. **Evidence needed.** A staging deployment on 3.12; the suites above.
7. **Blocked?** The code and CI are done; the deployment is the owner's / operations' action.

---

# Update — M5.2 WS1 final security hardening and Bandit closure (2026-11-30)

The text above is unchanged. Evidence: `ws1-bandit-closure-report.md` (same directory) and
`.ci-work/m5-2/ws1-final-security-closure/m5-2-ws1-bandit-closure-d3539c2/`.

| ID | What happened | Still needs the owner? |
|---|---|---|
| OD-18 | **Resolved by the owner's brief for this task**, which authorised modifying `dev/scripts/download_m3_inputs.py` for the security remediation. Option (a)'s patch was not applied; a stricter fix replaced it: HTTPS-only exact-host allowlist, validated redirects (max 5), resolved-address checks, a 10 s connect / ≤ 30 s read inactivity timeout, per-source size limits. Result: 4 findings fixed, 1 reviewed suppression (B311 retry jitter); `sast-bandit` exits 0; M3 QA 58 pass | No |
| OD-10 / OD-17 | One suppression added: `dev/scripts/download_m3_inputs.py` B311 (count 1, `REVIEWED`), with a test | Acknowledgement, as for the others |
| — | Behaviour changes the operator should know: the downloader no longer uses environment proxies, and `--timeout` defaults to 30 s (maximum 30). The CHIRPS per-file limit (12 MiB) is derived from the raster dimensions, not from an observed file (`data.chc.ucsb.edu` unreachable); confirm it once the host is reachable | Awareness |

No other entry was decided, closed or changed.

---

# Update — M5.2 WS1 acceptance verification (2026-11-30)

The text above is unchanged. Evidence: `ws1-bandit-closure-report.md` §16 and
`.ci-work/m5-2/ws1-final-security-closure/m5-2-ws1-acceptance-0524a6b/`.

**Identifier note.** `D13` is not an entry of this register. It is deliverable 13 of the final-security-closure
acceptance matrix (`ws1-final-security-closure-report.md` §19: "database access matrix and all unresolved owner
decisions recorded"), and it points to the OD-12 packet. OD-12 is the owner decision. The two are not
interchangeable.

## OD-20 — Environment-proxy support for the M3 input downloader

1. **Facts.** Until `d3539c2` the downloader honoured `HTTPS_PROXY`, `HTTP_PROXY` and `NO_PROXY` implicitly, through
   urllib's default opener. This was measured; it was never documented. Since `0524a6b` it never uses a proxy.
   Every connection goes to the validated address of an approved host, so the address (SSRF) checks and TLS
   verification apply to the real destination. No checked-in workflow, CI script, deployment template, env example
   or document sets or requires an outbound proxy.
2. **Decision.** Whether running the downloader on a network that only allows outbound traffic through a proxy is a
   supported operation.
3. **Alternatives.**
   - (a) Keep "no proxy" (current). On such a network the downloader fails with connection timeouts.
   - (b) Add an explicit, opt-in HTTPS `CONNECT` proxy setting. The client keeps the scheme, port, exact-host and
     redirect checks, and verifies TLS end to end against the host name. The resolved-address checks move to the
     proxy, which must then be **trusted** to refuse loopback, private, link-local and metadata destinations.
   - (c) Re-enable urllib's default environment-proxy behaviour. **Not recommended:** it would also route plain-HTTP
     and redirect traffic through settings the policy does not see.
4. **Recommendation.** (a) until a proxy-only network is actually needed; then (b), with the proxy's destination
   filtering verified.
5. **Blocked?** No. No configured environment depends on a proxy.


---

# Update — engineering-phase directive (2026-11-30): what is settled, and what is still the owner's

The owner's directive of 2026-11-30 **settles** five matters. They are recorded here so that no later document treats
them as open:

| Settled | How | Where recorded |
|---|---|---|
| Development and verification are **local only**; GitHub is the remote and backup only | the absence of hosted CI is **not** a development blocker, and no document asks for billing to be resolved | root `README.md` §Development policy; `ci/README.md` |
| **Rainfall providers: TAMSAT 3.1 and NASA GPM IMERG V07B**; CHIRPS is not a dependency | ADR-0013 | `dev/rainfall/README.md`; migration 0011 |
| **Real-world matching accuracy and performance evaluation follow the software engineering phase** | it is sequenced, not cancelled: it needs independently labelled data and approved targets | root `README.md`; `engineering-acceptance-register.md` §Deferred |
| **Weespas becomes an adaptive, multi-purpose data-contribution platform** (principle) | ADR-0014, requirements ADC-01 … ADC-12 | ADR-0014; `weespas/README.md`, `weespas/STATE.md` |
| Measurable acceptance criteria for every engineering requirement | the engineering acceptance register | `engineering-acceptance-register.md` |

**Consequence for D-2, D-3, D-11, OD-4, OD-7 and OD-8.** These remain owner decisions, but they belong to the
**real-world evaluation phase**:
- matching thresholds and automatic merging;
- the reference sample and its labelling;
- approved performance targets.

They no longer block the software engineering phase. Their safe defaults stay in force: every match is reviewed,
nothing is merged automatically, and every target is PROPOSED.

> **Correction, 2026-12-04.** D-2 and OD-4 left this list: **D-2 — APPROVED, 4 December 2026** — automatic matching
> is authorised now, in the engineering phase. What stays in the real-world evaluation phase is the *evaluation*
> (**D-3 — DEFERRED**, OD-8) and the performance targets (D-11, OD-7). "Every match is reviewed" is superseded where
> the automatic mode operates; "every target is PROPOSED" stands — no numeric threshold was approved; two existing
> identities are still never merged without a reviewer.

## Still the owner's — review of each outstanding decision

Each entry gives:
- **Issue:** the question to decide.
- **Why it matters:** its consequence.
- **Options**, with their consequences.
- **Recommendation.**
- **Continues meanwhile:** engineering that proceeds without the decision.

Nothing here is decided by engineering.

| ID | Issue | Why it matters | Options → consequences | Recommendation | Continues meanwhile |
|---|---|---|---|---|---|
| **OD-12** (with D-5, D-6) | Who may read dwelling-level records at the **database** level | `twin_api` can read every dwelling row directly. The API hides them; the database does not (pinned by `test_database_privilege_boundary.py`) | (a) application-only enforcement for a pilot → simplest, but a stolen read credential exposes dwellings; (b) row-level security on the dwelling tables (prototype tested, not shipped) → closes the gap; one migration and a role change; (c) separate schema → strongest, larger change | **(b)** before any real dwelling data is loaded | everything; real dwelling records stay refused at registration |
| **OD-9** | 82 inherited dependency advisories carry the CI author's `ACCEPTED pending upgrade` dispositions | an approval by the person who wrote the gate is not an owner approval | (a) approve them as they are → recorded acceptance; (b) require upgrades by service, on a schedule → engineering work per service; (c) leave them unapproved → the gate passes, but the risk is not owned | **(b)**, with (a) for advisories that have no fix | every gate passes today; upgrades can be planned per service |
| **OD-19** | Deploy Weespas on Python 3.12 | Pillow 13.0.0 (the fix for a HIGH advisory and 42 others) does not install on 3.10. A 3.10 deployment fails at install time | (a) 3.12 → supported until 2028-10; verified locally; (b) 3.11 → shorter support; (c) stay on 3.10 with Pillow 12.3.0 → reopens the advisories | **(a)** | all local work; the deployment environment has not been inspected |
| **OD-20** | May the M3 downloader run behind an outbound proxy | it no longer uses environment proxies. No checked-in configuration needs one | (a) no proxy (current); (b) an explicit HTTPS `CONNECT` proxy that the proxy itself must trust for address filtering; (c) urllib's environment proxies → not recommended | **(a)** until a proxy-only network exists | everything (the rainfall client follows the same rule) |
| **OD-21 (new)** | Where the adaptive data-contribution platform (ADR-0014) is built | it must be traceable to a milestone with scope and criteria; no milestone number may be invented | (a) extend **M13** (credentials, evidence workflow) with ADC-01 … ADC-07 and ADC-10, put ADC-08 … ADC-11's first use (reference data, calibration) in the real-world evaluation phase, and put production operation in M16 → no new milestone; (b) a dedicated workstream → clearer ownership, roadmap change | **(a)** | requirements and criteria are recorded; nothing is built before the milestone starts |
| **D-1 / OD-5** | The production admission policy: which candidates may become permanent identities | without a policy row no real candidate is admitted; with a careless one, wrong identities are minted permanently | (a) no policy (current) → no real identities; (b) single-source admission above a confidence floor → identities for well-evidenced buildings, review for the rest; (c) broader → more identities, more risk | (b) once D-3's reference sample exists | all software; registration is fully implemented and tested on synthetic runs |
| *↳ 2026-12-04* | **DECIDED — D-1 APPROVED, 4 December 2026** | one qualifying source (Google, Microsoft, project-held) is sufficient; no confidence floor; D-3 is not a precondition | implemented by migration `0015` (12 §14.1) — neither (a) nor (b) as worded | — | the full-scale registration (data population) follows the engineering phase |
| **OD-1 / OD-2 / OD-14** | Exposure of the twin API beyond the internal network, its boundaries, and the gateway rate limits | the API is cleared for nothing yet; per-process limits are backstops only | (a) internal only (current); (b) expose behind the gateway with the proposed `limit_req` rates after D-4 → reviewer access from outside | (a) until D-4 and OD-12 are decided | all; the gateway block exists, disabled |
| **OD-3** | Who holds the review grant in production | production requires an explicit grant, and nobody is named | name the reviewers / an operating role | name at least two reviewers (needed for OD-16) | all; tests use test reviewers |
| **OD-6 / OD-16** | Physical merges and splits: who authorises them, and whether a second person must confirm | they change identities permanently | (a) refused (current); (b) one reviewer; (c) two-person rule | (c) | all |
| **OD-13** | The token contract: `iss` / `aud`, a twin scope, one key per service | the verifier side exists, switched off | switch it on with a key-rotation plan, or keep today's tokens | switch on before external exposure | all |
| **OD-15** | Revocation for Mobility tokens | Mobility verifies offline: a signed-out session's token works until it expires | (a) session-authority check like Commerce and InSAR (engineering work; one round trip per request); (b) short token lifetime; (c) as is | (a) before Mobility handles real rides | all other work |
| **D-4** | Licence review of the footprint sources (and of the M3 and rainfall sources: distribution pending) | nothing may be shown or exported outside internal engineering before it | legal review | complete it before any exposure (OD-1) | all internal engineering |
| **OD-10 / OD-17** | Acknowledge the secret-scan exceptions and the 335 reviewed `# nosec` suppressions | they are engineering conclusions, not owner acceptances | acknowledge / ask for changes | acknowledge | all |
| **OD-11** | The M3 QA native crash (once, 2026-11-28; not reproduced in 80+ runs) as a known risk | an unexplained crash in a QA tool | accept as monitored, or fund a dedicated reliability task | accept as monitored; the CI step prints the stack of any recurrence | all |
| **D-7, D-12** | Confirm the M5.1 database rules (an identity only through an admission; sealed evidence) | they are on; confirmation makes them policy | confirm / relax | confirm | all |
| **D-8, D-9** | A separate identity-writer role; which run is current | operational design | per each entry in `m5-1/owner-decisions.md` | as recommended there (D-8 split, D-9 explicit activation) | all |
| ~~D-10~~ | The destination of the full-scale M5.1 population | — | **deferred until that population is scheduled** (owner sequencing direction of 2026-12-01: the full-scale population follows the engineering phase). Not an engineering-phase blocker; not asked now | reassessed from evidence when the population is scheduled (`m5-1/owner-decisions.md` D-10, item 7) | all |
| **IMERG credentials** (not a policy decision) | a NASA Earthdata Login account for the project, with the GES DISC application approved | without it no real IMERG granule can be downloaded (ADR-0013) | create the account / decide whose account it is | create a project account; keep its credentials out of the repository (`~/.netrc`, mode 600) | everything; IMERG is tested against a local server |

---

# Update — platform privacy directive of 2026-12-01 (OD-12 state; OD-22 … OD-25 added)

Still nothing is decided here. The owner directive of 2026-12-01 established the
[Weespas platform privacy and data-access policy](../../privacy/README.md) as a cross-cutting engineering requirement
(not a milestone) and asked for the decisions it needs to be recorded with options. This update records what
engineering did without a decision, and the four decisions the policy adds.

## OD-12 — state on 2026-12-01: OPEN (not approved). The prohibition now holds in the database; the read gap does not

| | Before | Now |
|---|---|---|
| A real dwelling record can be created | refused by `register_unit` (application only): a holder of the `twin_worker` credential could insert one with SQL | **refused by the database for every caller** (migration `0012`, `trg_asset_real_dwelling_gate`; a guard of the role model, so a database without it is reported as not ready). No runtime credential can disable it. Tested with direct SQL, `COPY`, every real origin |
| A dwelling row can be read by `twin_api`, `twin_reviewer`, `twin_worker` straight from the database | yes (pinned `KNOWN_GAP` test) | **yes — unchanged.** No grant, policy or schema object about reading was changed: that is the decision |
| Explicit outcome for every actor and operation | spread over several tests | one access matrix test (`twin/tests/test_dwelling_access_matrix.py`) and [`privacy/access-matrix.md` §1](../../privacy/access-matrix.md) |

Why this much and no more: refusing real dwelling records is the safe default both registers already state, and the
policy requires it to hold at the database level; it chooses nothing about access. Who may read is the owner's.

**The decision, restated for approval** (unchanged in substance from the review above):

| Option | What is built | Consequences |
|---|---|---|
| (a) Application-only enforcement for a pilot | nothing | simplest; a stolen `twin_api` credential, a SQL console or a backup restore to a wrong role reads every dwelling; contradicts policy §2.8 ("hiding in the interface is not sufficient") — and real dwelling records stay refused by `0012` until it is replaced, so a pilot would still need a migration |
| **(b) Row-level security on the dwelling-bearing tables — recommended** | one forward-only migration: policies with `FORCE` on `asset`, `asset_registration`, `asset_hierarchy`, `asset_geometry_version`, `attribute_assertion`, `asset_xref`, `wsp_identity_ledger`; a reviewer read through an audited `SECURITY DEFINER` function (the audit row and the read in one transaction); `SELECT` on `restricted_access_audit` revoked from `twin_reviewer`; start-up credential check extended; the `KNOWN_GAP` test replaced by the prototype's assertions; the API's reviewer path changed to call the function | closes all eleven read paths (prototype measured on PostgreSQL 14, incl. the owner-owned views); public rows unaffected; one more round trip per reviewer read (baseline in the acceptance register); `twin_backup` keeps `BYPASSRLS` |
| (c) A separate schema (or database) for restricted records | new schema, moved tables, new credentials | strongest separation; largest change; foreign keys across the boundary need redesign |

**Sub-decisions that (b) needs from the owner:** which roles may read a restricted row at all (recommended:
`twin_worker` for writing, the audited function for a granted reviewer, nobody else); whether a second person must
approve a restricted read (OD-16); who may read the audit trail; how long audit rows are kept (OD-24, R-09); whether
the *existence* of a dwelling record is itself restricted (today: yes — not disclosed).

**Also required before a real dwelling record:** the DPIA (D-6), and D-5 (what a dwelling record may be and who may
own or represent it). Approval of OD-12 alone does not lift the gate.

**Exact approval needed:** "Option (b) is approved, with readers = …, second-person approval = yes / no, audit
readers = …" — or another option. Engineering then implements the migration and the independent tests, and only then
replaces `0012`'s gate.

**Continues meanwhile:** everything on synthetic units. Real dwelling records stay refused, now by the database.

## OD-22 — Formal status of the platform privacy policy, and where its Weespas and Commerce work is scheduled

1. **Issue.** The policy is the engineering direction. It has not been reviewed by counsel or formally approved as a
   legal or contractual policy, and the roadmap has numbered milestones for the digital twin only: the Weespas
   (accounts, contact, staff, lifecycle) and Commerce privacy requirements have a work area but no scheduled slot.
2. **Affected.** Every requirement marked `GAP` or `FUTURE` for Weespas and Commerce in the
   [traceability record](../../privacy/privacy-traceability.md); user-facing terms; the legal basis per purpose.
3. **Options.** (a) approve the policy as engineering direction now, legal review later, and schedule each gap in the
   work area that owns it when that area is next changed → no roadmap change, gaps close opportunistically;
   (b) the same, plus a named owner and an order for the open gaps (recommended order: PRIV-STAFF-03 audit and
   exceptional access, PRIV-OWN-03 sharing settings, PRIV-OWN-04 export, PRIV-RET-02 retention jobs) → predictable,
   still no new milestone; (c) wait for the legal review before any of it → slowest; the gaps stay open.
4. **Recommendation.** (b).
5. **Proceeds independently.** The traceability record, tests that pin the present behaviour, and the dwelling work.
6. **Approval needed.** The option; the accountable owner per requirement group; who performs the legal review.

## OD-23 — Exceptional (privileged) access to confidential data, and the audit record behind it

1. **Issue.** The policy requires exceptional access to have a recorded reason, minimum scope, approval, a time
   limit and an audit trail. Today: staff read every user's phone and email; an administrator changes any listing,
   reads every account and hard-deletes accounts — none of it recorded (Weespas has no general audit record). The
   twin has reason + audit for dwellings, with no approval step and no time limit.
2. **Affected.** `weespas/routers/staff.py`, `admin.py`, `verify_property_ownership`; any future support access to
   Commerce finances; twin dwelling reads (OD-12, OD-16).
3. **Options.** (a) audit only: a durable, append-only record of every privileged read and change, no approval step →
   smallest change, accountability after the fact; (b) audit **and** a break-glass grant (reason, approver, expiry)
   for the confidential categories (shop finances, private documents, dwellings, bulk contact data) → matches the
   policy; needs an approver role and a small workflow; (c) remove the access entirely → breaks support work.
4. **Recommendation.** (a) first — it removes the "unaudited" problem and is needed by (b) anyway — then (b) for the
   confidential categories. An append-only audit table belongs with the existing append-only guards
   (`notification_audit`, `payment_ledger`).
5. **Proceeds independently.** Design and the tests; nothing is removed from staff or administrators meanwhile, and
   no new bypass is added.
6. **Approval needed.** The option; who approves an exceptional access; the default expiry; who may read the audit
   record.

## OD-24 — Category-specific retention periods and the inactivity review

1. **Issue.** The policy proposes an inactivity **review** after 24 months. It is not a deletion deadline, and the
   periods per category need the owner's and counsel's approval. The earlier provisional twin table (06 §5) says
   "account and contact: while active + 12 months".
2. **Affected.** Every stored category: [`privacy/retention-schedule.md`](../../privacy/retention-schedule.md).
3. **Options.** (a) approve the recommended schedule (accounts: review at 24 months, then a 90-day grace period;
   financial, tax and audit records 7 years and never removed by inactivity; analytics 13 months then anonymised; …);
   (b) approve with other periods per category; (c) keep everything until a legal review → no deletion risk, growing
   exposure and no answer to an erasure request beyond the present account delete.
4. **Recommendation.** (a) after counsel confirms the statutory periods it cites.
5. **Proceeds independently.** The data inventory and the design of audit-safe deletion. **No deletion or
   anonymisation job is written or run before approval.**
6. **Approval needed.** Each period; the grace period and notification of the review; the legal references.

## OD-25 — Contact disclosure and what a role or a publication reveals

1. **Issue.** Five present behaviours disclose contact or business information by rule rather than by the person's
   setting: staff see every user's phone and email (no job scope); a listing's exact location and street address are
   revealed to any signed-in user inside an entitlement window; a viewer's phone reaches a shop owner when the viewer
   follows the shop (Weespas sends the phone to Commerce unconditionally; Commerce filters); an agent's business phone
   and email are public; and a WeStock-listed shop shows its full credit profile to signed-in users.
2. **Affected.** PRIV-STAFF-01, PRIV-DEF-02, PRIV-SHOP-07, PRIV-DEF-05, PRIV-SHOP-04.
3. **Options, per behaviour.** Keep as a documented product rule with its lawful basis recorded; or add the person's
   explicit, revocable setting (default private) and enforce it at the source; for staff, add job-specific scopes on
   the existing `staff` role (customer support, property verification, moderation, commerce support, privacy
   administration) rather than new global roles.
4. **Recommendation.** Explicit settings for the viewer's phone and for the reveal of a private owner's address;
   job scopes for staff; agents' business contact and a listed shop's published figures confirmed as intended
   publication, with the published field list written down.
5. **Proceeds independently.** Nothing is changed in these behaviours without the decision — they are business rules;
   tests that pin them exist.
6. **Approval needed.** Per behaviour: rule or setting; for staff: the list of scopes.

| ID | Decision | Depends on | Safe default in force |
|---|---|---|---|
| OD-12 | Database-level read restriction for dwelling records | D-5, D-6 | real dwelling records refused **by the database** (migration 0012); synthetic units only |
| OD-22 | Formal status of the privacy policy; scheduling of the Weespas / Commerce privacy work | counsel | policy applied as engineering direction; gaps recorded, not hidden |
| OD-23 | Exceptional access and the audit record | OD-3, OD-16 | no new bypass; existing privileged reads unchanged and recorded as gaps |
| OD-24 | Retention periods and the inactivity review | counsel | nothing is deleted automatically |
| OD-25 | Contact disclosure rules and staff scopes | OD-22 | present behaviour unchanged and documented |

---

# Update — owner directive of 2026-12-02 (privacy alignment; document sharing; D-12 and OD-12)

The directive *"Long-term stable environments, D-12 privacy policy alignment and CI operational verification"* states
that the project's privacy decisions are established, clarifies how owners share building documents, and asks that
identifiers be verified from the records. What the records say, and what was done:

## D-12 and OD-12 are two different entries

| | **D-12** (M5.1 register, [`m5-1/owner-decisions.md`](../m5-1/owner-decisions.md)) | **OD-12** (this register) |
|---|---|---|
| Subject | sealing of completed import evidence, and the guard on source-record (`srk1:`) cross-references | database-level read restriction for dwelling-level records of the twin |
| A privacy decision? | no — evidence integrity | yes |
| Implemented | yes: migration `0008` (both rules on; they bind the owner role too) | the *prohibition* on real dwelling records: yes (migration `0012`). The *read restriction*: no |
| Status after the directive | **established** — recorded as such in the M5.1 register; no longer listed as open | see below |

## OD-12 — state on 2026-12-02

Unchanged in the database: real dwelling records are refused by the database; `twin_api`, `twin_reviewer` and
`twin_worker` can still read the (synthetic) dwelling rows with SQL; the API hides dwelling records from
non-reviewers and audits reviewer reads. No option of the 2026-12-01 packet was applied — none was named.

What the directive changes is the frame of the decision, and engineering records it rather than acting on it:

- the owner states that building and dwelling **information** (layouts, floor plans, the arrangement of dwellings,
  structural characteristics) is *not* automatically private, that its owner chooses who sees it, and that a database
  restriction is not to be assumed appropriate "without establishing what the owner has chosen to make available";
- the 2026-12-01 packet recommended row-level security on **every** dwelling-bearing row (option b) — a blanket
  restriction. Under the clarification that recommendation is too broad as written: what must stay protected is
  personal information and genuinely restricted records, not structural dwelling information the owner shares;
- the twin's dwelling records today hold structural attributes only (level, unit label, geometry) and refuse personal
  attributes; owner-shared documents live in Weespas (PRIV-PROP-02), not in the twin.

**The one decision that remains under OD-12** (precise form): *when real dwelling-level records are admitted to the
twin, is a dwelling record (a) visible like any other building structure unless its owner restricts it, (b) visible
according to a per-record owner choice carried from Weespas (public / private / interested users only), or
(c) restricted as today?* — and, for whichever rows remain restricted, the database-level enforcement of the
2026-12-01 packet applies to those rows only. Until that is answered: nothing changes — no restriction is added and
none is removed; real dwelling records stay refused (D-6, the DPIA, is still required).

## Document sharing — established by the directive, implemented

Per uploaded document the owner chooses **public**, **private** or **interested users only**; interested-users-only
counts as available to users; the owner is told the consequences before confirming; a floor plan should be available
four of its first six months; a floor plan never made available in those six months is deleted after six months.
Policy text: [privacy README §2.3](../../privacy/README.md). Implementation and tests:
[traceability PRIV-PROP-02](../../privacy/privacy-traceability.md), [access matrix §1b](../../privacy/access-matrix.md),
[retention schedule R-13](../../privacy/retention-schedule.md).

## OD-26 — Document sharing: details the directive leaves open

Each is implemented in the most conservative way found, in one place, so the owner's answer is a small change.
None of them blocks the feature.

| # | Detail | Implemented meanwhile | Where | Needed from the owner |
|---|---|---|---|---|
| a | Who counts as an **interested user** of a listing | a signed-in user who has **saved the listing** (favourite) or holds an **active location unlock** for it — the two existing ways a user shows interest in a listing. There is no other interest record in the application (contact-form submissions carry no account) | `property_document_service.is_interested` | confirm, or name the condition (for example: only users who unlocked the location; only users the owner approved) |
| b | **Reminder timing** | two configurable lead times: a warning when the four months are about to become unreachable (7 days before the last possible start), and a warning before the deletion date of a never-available floor plan (30 days). Inbox notifications only | `property_document_availability_warning_days`, `property_document_deletion_warning_days` | confirm or change the two numbers; say whether another channel (SMS, email) is wanted once those exist |
| c | What happens when a floor plan **was available, but for less than four months** | the owner is told once, at the end of the six months; nothing is deleted and no choice is changed | `property_document_tasks._process` rule 2 | whether any further consequence applies |
| d | Whether the four-month / six-month rules apply to **other document kinds** (building plans, other documents) | no: availability is recorded for all kinds, but the expectation, the warnings and the deletion apply to floor plans only | `KIND_FLOOR_PLAN` in the sweep | yes / no per kind |
| e | How **fragmented availability** adds up to "four months", and where the six months start | total available time ≥ the length of the first four calendar months after the upload; the six months start at the upload and are not restarted by a change of choice | `property_document_service.required_available`, `availability` | confirm |
| f | **Listing photos and videos** | unchanged: public with the listing, as before. The three-way choice applies to the new document store | `routers/media.py` (untouched) | whether existing photo / video uploads should get the same per-item choice |
| g | **Administrator access** to a private document | none (no bypass); an administrator who needs one has no path today | `can_access` | covered by OD-23 (exceptional access with a record) — no separate decision |

| ID | Decision | Depends on | Safe default in force |
|---|---|---|---|
| OD-12 | Which dwelling-level records of the twin are restricted, given owner-controlled sharing; database enforcement for those | D-5, D-6 | real dwelling records refused by the database; synthetic units only; API restriction unchanged |
| OD-26 | Details of document sharing (a – g above) | — | the conservative reading above, implemented and tested |

---

# Update — reconciliation of 2026-12-02 (audit integrity, decisions, advisories, runtimes)

Assignment *"Property document audit integrity, policy and security reconciliation, dependency lifecycle remediation
and whole-application verification"*. Earlier handovers listed four items as "needing the owner". Each was
re-examined against the policy, this register, the code and executed tests. The text above is unchanged; this section
records what each item is **now**. Evidence: [engineering acceptance register §10](../engineering-acceptance-register.md).

| # | Item as it was reported | What the records and the tests establish | Status now | Owner action |
|---|---|---|---|---|
| 1 | "Triage of three security advisories" | They were not three independent decisions and not all needed one: each advisory was verified against the resolved version and the code that uses the package, and remediated where a supported fixed release exists ([`ci/SECURITY_BASELINE.md`, status of 2026-12-02 (second entry)](../../../ci/SECURITY_BASELINE.md)) | **Incorrectly reported as an owner decision** — engineering triage and remediation, done | none, except where that entry names a remaining exception |
| 2a | OD-26 a — who is an "interested user" | Established by the owner (this assignment, §8.1): *a signed-in user who has saved / favourited the listing, or holds an active location reveal / unlock entitlement for that listing* — either one. Policy §2.3 gives the same example. Implemented in one function (`property_document_service.is_interested`) and tested for both paths, for another listing, for a removed favourite and for an ended unlock window — the last now also against the real entitlement store, not only a stand-in | **Decided and implemented** | none |
| 2b | OD-26 b — the two reminder lead times (7 days; 30 days) | No approval is recorded anywhere: this register calls them "implemented meanwhile", `core/config.py` calls them "defaults awaiting the owner's confirmation". The mechanism is implemented and tested (daily schedule, one notification per reminder, a failed document retried by the next run, the consequences stated in the text) | **Genuinely open — the two numbers only** | confirm 7 and 30, or give other values (two settings; no code change) |
| 3 | OD-12 — "the restated decision" | See below | prohibition, API restriction and "no personal attribute": **decided and implemented**; scope of a database read restriction: **open, and not due** until real dwelling records are to be admitted | none now |
| 4 | "Whether to schedule the InSAR and Mobility migration away from Python 3.10" | Not a product or architecture decision: 3.10 is end-of-life, the maintenance objective already authorises the move, and nothing in the applications prevents it | **No longer applicable as a decision** — carried out (acceptance register §10) | none |

## OD-26 a — recorded as established

The interested-user rule is no longer listed under "details the directive leaves open". OD-26 keeps its other rows
(b: the two lead times; c – g as written above). The rule must not be narrowed (for example to unlock only, or to
both conditions) or widened without a new owner decision.

## OD-12 — what is settled and what is not (D-12 remains a different entry: M5.1 evidence sealing, established)

| Part | Authoritative source | Implementation | Executed evidence | State |
|---|---|---|---|---|
| No real dwelling-level record is admitted until the access policy is approved, implemented and tested, and the DPIA (D-6) is complete | [privacy policy §5](../../privacy/README.md), "Rule in force" | twin migration `0012`, `trg_asset_real_dwelling_gate` (a guard of the role model) | `twin/tests/test_database_privilege_boundary.py`, `test_dwelling_access_matrix.py` | **decided, implemented, verified** |
| The API does not disclose a dwelling record without an explicit grant, a stated reason and an audit row | policy §5; PRIV-DWL-01 | `twin/api/app.py` `_restricted_gate` | `test_dwelling_access_matrix.py`, `test_twin_api_hardening.py` | **decided, implemented, verified** |
| A dwelling record carries nothing about a person | policy §2.3 (owner clarification of 2026-12-02); PRIV-DWL-04 | `twin/identity/hierarchy.py` refuses personal attributes | `test_property_hierarchy.py` | **decided, implemented, verified** |
| Structural building and dwelling information is not private merely because it describes a dwelling; its owner chooses who sees it | policy §2.3 (owner clarification of 2026-12-02) | owner-shared documents live in Weespas (PRIV-PROP-02), not in the twin | Weespas property-document suites | **decided, implemented** |
| Whether, and for which rows, the twin's service credentials are restricted from reading dwelling rows **in the database** | not established: the 2026-12-01 packet *recommended* row-level security on every dwelling-bearing row; the clarification of 2026-12-02 says a blanket restriction is not to be assumed | none (table-level `SELECT`, pinned by `test_KNOWN_GAP_…`); the rows that exist are synthetic and structural | the pinned test | **open — falls due when real dwelling records are to be admitted** (with D-5 and D-6) |

Consequence for the records: the earlier label "PRIV-05 — FAIL against the policy target" measured the database
against the 2026-12-01 *recommendation*, which was never approved and which the clarification of 2026-12-02 narrowed.
Against the approved policy as it stands there is no failing requirement today: no real dwelling record exists or can
be created, and the readable rows hold no personal information. It stays a recorded, pinned gap with an open decision
behind it — not a current engineering failure, and not a question the owner is asked now. No restriction was added and
none was removed.

## New — what a deleted account's payment-ledger rows become (found while guarding the document history)

Confirmed defect, older than this work: on PostgreSQL **no user row can be deleted**. `payment_ledger.user_id` is
declared `ON DELETE CASCADE` (deleting the account would delete its ledger rows) while the ledger's append-only guard
is a statement-level trigger that refuses every `DELETE` — and PostgreSQL runs the cascade's `DELETE` for every
deleted user, whether or not that user has a ledger row. The administrator's delete, an approved deletion request and
the `feeds.purge_user` task therefore all fail on PostgreSQL (they pass on SQLite, where the suites that cover them
run). Reproduced on the unchanged tree and pinned:
`weespas/tests/postgres/test_property_document_events_guard.py::test_KNOWN_GAP_any_account_deletion_is_refused_by_the_payment_ledger_guard_not_by_this_one`.

The two declarations contradict each other, and choosing between them is a retention decision (OD-24; retention schedule R-05 —
recommended, not yet approved: ledger rows "retained … subject pseudonymised where the law allows"), not an
engineering one:

| Option | Effect |
|---|---|
| (a) keep the ledger rows and detach them from the account (`user_id` nullable, `ON DELETE SET NULL`, the guard letting exactly that change through — the mechanism now used for the document history's actor reference) | an account can be erased; the payment record stays, without the link to the person |
| (b) refuse to delete an account that has settled payments; allow the others (a row-level guard, the foreign key `RESTRICT`) | payment evidence keeps its link; such accounts can only be deactivated until the retention period ends |
| (c) leave as is | no account can be deleted on PostgreSQL |

Recommendation: (a), consistent with the recommended schedule ("financial records … never removed by inactivity")
and with erasure of the person's link. Nothing was changed in the ledger, its guard or the deletion routes.

---

# Update — Commerce workstream M7 – M13 (2026-12-04)

The Project Owner directed on 2026-12-04 that Commerce be developed as a first-class workstream **distributed across
M7 – M13**; the distribution is [15 — Commerce development plan](../15-commerce-development-plan-m7-m13.md) and
[ADR-0015](../decisions/ADR-0015-commerce-workstream-m7-m13.md). **The allocation is not an open decision.** The entries
below are the detailed matters the Commerce agreement leaves open (as restated by the owner in the assignment of
2026-12-04; the agreement document itself is not in the repository — 15 §0.2). Nothing here is decided. Each entry
states what is already agreed, what is open, why it matters, the latest safe point, the options and a recommendation;
nothing in the roadmap is blocked as a whole by any of them (15 §16: what proceeds meanwhile).

> **Status index, 2026-12-07 (documentation reconciliation — no decision is added, changed or implied).** "Nothing
> here is decided" above is the state of 2026-12-04. As of this date: **OD-27, OD-28** — the *direction* is
> Owner-approved and implemented; the implementation details not separately ruled are listed in each entry as
> engineering choices open to review. **OD-29** — **OPEN**; an engineering *proposal* exists and is not policy.
> **OD-30** — the Owner's authority is **SETTLED** (correction of 2026-12-04; not to be re-asked); its detailed rules
> are **OPEN**. **OD-31 … OD-39** — open, unchanged. Where an entry's numbered items say "Open" or "Today" they are
> the text of 2026-12-04; the dated notes at the head of the entry give the later state.

## OD-27 — Commerce database tenant-isolation mechanism

> **Reconciliation 2026-12-06 — the DIRECTION is Owner-approved (2026-12-05); this entry's "STILL OPEN" below is the
> state of 2026-12-04 and is kept as history.** Source of the authorisation: the Project Owner's M7 hardening
> assignment of 2026-12-05 and, restated, the M7 security-hardening assignment of 2026-12-06 (§3 "Commerce
> authority"): *"Preserve the Owner-approved OD-27/OD-28 tenant-isolation design: PostgreSQL RLS is required for
> private Commerce data; application-level authorization and scoped repositories remain in place; missing or invalid
> scope fails closed; the application role must not bypass RLS or acquire another tenant's authority; buyer access to
> their own orders, receipts and associated events must continue; cross-shop service access remains limited to
> explicitly authorised purposes; do not create a general-purpose RLS bypass for `commerce_app`."*
> **What that settles of the five decisions requested below:** (1) the mechanism — option (d): row-level security
> for private data plus the scoped repository layer; (4) a buyer reads their own orders, receipts and events.
> **Built on it** (M7, commits `8fe34b3` … `7b1ace5`; [`docs/commerce/tenant-isolation.md`](../../commerce/tenant-isolation.md)):
> RLS ENABLED and FORCED on every Commerce table, the principal a database-verified assertion of the Weespas session
> authority, policies derived from the principal's ownership (and, from WP-C8, its active memberships).
> **Not separately ruled by the Owner — implemented as engineering choices inside the approved direction, open to
> review:** (2) the tenant key (policies resolve business and shop from the verified principal; no client-chosen
> key); (3) no scope column was added to `orders` / `receipts` / `order_events` (policies join through the seller /
> shop); (5) the table owner IS bound (`FORCE ROW LEVEL SECURITY`).
> **Precision, 2026-12-07.** "Owner-approved (2026-12-05)" here, in OD-28 and in the summary table means: the earliest
> written record available to engineering is the Project Owner's assignment of 2026-12-05, which already calls the
> design "Owner-approved". No separate approval document with its own date is in the repository; read the date as
> "on or before 2026-12-05". No other date is asserted. Item 2 below ("Open … Today: one runtime role … no RLS") is
> the state of 2026-12-04 and no longer describes the code.
>
> **2026-12-04 — STILL OPEN; the M7 spike's evidence is delivered (WP-C7, AC-C7-8).** Nothing was selected and
> nothing was built into Commerce. Report: [`docs/commerce/isolation-options.md`](../../commerce/isolation-options.md);
> script `dev/bench/commerce_isolation_spike.py`; evidence
> `~/.local/share/pe-evidence/m7-eng-2026-12-04-s0bde277a/commerce/spike/isolation-spike.json` (PostgreSQL 14.24, the
> real Commerce schema under the production role model, synthetic rows, a loaded development machine).
> **Measured:** today the runtime role reads and writes every business's orders (the database enforces nothing);
> row-level security with a transaction-local context isolates reads and writes and **fails closed** on a missing,
> empty or unknown context; on the connection pool a transaction-local context never leaked (0 of 2 000), a
> session-level one did (1 998 of 2 000 transactions inherited a context); a policy that is one equality on a scope
> key stored on the row costs nothing measurable in the database, a policy with a second (buyer) branch or a join
> costs 1.5 – 5.9 ms per read; the context costs one extra statement per transaction; public PostGIS reads are
> unaffected; an application-scoped repository layer fails closed inside the ORM but is bypassed by any raw SQL.
> **Recommendation (technical, unchanged in substance):** option (d).
> **The decisions requested of the owner** (report §7): (1) the mechanism — (a), (b), (c) or (d); (2) the tenant key
> — business, shop location, or both; (3) whether to add a scope key to `orders`, `receipts` and `order_events` by an
> additive migration with backfill; (4) how a buyer, who is not a member of the shop, reads their own orders and
> receipts; (5) whether the table owner is bound too (`FORCE ROW LEVEL SECURITY`).
> **Latest safe point:** unchanged in substance — before WP-C8 builds database isolation in M8. ("End of M7" below
> was written when the plan expected the decision within M7; the spike is M7's deliverable, the decision is the owner's.)

1. **Agreed.** A business / shop is an independent tenant; API **and** database boundaries enforce access; the client
   never chooses a trusted shop scope; missing context denies; pooling must not leak context; revocation is enforced
   server-side and at the database where applicable. The agreement *recommends* a shared database with strong
   shop-scoped enforcement, possibly RLS or an equivalent (a recommendation, not an approved architecture).
2. **Open.** The mechanism. Today: one runtime role `commerce_app` with DML on every table and no RLS
   (`ops/db/privileges.py`; absence asserted by `commerce/tests/test_privilege_separation_postgres.py`); PRIV-SHOP-06
   AWAITING APPROVAL, parked under OD-22. Application-level isolation PASSES (acceptance register PRIV-08).
3. **Why it matters.** Every shop-scoped feature from M9 on builds on it; retrofitting after broad operations exist is
   costlier and riskier.
4. **Latest safe point.** End of M7 (WP-C8 implements it in M8).
5. **Options.** (a) PostgreSQL RLS on every shop-scoped table, keyed by a transaction-local shop context set by the
   server from the membership (`SET LOCAL`), deny by default → strongest, needs pool discipline and tests; (b) a
   mandatory shop-scoped repository layer in the application with no RLS → simpler, protects nothing against a
   query that bypasses it; (c) one database or schema per business → strongest separation, operational cost per
   tenant, hard for cross-shop discovery; (d) (a) for private tables + (b) everywhere.
6. **Recommendation.** (d) — RLS for private shop data, the repository layer as the first line, decided with the M7
   isolation spike's measurements (15 WP-C7).
7. **Proceeds meanwhile.** WP-C7 entirely; the spike.

## OD-28 — `commerce_app` grants after isolation; cross-shop service identities

> **Reconciliation 2026-12-06 — the DIRECTION is Owner-approved (2026-12-05; same source as OD-27 above: "cross-shop
> service access remains limited to explicitly authorised purposes … no general-purpose RLS bypass for
> `commerce_app`"); the "STILL OPEN" below is the state of 2026-12-04, kept as history.** Built on it: decision (6)
> as option (a) — one login role per cross-shop purpose (`commerce_sweeper`, `commerce_references`, `commerce_staff`,
> `commerce_ranking`, `commerce_weesstock`), each named only in its own policies; (7) `commerce_app` keeps table-wide
> DML limited by the policies (not narrowed table by table) — an engineering choice inside the approved direction,
> open to review. WP-C8 (M8) adds no new service role.
>
> **2026-12-04 — STILL OPEN; evidence delivered with OD-27's** ([`isolation-options.md`](../../commerce/isolation-options.md) §3, §4, §7).
> **Measured:** a separate database role with its own `SELECT`-only policy read across businesses without a tenant
> context, could not write, and the runtime role could not assume it; the table owner is not bound by row-level
> security unless forced; the backup role has `BYPASSRLS` by design. **The cross-shop operations that exist in the
> code today** (the list this decision has to cover): the proximity feed, search, trending and flash sales (public
> reads); shop ranking and the WeesStock credit profile (read receipts across shops); the expiry sweeper (updates
> orders of every shop); `building_references apply` (updates every shop's building reference); sponsored-cap
> administration by staff. **The decisions requested of the owner:** (6) which of these get their own role and
> purpose — one role per purpose (recommended, (a) below) or one service role with a recorded purpose; (7) whether
> `commerce_app` keeps table-wide DML limited by the policies or is also narrowed table by table.

1. **Agreed.** Cross-shop access only for published information or explicitly authorised platform-service operations
   with least-privilege identities and auditable purposes; background jobs have explicit identities.
2. **Open.** Which roles exist (e.g. `commerce_app` per-request, `commerce_discovery` read of published fields,
   `commerce_jobs` with named purposes), their grants, and which operations are cross-shop (discovery, ranking,
   WeeStock aggregation, settlement jobs).
3. **Why it matters.** Without named service identities, isolation (OD-27) either breaks discovery or is bypassed.
4. **Latest safe point.** End of M7. 5. **Options.** (a) one role per purpose as listed; (b) one service role with
   purpose recorded per call → fewer roles, weaker separation. 6. **Recommendation.** (a).
7. **Proceeds meanwhile.** WP-C7.

## OD-29 — Detailed permission catalogue for Owner, Manager and Staff

> **Status 2026-12-07 — OPEN. Not decided; nothing below is approved.** Under option (a) of item 5 engineering
> delivered, with WP-C8 (M8), a **proposal** for the Owner: `docs/commerce/permission-grid-proposal.md` / `.json`,
> generated from the permission engine, marked "NOT POLICY", and refused by the service's grid loader (a document
> marked a proposal, or without the Owner's approval reference, stops the start). It is a proposal — it is not "the
> grid", and no cell of it is in force. **In force meanwhile** is the safe minimum of item 7, as built: the Owner
> holds governance; a Manager holds the operation permissions within the scope of the membership; Staff hold only
> their duty profile, and every duty-profile bundle is **empty** until a grid is approved; nothing financial is
> delegable in WP-C8; no operation is approval-required. What the Owner is asked: to approve, change or replace the
> proposed grid (which operations each duty profile holds, which need approval, whether any Manager cell is
> restricted). The latest safe point of item 4 ("start of M8") has passed without a decision; the safe minimum is
> what protected it.

1. **Agreed.** Three roles; Staff are individuals with duty profiles (sales, cashier, stock, catalogue, customer,
   fulfilment assistant); outcomes allowed / denied / approval required (e.g. Manager approval or PIN for sensitive
   refunds); the nine catalogue areas of 15 WP-C8; Owner read-only on finances; Manager cannot delete or rewrite
   financial history.
2. **Open.** The grid: for each operation, each role and profile, the outcome; which actions need approval.
3. **Why it matters.** The engine can be built without it; the shop's behaviour cannot.
4. **Latest safe point.** Start of M8 (and extended at the start of M9 – M12 for their operations).
5. **Options.** (a) engineering proposes the grid from the agreement, the owner approves it; (b) the owner writes it.
6. **Recommendation.** (a), delivered as a generated table from the permission engine during M7 – M8.
7. **Proceeds meanwhile.** The engine with a minimal catalogue (Owner governance, Manager operations, Staff by
   profile, nothing financial delegable).

## OD-30 — Manager appointment and removal; who may grant which permission

> **Correction 2026-12-04 — the Owner's authority is ESTABLISHED, not open.** The Project Owner has already
> clarified it: **the business Owner may appoint or replace the Manager, under the applicable governance rules, and
> has read-only access to the business's financial records.** This entry's title, the summary row below and
> 15 §16 read as if the appointment authority itself were undecided; it is not, and it is not to be re-asked.
> **What remains open** is only the detail listed under "Open" below (how many Managers, whether a Manager may
> appoint another, notice and hand-over on removal, what happens to grants made by a removed Manager, and who may
> grant which permission). Implementation: M7 / WP-C7 built owner-only control of the business and its shop
> locations (no Manager or Staff exists yet); the roles and the appointment itself are WP-C8 (M8).
> One further detail arose in WP-C7 and belongs here: a building change reported for review
> (`shop_building_reviews`) is accepted today by the named operator who runs the tool — whether the business Owner
> (or, later, the Manager) should confirm it is a governance rule for WP-C8.
>
> **Reconciliation 2026-12-07 (no decision added).** Two sentences of the note above describe 2026-12-04 and are
> superseded as facts: (1) "no Manager or Staff exists yet" — Manager and Staff memberships were built in WP-C8
> (M8, `docs/commerce/shop-governance.md`); (2) "accepted today by the named operator who runs the tool" — since the
> M7 hardening (2026-12-05 / 06) a building review is accepted only by a reviewer the Project Owner designated;
> nobody is designated by default; not a Manager, Staff, staff or admin role by default; enforced by the database
> since the M7 post-checkpoint work (`docs/commerce/tenant-isolation.md` §6). WP-C8 did not change that mechanism.
> **Settled, not re-asked** (Project Owner's assignment of 2026-12-06, §5.3): the business Owner may appoint or
> replace the Manager under the applicable governance rules, and has read-only access to the business's financial
> records. **Still open — the Owner's to decide:** how many Managers; whether a Manager may appoint another Manager;
> removal notice and hand-over; what happens to grants after a removal; who has authority to accept a shop-building
> review (today: the Owner-designated reviewer, unchanged); and who may grant which permission (with OD-29).
> **Built meanwhile, as engineering safe minimums and not as rules:** only the Owner invites and removes members; a
> Manager cannot appoint a Manager and manages no Staff; one Manager in force per scope; replacement is "remove,
> then invite" with no notice or hand-over state; a removed Manager's unused approvals are voided
> (`docs/commerce/shop-governance.md` §6, each row with the decision it awaits). Note that "a Manager manages no
> Staff" is narrower than item 1 below ("the Manager manages staff and their permissions"): that agreed capability
> is not implemented until the grant rules are decided.

1. **Agreed.** The Owner can appoint or replace the Manager "under the applicable governance rules"; the Manager
   manages staff and their permissions; nobody grants beyond their own authority.
2. **Open.** The governance rules: more than one Manager? can a Manager appoint another Manager? removal notice and
   hand-over? what happens to grants made by a removed Manager?
3. **Why it matters.** It decides who controls a shop when people change. 4. **Latest safe point.** Start of M8.
5. **Options.** (a) Owner-only appointment / removal, one or more Managers, grants survive their grantor until
   reviewed; (b) as (a) but a removed Manager's grants end with them. 6. **Recommendation.** (b) for financial
   grants, (a) for others. 7. **Proceeds meanwhile.** Owner-only appointment.

## OD-31 — Financial delegation limits

1. **Agreed.** Delegation is shop- and action-scoped, time-bounded, revocable early, audited, never onward unless
   approved, never beyond the Manager's authority; refused after expiry even inside a live session.
2. **Open.** Amount caps, transaction limits, shift restrictions, additional approvals — explicitly open in the
   agreement. 3. **Why it matters.** Fraud exposure versus friction at the till. 4. **Latest safe point.** Start of M10.
5. **Options.** (a) no caps beyond scope and time; (b) optional per-grant caps set by the Manager; (c) platform-wide
   ceilings plus (b). 6. **Recommendation.** (b), with (c) only if the owner sets values.
7. **Proceeds meanwhile.** The mechanism, with caps configurable and off.

## OD-32 — WeeStock protected source records and immutable fields

1. **Agreed.** Financial source records stay authoritative; WeeStock consumes approved records through controlled,
   explicit, versioned contracts; its source-of-truth and downstream consumption are preserved.
2. **Open.** Exactly which records and fields WeeStock treats as protected / immutable. In this repository WeeStock
   ("WeesStock") is a Commerce discovery / analytics surface (`commerce/routers/weesstock.py`: "Nothing here
   transacts") reading verified revenue from `Receipt`; no separate WeeStock schema or document defines its
   protected fields — they must not be invented.
3. **Why it matters.** The financial-record contract (15 IC-5) and its immutability tests depend on it.
4. **Latest safe point.** Start of M10. 5. **Options.** (a) the owner points to WeeStock's authoritative definition;
   (b) engineering proposes "receipts, order events and every correction record, all fields" and the owner confirms.
6. **Recommendation.** (a) if such a definition exists outside this repository, else (b).
7. **Proceeds meanwhile.** Receipts and order events stay append-only (as now).

## OD-33 — Receipt notification channel precedence, retry and fallback

1. **Agreed.** Always a durable in-app receipt and notification; FCM push where available and enabled; SMS as
   broad-reach fallback or by choice; WhatsApp Business as opt-in subject to verified cost and consent; no delivery
   that depends on a browser session or a staff action; no duplicate receipts; minimal previews.
2. **Open.** Precedence when several are enabled (all, or first that succeeds?); retry counts and windows; when SMS
   falls back; per-message cost ceilings. Related: OD-26 b asked whether other channels are wanted for inbox
   notifications. 3. **Why it matters.** Cost, noise and reliability. 4. **Latest safe point.** Start of M10.
5. **Options.** (a) in-app + the customer's single preferred external channel, falling back to SMS after N failed
   push attempts; (b) in-app + every enabled channel. 6. **Recommendation.** (a); vendor prices re-checked before
   procurement. 7. **Proceeds meanwhile.** In-app only.

## OD-34 — KRA eTIMS applicability and integration

1. **Agreed.** A Weespas customer receipt is not automatically a KRA-compliant electronic tax invoice; Commerce must
   distinguish them and provide an integration path where eTIMS applies.
2. **Open.** Which businesses and transactions it applies to, onboarding, the technical integration and how the
   statutory invoice reference links to the receipt — to be confirmed against current KRA requirements and qualified
   tax advice. 3. **Why it matters.** Legal exposure of businesses using Commerce. 4. **Latest safe point.** Design:
   start of M10; go-live: after advice. 5. **Options.** (a) businesses bring their own eTIMS and enter / link the
   invoice reference; (b) Commerce integrates with eTIMS on the business's behalf; (c) defer integration, label only.
6. **Recommendation.** Obtain the advice first; (a) as the first step is the least intrusive. 7. **Proceeds meanwhile.**
   The "not a tax invoice" label and an adapter interface.

## OD-35 — Prompt expiry details and conversation retention

1. **Agreed.** An unopened prompt is displayed for 10 seconds, then expires and its message body is deleted; an opened
   prompt becomes a persistent chat that can be minimised and reopened; the 10-second rule applies to the unopened
   prompt only.
2. **Open.** What happens for an offline or busy customer (queue or drop?), what minimal audit is kept without the
   content, retention of opened chats, images, audio (with OD-24). 3. **Why it matters.** Privacy versus abuse
   investigation. 4. **Latest safe point.** Start of M12. 5. **Options.** (a) no queue; audit = sender, shop, time,
   outcome (expired / opened); chats kept per R-07-style period; (b) queue for N minutes. 6. **Recommendation.** (a).
7. **Proceeds meanwhile.** Nothing of the shop floor is built before M12.

## OD-36 — Customer presence visibility and staff contact permissions

1. **Agreed.** Presence only in the shop / browsing context, only to that shop's authorised members, not permanent
   tracking; the customer controls profile visibility outside an active shop relationship; permission checks before
   viewing details or initiating contact.
2. **Open.** Default visibility (visible / anonymous / hidden), which profile fields a shop sees, which staff may
   initiate contact, contact frequency. Related: PRIV-SHOP-07 (OD-25). 3. **Latest safe point.** Start of M12.
4. **Options.** (a) anonymous by default, identity revealed by the customer's action; (b) visible to shops the
   customer follows. 5. **Recommendation.** (a). 6. **Proceeds meanwhile.** Existing viewer analytics unchanged.

## OD-37 — Live voice calls: lifecycle, consent, recording, retention, abuse

1. **Agreed.** Live voice calls between customers and authorised shop personnel, and voice notes playable later, are
   required (not reducible to text); microphone consent and indicators.
2. **Open.** Who may start a call, ringing / timeout, recording (any?), call metadata retention, abuse handling.
3. **Latest safe point.** Start of M12. 4. **Options.** (a) customer-initiated or customer-accepted calls only, no
   recording, metadata kept briefly; (b) as (a) with opt-in recording. 5. **Recommendation.** (a).
6. **Proceeds meanwhile.** No call recording in any design.

## OD-38 — Reviews: eligibility, moderation, verification, rankings, disputes

1. **Agreed.** Ratings and reviews on shop profiles and cards, with a clear distinction between verified ratings and
   unverified content. Today only verified reviews exist (one per settled order).
2. **Open.** Whether unverified content is allowed and from whom; moderation; how ratings rank shops; disputes (with
   M13's Q-06 dispute SLA). 3. **Latest safe point.** Start of M13 (verified ratings are shown from M11).
4. **Options.** (a) verified only; (b) unverified allowed, labelled, moderated. 5. **Recommendation.** (b) with
   ranking on verified ratings only. 6. **Proceeds meanwhile.** Verified reviews as today.

## OD-39 — Relation of the Commerce workstream to M14 "Neighbourhood and Commerce Intelligence"

1. **Agreed.** Commerce is distributed across M7 – M13 (owner, 2026-12-04); no milestone is renumbered.
2. **Open.** M14's row (07 §2) lists "Business/service locations linked to buildings; licence-filtered places", which
   overlaps WP-C7's shop-location ↔ building association. 3. **Why it matters.** Two milestones must not claim one
   deliverable. 4. **Latest safe point.** Before M11 (discovery). 5. **Options.** (a) M14 keeps neighbourhood
   intelligence over **third-party** places (DS-COM-001, licence-filtered) and consumes Commerce's public discovery
   contract; Commerce's own shops are WP-C7; (b) move all building-linked business locations to M14 → contradicts the
   M7 – M13 direction. 6. **Recommendation.** (a). 7. **Proceeds meanwhile.** M14 unchanged; WP-C7 delivers Commerce's
   own shops only.

| ID | Decision | Depends on | Safe default in force |
|---|---|---|---|
| OD-27 | Commerce database tenant-isolation mechanism — **DIRECTION APPROVED by the Owner 2026-12-05** (RLS for private data + scoped repositories; fail closed; buyer reads own records) and implemented in M7; three implementation details not separately ruled — see the entry's reconciliation note of 2026-12-06 (M8) *(was: OPEN, 2026-12-04)* | OD-22 (parked PRIV-SHOP-06), M7 spike | row-level security ENABLED + FORCED on every Commerce table (in force) |
| OD-28 | `commerce_app` grants after isolation; service identities — **DIRECTION APPROVED by the Owner 2026-12-05** (cross-shop access only for explicitly authorised purposes; no general bypass) and implemented in M7 as one role per purpose — see the entry's reconciliation note of 2026-12-06 (M8) *(was: OPEN, 2026-12-04)* | OD-27 | five purpose roles besides `commerce_app` (in force) |
| OD-29 | Permission catalogue Owner / Manager / Staff — **OPEN** *(2026-12-07: an engineering proposal is delivered; not approved, not in force)* | — | minimal catalogue; nothing financial delegable (the safe minimum: Staff bundles empty) |
| OD-30 | ~~Manager appointment / removal~~ detailed governance rules of Manager appointment / removal; grant rules *(corrected 2026-12-04: that the Owner appoints or replaces the Manager is established, not open)* — details **OPEN** *(2026-12-07: see the entry's reconciliation note)* | OD-29 | Owner-only appointment; one Manager per scope; building reviews accepted only by the Owner-designated reviewer |
| OD-31 | Delegation caps and limits | — | mechanism without caps beyond scope, time, authority |
| OD-32 | WeeStock protected records and fields | WeeStock's own definition | receipts and order events append-only |
| OD-33 | Receipt channel precedence and retry | OD-26 b, vendor prices | in-app only |
| OD-34 | eTIMS applicability and integration | tax advice | receipt labelled "not a tax invoice" |
| OD-35 | Prompt offline handling; chat retention | OD-24 | nothing built before M12 |
| OD-36 | Presence visibility; staff contact | OD-25 | viewer analytics unchanged |
| OD-37 | Voice-call lifecycle, recording, retention | — | no recording |
| OD-38 | Reviews: unverified content, moderation, ranking, disputes | M13 Q-06 | verified reviews only |
| OD-39 | Commerce workstream vs M14 | — | M14 unchanged |

---

# Update — 2026-12-05: OD-12, database enforcement of dwelling privacy (twin migration `0018`)

**What directs it.** The Project Owner's assignment of 2026-12-05 directs engineering to resolve the database-level
access gap for dwelling records: API filtering and interface hiding are not sufficient; the policy is not to be
weakened and not every credential is to be made privileged. Engineering implemented option (b) of the 2026-12-01
packet — the repository's own recommended design — as forward-only migration `0018_dwelling_row_security.sql`.
**No other approval is claimed here:** this note records the assignment's direction, not an approval of the
sub-decisions listed below, of D-5 or of D-6.

**What is in place (evidence: `twin/tests/test_database_privilege_boundary.py`, `test_dwelling_row_security.py`,
`test_dwelling_access_matrix.py`; docs 12 §16).**

| | Before (f5f7030) | Now |
|---|---|---|
| `twin_api`, `twin_reviewer`, `twin_contributor` read a dwelling row with SQL | yes, on all 11 measured paths (the pinned `KNOWN_GAP` test) | **no** — 0 rows on every path: the eight dwelling-bearing tables have row-level security with `FORCE` (so the owner-owned views are closed too); joins, spatial and application functions, `COPY … TO STDOUT` included. Building rows read exactly as before |
| A reviewer reads a dwelling | the API read it with the read credential and wrote the audit row on a second connection | only through `twin_restricted_read()` — `SECURITY DEFINER`, search path pinned, executable by `twin_reviewer` only: it refuses without a reason, writes the `restricted_access_audit` row and returns the one record in the **same transaction**; the API calls it, so the API and the database decide the same thing |
| `restricted_access_audit` readable by the API's credentials | yes | no (worker and backup only) |
| A database without these controls | — | reported **not ready** by the start-up check of every runtime credential (`twin/schema_check.py` `row_security_findings`) and by the privilege audit |
| Real dwelling records | refused by the database (`0012`) | **unchanged** — still refused (D-6, the DPIA, is not done) |

**Sub-decisions of option (b) — implemented as the packet recommended, still the Owner's to confirm:**

1. *Readers of a restricted row:* `twin_worker` (it registers them) and a granted reviewer through the audited
   function; nobody else — **as recommended**.
2. *Second-person approval of a restricted read (OD-16 / OD-23):* **not implemented** — one granted reviewer with a
   stated reason, as before.
3. *Who reads the audit trail:* narrowed to `twin_worker` and `twin_backup` (the API's credentials no longer read
   it); no operator interface reads it — **open**.
4. *Retention of audit rows (OD-24, R-09):* unchanged — **open**.
5. *Whether the existence of a dwelling record is restricted:* yes, and since `0018` also for a reviewer who has not
   made an audited read: `/hierarchy` answers `restricted_relations: "not_disclosed"` to every session (until
   2026-12-05 a reviewer was told `"withheld"` / `"none"` without an audit row) — **confirm**.

**Known limit, recorded.** PostgreSQL has no autonomous transactions: a holder of the `twin_reviewer` credential who
calls the function directly and then rolls back keeps the data while the audit row disappears. The function also
writes a server-log line (audit id, subject, role, action, record, request id — never the reason) that a rollback
does not remove. The API always commits.

**Also to confirm (engineering, recorded 2026-12-05).** Row security stopped the API's spatial lookups from using the
GiST index (PostgreSQL uses only `LEAKPROOF` operators as index conditions below a policy). Provisioning (superuser)
now marks PostGIS's bounding-box function `geometry_overlaps` — the `&&` operator — `LEAKPROOF`; with it the lookup
keeps its index (measured on 20 000 synthetic footprints: p50 2.6 s without, 0.05 s with; docs 12 §16). It changes a
property of an extension function and is re-applied by every provisioning run; the alternative is to accept the
slower lookup.

---

# Update — 2026-12-15: OD-29 and OD-30 decided by the Project Owner (8 December 2026); OD-40 … OD-45 opened for M17

**What directs it.** The Project Owner's assignment of 2026-12-15 (M9 completion, M10 implementation, documentation
reconciliation, M17) states that the direction of OD-29 and OD-30 was **decided by the Project Owner and communicated
on 8 December 2026**, and that the older records which show them as "awaiting Owner approval" are to be reconciled —
not reopened. The entries OD-29 and OD-30 above, their status notes of 2026-12-04 and 2026-12-07, the summary rows in
[15 §16](../15-commerce-development-plan-m7-m13.md#16-open-owner-decisions) and the WP-C8 / WP-C9 records are kept as
the history of their dates. Where they say "OPEN", "not decided", "awaiting the Owner" or "safe minimum" about the
two points below, this update supersedes them. As with OD-27 / OD-28 (note of 2026-12-07 in 15 §16), no separate
approval document with its own date is in the repository: the decision is recorded here as the Owner states it in
the assignment, dated as the Owner dates it.

## OD-29 — Staff duty-profile permissions — **DECIDED (Project Owner, 8 December 2026)**

- Use **predefined, Owner-approved Staff duty profiles**.
- **Default deny.** Staff receive only the approved permissions assigned to their duty profile.
- Managers may assign **only approved duty profiles**, within their authorised business or shop scope.
- Staff cannot grant themselves permissions or assign permissions to other Staff.
- No permission may be invented merely because it is useful to an operation.

**What this settles.** The model: Staff authority is a duty profile from a predefined approved set, nothing else,
default-deny; who may assign a profile and within what scope; that Staff grant nothing.

**What it does not settle, and stays the Owner's (the one remaining item of OD-29).** The assignment adds: *"The
implementation must still preserve the exact scope and contents of approved duty profiles. If the detailed
permission allocation for a particular operation is not evidenced by the Owner-approved record, do not invent it."*
The repository holds **no Owner-approved record of which operation each duty profile contains**: the only artefact
is the generated proposal (`docs/commerce/permission-grid-proposal.md` / `.json`), still marked NOT POLICY and still
refused by the grid loader. Until the Owner approves the per-operation content of each profile (by approving,
changing or replacing that proposal, with an approval reference the loader accepts), **every duty-profile bundle
stays empty in production** — which is the decision's own default-deny, not a gap in it: a Staff member holds the
member basics only. The six profile names in force are those agreed in 15 §6 (sales, cashier, stock, catalogue,
customer and fulfilment assistant).

*Search of 2026-12-15:* no Owner-approved record of the content of any duty profile exists in the repository, and no
grid file is configured. In force: every bundle empty. The planned catalogue key `staff.permission.change`
(per-person permissions, `planned: OD-29`) has no basis in the decision as stated; it is unused, cannot be declared
by a route, and awaits the Owner's confirmation of its removal.

## OD-30 — Manager governance — **DECIDED (Project Owner, 8 December 2026)**

- The **Owner has exclusive authority to appoint and remove Managers**.
- **Managers can invite, deactivate, remove and assign approved duty profiles to Staff within their authorised
  scope.**
- Managers cannot appoint or remove other Managers.
- Managers cannot grant authority beyond their own permissions and assigned scope.

**What this changes in the implementation.** Until this update the code enforced a narrower engineering safe minimum
("only the Owner invites and removes members; a Manager manages no Staff" — note of 2026-12-07 above). The decision
is implemented by the M9 / WP-C9 completion work of 2026-12-15 at the permission engine and in the database
policies; the record of what was built and tested is
[`docs/commerce/shop-governance.md`](../../commerce/shop-governance.md) and the
[WP-C9 acceptance record](../../commerce/wp-c9-acceptance-record.md) (reconciliation of 2026-12-15).

*Built 2026-12-15 (record: `docs/commerce/shop-governance.md` §8; evidence: `wp-c9-acceptance-record.md` §7).* A fixed
permission kind `staff_management` (Owner and Manager; no grid can change it; never held by a duty profile). A
Manager's reach is limited — in the service and in the database policies — to Staff memberships and Staff
invitations inside the scope of its own Manager membership in force (a shop-scoped Manager: that shop only).
"Deactivate" is a reversible suspension of a Staff membership, refused on the next request and the next statement,
and attributed. A membership is accepted only while its inviter still holds the authority to grant it. The schema
change is additive (three columns and one CHECK on `memberships`, two owner-owned views; no role, grant or
SECURITY DEFINER function). **Not applied to the real `commerce` database** — the Owner's step:
`python -m PE.commerce.scripts.db_migrate apply`, then `status`.

*Engineering choices inside the decision, open to the Owner's review:* reactivation by whoever may deactivate,
restoring exactly what was granted; a Manager may withdraw a pending Staff invitation of its scope; only Staff are
deactivated; when a Manager is removed its unused approvals are voided and its unanswered Staff invitations
withdrawn, while accepted Staff memberships stand.

**Details of the 2026-12-07 note that the decision does not mention — still open, each on its recorded safe
minimum:** how many Managers may hold one scope; removal notice and hand-over; what happens to grants and approvals
made by a Manager who is later removed; who has authority to accept a shop-building review (unchanged: the
Owner-designated reviewer of M7). "Whether a Manager may appoint another Manager" is **closed** by the decision: no.

## OD-31 … OD-34 (WP-C10) — status on 2026-12-15

Still **open**; none is made by engineering. The M10 / WP-C10 work builds each entry's "Proceeds meanwhile" and the
mechanism behind it; what was built, the safe default in force, the alternatives with their technical consequences
and the point at which each blocks acceptance are recorded in the
[WP-C10 acceptance record](../../commerce/wp-c10-acceptance-record.md).

| ID | Safe default in force (2026-12-15) | Built without the decision | Blocks acceptance when |
|---|---|---|---|
| OD-31 | limits off; a grant that carries a limit is refused; no value exists anywhere | delegation bounded by shop, exact actions, time window, the granting Manager's own authority and both memberships; a per-grant limits mechanism, switched off | delegation is used with real money |
| OD-32 | WeeStock reads exactly what it read before and reaches no M10 row | contract `pe-commerce-financial-record/1`, its consumable field set taken from WeeStock's own readers; the "protected" set is an engineering proposal (option b) | the "protected fields" half of AC-C10-6 is to be accepted |
| OD-33 | in-app only; with several channels enabled and no precedence chosen, none is attempted | exactly-once in-app delivery through a transactional outbox; push, SMS and WhatsApp adapters behind one interface, disabled, fakes only; in-app retry values are engineering defaults | any external channel is switched on |
| OD-34 | disabled; `ETIMS_ENABLED=true` refuses the start; no legal or tax rule encoded | "NOT A TAX INVOICE" on every receipt; adapter interface; statutory-invoice reference link | go-live for a business to which eTIMS applies |

**A decision that precedes all four (new, found while building WP-C10; not numbered by engineering).** Plan 15 and
this register establish that the Owner reads finances read-only, that a Manager cannot rewrite financial history and
that a Manager lends bounded authority to Staff — but not **which financial writes a Manager itself holds** (take a
payment, record cash, refund, reverse, correct, adjust, record a chargeback) **nor which of them it may lend**.
Engineering did not decide it: the outcome in force is deny for everybody, so in production no payment can be
recorded and no delegation granted until the Owner approves a financial authority document (the mechanism:
`COMMERCE_FINANCIAL_AUTHORITY_FILE`; a proposal or an unapproved file refuses the start). Also the Owner's, recorded
in the WP-C10 record: whether the 3 % commission of the locked trade model applies to shop-order sales (recorded as
a figure, nothing collected); whether a Manager reads financial records; whether shop-order sales enter WeeStock
figures (not in contract `/1`); whether the receipt dispatcher gets its own database role.

## OD-40 … OD-45 — opened for M17 (defined, not started)

The Owner added M17 (final milestone, after M16) on 2026-12-15:
[24 — M17](../24-m17-regional-accessibility-adaptive-security-pq-agility.md). Its definition leaves six decisions
open. None is needed before M17 starts; each has a safe default; the full statement of each is 24 §8.

| ID | Decision | M17 workstream | Needed by | Safe default meanwhile |
|---|---|---|---|---|
| OD-40 | Translation sourcing; the named human reviewers per language; who signs off financial, legal, contractual, privacy and security text | A | start of coverage (24 §7, phase 17.2) | no locale ships with unreviewed protected-class text |
| OD-41 | Whether listings and other user-generated content are translated, by whom, and how provenance is shown | A | before work package A6 | originals only |
| OD-42 | Location: purposes, stored precision per purpose, retention, processors and the final notice wording (with counsel; relates to OD-22, OD-24) | B | before work package B3 | no device location without an explicit choice; coarse by default |
| OD-43 | Adaptive-security thresholds and the permitted automated responses per trigger; which responses always need a human | C | before work package C5 | detection and alerting only |
| OD-44 | The independent security assessor and the independent cryptographic reviewer; scope and timing | C, D | start of phase 17.4 | no acceptance of C or D without them |
| OD-45 | Which cryptographic purposes migrate first, the migration windows, and approval to enable any post-quantum algorithm in production | D | before work package D9 | prototypes stay outside production |

## M10 Core (critical infrastructure) — decisions recorded with the M10 record, 2026-12-15

Eight decisions arose while building the M10 infrastructure foundations. They are stated in full, each with the safe
default in force, in [23 §11](../23-m10-critical-infrastructure.md) under the working identifiers OD-M10-1 … OD-M10-8
(not renumbered into this register's OD sequence by engineering): applying twin migration `0026` to the standing
database (default: not applied, version 25); which real assets are class C0 and which C4 (default: none ingested;
only "a utility is C4" is taken from 04 / 06); whether C4 presence is published generalised and at what cell size
(default: withheld); a freshness target for infrastructure (default: none; NOT VERIFIED); approval of the 05 §6.8
thresholds and a positional-validation protocol (default: provisional; never PASS); who is granted C4 access
(default: nobody); ADR-0008 and per-source licence verification (default: no source ingestible); a reclassification
path between classes (default: none — the register is append-only). The external dependencies (agencies, agreements,
the independent reference sample) are listed there too; risk R-01 is unchanged.

# Update — 2026-12-15 (second engineering pass on `e2b7e038`): corrections made, decisions still the Owner's

Baseline: published commit `e2b7e038` (it supersedes `10b4fa9` as the starting point; entries above that describe the
M9/M10/C9/C10 work as "uncommitted" refer to the tree before that commit). The work of this pass is on the working
tree and is **uncommitted**. **Nothing below is an Owner decision; no recommendation here is approved.**

## The financial-authority mechanism no longer trusts a text (affects the "decision that precedes all four" above)

The `COMMERCE_FINANCIAL_AUTHORITY_FILE` mechanism described above accepted any non-empty `approval_reference`, and
PostgreSQL did not check Manager actions at all. It is **retired** (a configured file refuses the start). A financial
authority is now an Owner decision recorded in the Commerce database only under an assertion signed by a
**Project-Owner key** (issuer `pe-project-owner`, purpose `owner_decision`) that PostgreSQL verifies itself, and both
the database policies/guards and the application read the same view of it
([financial-authority](../../commerce/financial-authority.md)). **No Project-Owner key is registered anywhere:
default deny remains in force.** The same mechanism (profile `twin-owner-decision`) gates M10 C4 access and public
generalisation (doc 23).

## Decisions kept open (status: NEEDS OWNER DECISION), with the safe default in force

| Decision | Safe default in force | Where stated |
| --- | --- | --- |
| **Project-Owner signing key** — generate, register (provisioning), record key id + SPKI fingerprint here | none registered → no Owner decision can be recorded | commerce/financial-authority.md §5 |
| Manager financial authority (which `payments.*` writes; `staff.delegation.grant`; which are lendable) | deny for everybody (application and PostgreSQL) | idem |
| OD-29 Staff duty-profile mappings | six profiles, six EMPTY bundles; proposal only | commerce/staff-duty-profile-proposal.md |
| OD-31 delegation limits (durations, KES caps, uses, shifts, thresholds) | mechanism OFF; no values | commerce/od-31-od-32-proposals.md |
| OD-32 WeeStock protected fields | contract `/1` unchanged; proposal (b) | idem |
| OD-33 receipt / notification policy (channels, consent, retry) | in-app only; external channels off; SMS only with consent, no fallback | commerce/receipts-and-notifications.md, wp-c10 record |
| OD-34 eTIMS applicability | disabled; "NOT A TAX INVOICE" on every receipt; zero connections | wp-c10 record §5 |
| **New shop-order commission** | **not assessed**: 0 deducted, `commission_status='not_assessed'`; legacy single-listing commission unchanged | commerce/financial-authority.md §4 |
| Financial visibility (does a Manager read financial records; reporting screens) | Owner reads; Manager/delegate see only their own write's response; no reporting screen | wp-c10 record §6 |
| Infrastructure classification and disclosure (which assets C0 / C4; dam-internal components always C4) | nothing real ingested; dam-internal C4 floor enforced at every layer | 23-m10 |
| Data-source licences and agreements (per source) | no source ingested; catalogue marks NOT VERIFIED / PARTNER-DEPENDENT | 03 catalogue, 23-m10 |
| ODbL / ADR-0008 (OpenStreetMap) | OSM not ingested | 23-m10 |
| C4 access grants and public generalisation of C4 presence | default deny; requires a verified Owner decision | 23-m10 |
| Infrastructure quality targets and freshness | provisional engineering targets only; never PASS on synthetic data | 05, 23-m10 |
| Real database migrations (Twin `0026`+, Commerce C9/C10 upgrade) | prepared and tested on disposable databases; **not applied** (Twin standing DB at version 25) | runbooks in 23-m10 and wp-c10 record |
| M9 registration and independent validation | 0 M9 products / coverage / generations in the standing DB; validation DATA-BLOCKED | 22-m9 |

# Update — 2026-12-16: M11 Owner directions recorded (assignment of 2026-12-16, Phase 0C)

**How these are recorded.** The Project Owner gave the directions below in the engineering assignment of 2026-12-16
("Phase 0C … settled for this assignment … treat them as Project Owner direction"). They are recorded here as
**Owner directions given in that assignment, dated 2026-12-16**. No signature, signed Owner decision (`pe_auth`
`owner_decision`) or earlier approval date exists for them, and none is implied. The entries above are kept as
written; this section supersedes their *open* status only where it says so.

| Entry | Direction (2026-12-16) | Status now | Effect on implementation |
| --- | --- | --- | --- |
| **OD-39** | **Option A adopted.** WP-C11 owns discovery of PE's **own** Commerce businesses and shop locations through the public discovery contract (`pe-commerce-discovery/1`). M14 owns **third-party** place and service discovery under its own source licensing. M14 may consume WP-C11's contract; neither takes the other's records, data ownership or responsibilities. | **DECIDED (Owner direction, 2026-12-16)** — was *open, recommendation (a)* | WP-C11 proceeds; no M14 data is a prerequisite of WP-C11; M14 is not redesigned |
| **OD-25 / PRIV-SHOP-04** (M11 scope) | Public shop and product discovery never exposes WeeStock credit profiles, credit limits or status, outstanding balances or exposure, private financial figures, or any non-public financial / credit information of shops, businesses, staff or customers — in cards, APIs, search indexes, map popups or comparison views. An M11/WP-C11 **scope** decision, not a general financial-disclosure policy. | **DECIDED for M11 / WP-C11 (Owner direction, 2026-12-16)**; the wider OD-25 questions (contact disclosure) remain as recorded above | allow-list tests over every discovery route (AC-C11-4) |
| **OD-38** (M11 scope) | M11 / WP-C11 shows **existing genuine verified ratings** only, through the existing mechanism (one verified review per settled order). No unverified or fabricated reviews, no ratings from synthetic test orders, no new moderation, dispute or ranking policy — those stay with later work (M13). | **DECIDED for M11 (Owner direction, 2026-12-16)**; unverified content / moderation / ranking / disputes remain **open** for M13 as recorded above | ratings shown only where genuine verified reviews exist |
| **OD-29 / OD-30** | Unchanged (decided 2026-12-08). No new Staff operation mappings; bundles stay empty without their authority; Managers get no Owner-only power. Public read-only discovery needs no new Staff permission. | unchanged | — |
| **Production renderer (M6 / ADR-0007)** | **MapLibre + deck.gl is the production renderer.** CesiumJS remains a comparison / benchmarking path only — not a second production renderer. M11 production markers are implemented and accepted in the integrated MapLibre + deck.gl renderer. | **DECIDED (Owner direction, 2026-12-16)** — was *not decided* (14 §6) | WP-C11 AC-C11-5 reads "markers in the production renderer (MapLibre + deck.gl)"; P-07 / P-08 thresholds unchanged and still unaccepted |
| **Shop → building identity** | A shop is represented as belonging to a building (marker / multi-shop popup) only through an explicit link to a genuine, active, admitted canonical `wsp_id` — never by proximity, candidate footprint, inferred address or synthetic `wsp_id`. Unlinked shops with an independently authorised location stay discoverable in ordinary discovery, profile and catalogue, never in a building popup. | **DIRECTION (2026-12-16)** | WP-C11 and the development seeder |

**Not changed by these directions:** C10 financial authority (Owner-signed, default deny; no authority is in force),
OD-31 – OD-34, shop-order commission (`not_assessed`), eTIMS (disabled), M6 performance acceptance (P-07 / P-08
unresolved), M9 registration and validation, M10 classification / licences / C4 access, applying migrations to the
standing databases. No new Owner decision was needed to begin the M11 Core and WP-C11 scope.

# Update — 2026-12-16 (round 3, baseline `8199009`): new items found; no settled decision reopened

Engineering record (uncommitted on `8199009`). Evidence: `~/.local/share/pe-evidence/2026-12-16-r3/lead/starting-conditions.txt`.

| Item | Finding | Safe default in force | Needs |
|---|---|---|---|
| **Loss of the full M4 run data** | The run directory the M5.1 import read on 2026-12-02 and the M6 build read on 2026-12-04 (`…/trajectory-unresolved-e72daafb/runs/m4run-315a9a014dfc261d-20261127T110745Z`) no longer exists anywhere this account can reach (all three `runs/` emptied 2026-12-03 11:20; the M5.1 full database emptied 2026-12-04 22:14; filesystem-wide search incl. `/mnt/c`). The M5.1 *evidence import* remains verified on its record; its *database* is gone. The complete candidate GEOMETRY and the 1,018 source-reported heights survive in the M6 tiles (manifest `ddeffce9…0ecd` verified) and are now used by M11 and the development seeder. | No full-scale M5.2 registration is possible: it needs the run (`twin.identity import <RUN_DIR>`). 0 admitted `wsp_id`; every genuine building-link journey is DATA-BLOCKED. | **NEEDS OWNER DECISION / ACTION**: locate a surviving copy of the run (another account, backup, the Christine host), or authorise a re-run of M4 (the assignment forbids it without that), before registration can be scheduled. |
| **Seeding the standing development environment** | The seeder is complete and was run at the default profile on disposable databases. Applying it to the standing `127.0.0.1:5433` databases needs: a Weespas database credential (none available to this account), the Commerce C10 upgrade applied there (`db_migrate apply` with the migrator credential — the standing schema lacks `idempotency_keys.request_fingerprint`, so today's Commerce refuses to start against it), the development authority key registered in Commerce `pe_auth` (superuser), and the `pe-demo-seed:disposable` marker. | Not applied; standing databases untouched. | **NEEDS OWNER DECISION**: authorise and provide those operator steps, or keep the standing environment unseeded. |
| **Old synthetic telephone convention** | `+254700000xxx`–`+254700002xxx` (weespas tests, earlier seed) lie in an operator-assigned block per the CA plan. The seeder now uses NDC 199 (CA/SRM/NNP/MAY/2025: shared resource for internal network testing, 9-digit NSN). | Seeder uses NDC 199; existing test fixtures unchanged. | Engineering follow-up (not an Owner decision): migrate test fixtures to NDC 199. |

No Owner decision is created, signed or simulated. OD-29 – OD-34, OD-38, OD-39, the production renderer, commission
`not_assessed`, eTIMS disabled and the P-07 / P-08 thresholds are unchanged.

# Update — 2026-12-17: two data pathways, M13–M23 integration, open decision records

**How this section is recorded.** It has three parts. **Part A** records two directions the Project Owner gave on
2026-12-17, as **Owner directions given in the assignment of that date** — exactly as the directions of 2026-12-16
were recorded above. No signature, signed Owner decision (`pe_auth` `owner_decision`), key or earlier approval date
exists for them, and none is implied. **Part B** records, by reference, the product decisions WD-01 … WD-27 of the
Owner's vision document, with the statuses exactly as the Owner wrote them. **Part C** is a set of full decision
records for decisions that are **open**; each gives the exact unanswered question, why it matters, the options, the
recommended option with its technical reasoning, what is implemented safely meanwhile, and what stays gated.

**Nothing in Part C is decided. No recommendation here is approved. No existing entry's status is changed** — the
entries above are kept as written, and where Part C restates an existing entry (OD-24, OD-25, OD-35, OD-36, OD-37)
it restates the *open* part in a fuller form and adds what was built in the interim.

Baseline: `f224fb2` plus the uncommitted work of 2026-12-17. Live milestone status is generated in
[`milestones/STATUS.md`](../milestones/STATUS.md) and is not restated here.

## Part A — Owner directions of 2026-12-17

| Direction | The Owner's words / instruction | How it is recorded | Effect on implementation |
| --- | --- | --- | --- |
| **Two data pathways (the "two-tap" direction)** | The project builds the **complete software-engineering side first on synthetic development data, then goes to the ground for real data**. Two pathways — synthetic / development and real / production — "like switching a tap from hot to cold". Earlier rounds wrongly stopped seeding and building-linked features because no "real building identity" exists; the building maps **are** available (the genuine M4 candidate footprints in the M6 tiles). Do not ask the Owner for real identities; do not stop a development capability because real-world data, real identities, real customers or real approvals are absent | **DIRECTION (Owner, 2026-12-17).** The binding design that implements it — the tap is each service's existing environment setting; development identities for genuine M4 candidate footprints under a non-real evidence class; seeded shops linked through the real reference workflow; "Development data" labels; server-side production refusal — is a **lead-engineer decision implementing the direction**, stated once in [`docs/product/two-tap-data-pathways.md`](../../product/two-tap-data-pathways.md) (ADR-0017) | Development and seeding of building-linked features proceed on the development tap. The production tap is unchanged and strict. See "what this direction does and does not change" below |
| **Integration of the product vision as M13 – M23** | *"The integration should be from M13 to M23; make sure you capture the scope, design decisions and the relevant decisions we made."* Supplied with six documents (product and architecture vision; development strategy; Mobile / Desktop / agentic / integrations; Mobility; Relay; the M13 – M22 programme proposal), recorded under [`docs/product/source/`](../../product/source/) | **INSTRUCTION (Owner, 2026-12-17) to integrate into the planning documents.** Carried out in [`docs/product/roadmap-m13-m23.md`](../../product/roadmap-m13-m23.md) (ADR-0016). The instruction is to *integrate and capture*; it is **not** recorded as an approval of M18 – M23 as governing scope or of any acceptance criterion — that is OD-46 below | M13 – M17 unchanged. M18 – M23 defined, not started. 07, 15, 24 and the documentation index point to the roadmap |

**What the two-pathway direction does and does not change in earlier entries (no status is altered).**

- *"Shop → building identity" (direction of 2026-12-16, above)* stands on the **production** tap exactly as written:
  a shop is shown as belonging to a building only through an explicit link to a genuine, active, admitted canonical
  `wsp_id` — never a synthetic one. On the **development** tap a development identity (a `wsp_id` minted by the
  Twin's own authority for a genuine M4 candidate footprint, origin class `simulated`) is eligible and is labelled
  "Development data". A `candidate_id` is still never presented as a `wsp_id` on either tap.
- *"Loss of the full M4 run data" (round 3, 2026-12-16, above)* remains **NEEDS OWNER DECISION / ACTION** for
  **real-data** registration: no admitted real identity exists, and genuine linked-shop journeys remain
  DATA-BLOCKED. It **no longer blocks development**: building-linked features run on development identities.
- *"Seeding the standing development environment" (round 3, above)* remains with the Owner (agents do not write,
  migrate or seed the standing databases). Facts established on 2026-12-17 for that step, by read-only inspection:
  on the standing cluster (`127.0.0.1:5433`) there is **no database named `weespas`** — the only database owned by
  `weespas_owner` is `commercial`, in the legacy pre-Alembic shape (it needs `db_migrate adopt-legacy` before any
  Alembic upgrade); the standing `twin` database is at migration `0027` (`0028`, the M12 migration, is pending);
  the standing `commerce` database is of the `00be017` era (it lacks `idempotency_keys.request_fingerprint` and the
  development tables). Nothing was changed there.
- Never, on either tap: fabricated footprints, roads, boundaries or addresses; development data in a production
  database; a created Project-Owner decision, key or approval; synthetic sales shown as real payments (they stay in
  `dev_simulated_sales`); synthetic activity counted in genuine ratings.

## Part B — The Owner's product decisions WD-01 … WD-27 (by reference)

Source: [`docs/product/source/01-product-architecture-vision.md`](../../product/source/01-product-architecture-vision.md)
Part J §38 ("Owner-agreed product decisions"; the document's repository evidence baseline is `8199009`). The
statuses below are **the Owner's, copied exactly**. This register does not restate the decisions' reasoning; it
records where each is planned. Recording them here does not approve implementation — the vision document itself
says so — and their detailed specifications are open (vision §40; OD-46 … OD-54 below).

| ID | Decision | Status (as the Owner wrote it) | Planned in |
|---|---|---|---|
| WD-01 | WeesStock combines business intelligence/discovery with a separate funding capability | AGREED | M19, M20 |
| WD-02 | WeesStock supports business-level and shop/branch-level performance and funding opportunities | AGREED | M19, M20 |
| WD-03 | Initial discovery categories: Hot, Potential, Quick Growth | AGREED AS PRODUCT DIRECTION | M19 |
| WD-04 | Exact category definitions, calculations and thresholds | OPEN | M19 |
| WD-05 | A business Owner initiates a funding request | AGREED | M20 |
| WD-06 | WeesStock analyses the business and proposed project | AGREED | M20 |
| WD-07 | Platform administration verifies and approves an opportunity before it is visible to funders | AGREED | M20 |
| WD-08 | Participation in WeesStock discovery is separate from applying to raise funds | AGREED | M19, M20 |
| WD-09 | Platform administration can enable/disable individual features and services | AGREED | M18 |
| WD-10 | The complete funding infrastructure is built and tested through simulations before production activation | AGREED | M20 |
| WD-11 | Legal/operational approvals govern live activation; they do not postpone engineering the capability | AGREED | M18 – M23 |
| WD-12 | Add Stock presents a structured stock-receiving form | AGREED | M19 |
| WD-13 | The form records quantity, supplier and supplier contact, with an optional note | AGREED | M19 |
| WD-14 | Supplier suggestions are filtered by the selected product/variant | AGREED | M19 |
| WD-15 | A supplier may be associated with multiple products without duplicate supplier records | AGREED | M19 |
| WD-16 | The trader can add a supplier inline during stock receipt | AGREED | M19 |
| WD-17 | Existing supplier matches appear as predictive suggestions with an Add Existing action | AGREED | M19 |
| WD-18 | Supplier-product association is separate from supplier pricing | AGREED | M19 |
| WD-19 | Supplier intelligence: which suppliers supply which products | AGREED AS PRODUCT DIRECTION | M19 |
| WD-20 | Traders can invite suppliers who are not yet Weespas members | AGREED | M19 |
| WD-21 | A shareable supplier invitation comparable to WhatsApp's invitation link | AGREED | M19 |
| WD-22 | Supplier records and procurement information stay private to the recording business | AGREED DESIGN PRINCIPLE | M19 |
| WD-23 | The supplier's Weespas identity and public profile are distinct from another business's private record | AGREED DESIGN DIRECTION | M19 |
| WD-24 | Strong encryption, data integrity, restricted access, monitoring and recovery | AGREED SECURITY DIRECTION | M18 |
| WD-25 | Reauthentication before protected information / sensitive operations, across user levels | AGREED SECURITY DIRECTION | M18 |
| WD-26 | Sensitive data and actions classified by role, business scope and operation | AGREED DESIGN REQUIREMENT | M18 |
| WD-27 | Reauthentication never grants new permissions | AGREED DESIGN PRINCIPLE | M18 |

Also recorded by the Owner's documents as agreed, without a WD number, and carried into the roadmap as cited there:
the funding starting model and "suspension preserves obligations" (vision §4, §6); assume breach (vision §17); the
Mobility session definition and the Blocked Deliveries behaviour (Mobility §8, §10, both marked AGREED); the Relay
architectural decision — a delivery type within Mobility (Relay §2, marked AGREED). The vision's §39 items
("proposed technical choices") are **recommendations, not Owner-approved specification**, and are recorded as
PROPOSED in the roadmap.

## Part C — Open decision records

Format of every record: **ID · Question · Why it matters · Options · Recommendation (with technical reasoning) ·
Implemented safely meanwhile · Stays gated.** Status of every record: **NEEDS OWNER DECISION**.

### C.1 Existing open decisions that M12 touches

#### OD-24 — Category-specific retention periods (restated for M12; status unchanged: OPEN, recommended schedule not approved)

- **Question.** For each data category — and now for the M12 categories: shop-floor conversations and messages,
  chat images, voice notes, call metadata, prompt audit records, block / report records, shop-floor access logs,
  building-condition assertions and their evidence, owner BIM / IFC files and their derived products, and
  condition-access audit — **how long is it kept, what happens on an inactivity review and on a deletion request,
  and which legal references govern?**
- **Why it matters.** Kept too long: growing exposure of conversations, voice and interior information with no
  purpose. Deleted too early or by a careless job: loss of abuse-investigation evidence, of an owner's property
  record, or of an audit trail a law requires. The DPIA (AC-C12-8) cannot be completed without it.
- **Options.** (a) Approve the recommended schedule ([retention-schedule.md](../../privacy/retention-schedule.md),
  including its new M12 rows R-19 … R-27) after counsel confirms the statutory periods; (b) approve with other
  periods per category; (c) keep everything until a legal review — no deletion risk, growing exposure.
- **Recommendation.** (a). Reasoning: the schedule is per-category, never a table-wide sweep; financial, audit and
  dispute records are excluded from inactivity removal; each job is written only after its category's inventory is
  confirmed and is tested to remove only that category.
- **Implemented safely meanwhile.** **Exactly one automatic deletion is added by M12: the body of an unopened
  prompt, 10 seconds after it was sent** — mandatory by AC-C12-1, held only in a volatile store so that it never
  reaches a disk. The per-category M12 jobs that an approved schedule would need are *listed* in the DPIA §9 and
  the retention schedule; **none is written to run, none is activated**. The floor-plan rule of R-13 (established
  2026-12-02) is unchanged.
- **Stays gated.** Every other deletion, anonymisation or expiry of M12 data; release of the shop floor to real
  users (with the DPIA).

#### OD-25 — Contact sharing defaults; PRIV-SHOP-07 (restated for M12; the M11-scope decision of 2026-12-16 is unchanged; the contact-disclosure questions remain OPEN)

- **Question.** **When, if ever, does a shop see a customer's phone number or other contact detail — and by whose
  act?** Specifically: (1) is "the customer follows the shop" consent to share the phone number (today's rule in
  `commerce/services/live_viewers.py`, with Weespas sending the phone to Commerce unconditionally)? (2) should
  there be an explicit, revocable per-customer setting, default private? (3) may a shop member obtain contact
  details through presence or a conversation?
- **Why it matters.** PRIV-SHOP-07: a phone number is the customer's personal data; a follow is an expression of
  interest in a shop's products, not an agreement to be telephoned. The shop floor adds new places — presence
  entries, conversations — where a contact detail could leak.
- **Options.** (a) Explicit setting, default **off**, enforced at the source (Weespas), revocable; following is not
  consent; (b) keep "follow = share" as a documented product rule with its lawful basis recorded; (c) never share a
  phone number — contact only through Weespas chat and calls.
- **Recommendation.** (a). Reasoning: enforcing at Weespas means the number never leaves the service that holds it
  unless the customer chose so, which no downstream filter can guarantee; the shop floor already gives the shop a
  way to reach the customer (chat, a customer-initiated call) without a number.
- **Implemented safely meanwhile.** Option (a) as the **interim**: one explicit setting on the account
  (`users.share_phone_with_shops`), default **false**, shown to the customer at all times and changeable;
  **following a shop is not treated as consent to share a phone number** — the settled interim of the assignment.
  It is enforced **at the Weespas boundary**: the user-lookup bridge Commerce calls (`weespas/routers/commerce.py`)
  withholds the phone without the setting, and no shop-floor row holds a contact detail; a member's customer card
  shows the number only when the customer switched sharing on
  ([WP-C12 record](../../commerce/wp-c12-acceptance-record.md) §6, §8.2, §9). This changes the *behaviour*
  PRIV-SHOP-07 described; it does **not** decide OD-25.
- **Stays gated.** Any disclosure of a customer's phone number to a shop; the other OD-25 behaviours (staff seeing
  every user's contact, address reveal, agents' business contact) — unchanged and open.

#### OD-35 — Prompt expiry details, offline handling and conversation retention (status unchanged: OPEN; the agreed part is unchanged)

- **Question.** (1) **What happens to a prompt addressed to a customer who is offline or busy — is it queued or
  dropped?** (2) **What minimal audit is kept of a prompt without its content?** (3) **How long are opened
  conversations, images and audio kept** (with OD-24)?
- **Why it matters.** A queue delivers a "10-second" greeting minutes later, out of context, and requires storing
  its body — the opposite of the rule. No audit at all makes prompt abuse uninvestigable.
- **Options.** (a) No queue: a prompt to a customer who is not present in that shop is refused; audit = sender,
  shop, recipient, time, outcome (expired / opened / dismissed), no content; conversations kept per the approved
  schedule; (b) queue for N minutes; (c) (a) with no audit at all.
- **Recommendation.** (a). Reasoning: presence is the precondition of a prompt, so "offline" has a natural answer;
  the audit row has no content column, so the deletion guarantee of AC-C12-1 is structural, not procedural.
- **Implemented safely meanwhile.** Option (a) as the **interim**: **no offline prompt queue**; an unopened prompt
  expires at 10 s ± 0.5 s and its body is deleted everywhere (it lives only in a volatile store; production refuses
  a store that writes snapshots or an append-only file); the persistent prompt record (`sf_prompts`) has **no
  content column**; an opened prompt becomes the first message of a conversation. Opened conversations are **kept —
  no retention job runs** (OD-24).
- **Stays gated.** Any queueing; any conversation, image or audio retention period; any change to the 10-second
  rule (fixed, not configurable).

#### OD-36 — Customer presence visibility and staff contact permissions (status unchanged: OPEN)

- **Question.** (1) **What is a customer's default visibility to a shop they are browsing — named, anonymous or
  hidden?** (2) **Which profile fields does a shop see?** (3) **Which shop members may initiate contact, and how
  often?**
- **Why it matters.** Presence that names a person by default turns browsing into being watched; presence that
  shows nothing removes the shop floor's purpose.
- **Options.** (a) Anonymous (pseudonymous) by default, identity revealed by the customer's own action (opening a
  prompt, starting a conversation, or choosing "named"); the customer can also choose hidden; (b) visible by name
  to shops the customer follows; (c) hidden by default, opt-in.
- **Recommendation.** (a). Reasoning: a per-shop pseudonym lets a member greet "a customer" and lets rate limits
  and blocks work, without a name, and cannot be correlated across shops.
- **Implemented safely meanwhile.** Option (a) as the **interim**: presence exists only in an active shop /
  browsing context, only for that shop's authorised members (Commerce `customers.presence.read`), expiring, with no
  presence history; default visibility **pseudonymous** (`users.shop_presence_visibility`), with `hidden`
  and `named` as the customer's choices; a member needs `customers.prompt.send` to prompt and the shop-floor rate
  limits apply (OD-55). No contact detail is shown (OD-25).
- **Stays gated.** Named-by-default presence; any presence outside a shop context; contact-frequency policy beyond
  the engineering-default limits.

#### OD-37 — Live voice calls: lifecycle, consent, recording, retention, abuse (status unchanged: OPEN; "no call recording" is settled)

- **Question.** (1) **Who may start a call?** (2) **Ringing and time-out behaviour?** (3) **Is any recording ever
  made?** (4) **How long is call metadata kept?** (5) **How is call abuse handled?**
- **Why it matters.** A shop that can ring a browsing customer is intrusive; a recording is a new category of
  sensitive data with its own consent, security and retention burden.
- **Options.** (a) Customer-initiated or customer-accepted calls only; no recording; metadata kept briefly;
  (b) as (a) with opt-in recording; (c) shop-initiated calls within a conversation the customer opened.
- **Recommendation.** (a). Reasoning: with no recording there is no audio at rest to protect, disclose or delete;
  the customer's act of calling is the consent to be spoken to.
- **Implemented safely meanwhile.** Option (a) as the **interim**: **only the customer starts a call**; an
  authorised member (`customers.call.answer`) accepts; ring and connect time-outs and a maximum duration are
  configuration with engineering defaults; **no call is recorded** — call media, session descriptions and ICE
  candidates are never stored, and the call record (`sf_calls`) is metadata only with no column that could hold
  audio; microphone use requires consent and shows an indicator; the customer can block and report.
  Call metadata is **kept — no retention job runs** (OD-24).
- **Stays gated.** Shop-initiated calls; any recording; the production TURN service; call-metadata retention.

### C.2 Decisions opened by M12 engineering

#### OD-55 — Shop-floor prompt and message rate-limit values

- **Question.** **Which numeric limits apply to prompts, messages, attachments, calls and reports on the shop
  floor?**
- **Why it matters.** AC-C12-7 requires that "configured prompt and message limits hold"; no approved figure
  exists. Too loose: customers are pestered and the service can be flooded. Too tight: staff serving several
  customers are blocked.
- **Options.** (a) Approve the engineering defaults as proposed; (b) approve other figures; (c) set figures after a
  pilot, keeping the defaults meanwhile.
- **Recommendation.** (c), with the defaults in force until then. Reasoning: the limits are configuration
  (`SHOPFLOOR_LIMIT_<NAME>=<count>/<seconds>`), so an approved figure is a configuration change, not a release.
- **Implemented safely meanwhile.** Explicit, testable **engineering defaults** — every one marked NEEDS OWNER
  DECISION in `weespas/shopfloor/config.py` (`LIMIT_DEFAULTS`):

  | Limit | Default | Bounds |
  |---|---|---|
  | `prompt_member` | 6 / 60 s | prompts one shop member sends in one shop |
  | `prompt_member_hour` | 60 / 3600 s | the same, per hour |
  | `prompt_pair` | 1 / 60 s | prompts from one shop to the same customer |
  | `prompt_pair_hour` | 3 / 3600 s | the same, per hour |
  | `prompt_customer` | 4 / 60 s | prompts one customer receives, all shops together |
  | `message_conversation` | 20 / 60 s | messages one person sends in one conversation |
  | `message_user` | 60 / 60 s | messages one person sends, all conversations |
  | `attachment_user` | 10 / 600 s | attachments one person uploads |
  | `call_customer` | 3 / 300 s | calls one customer starts to one shop |
  | `report_user` | 10 / 3600 s | reports one person files |

  These are the values in the code on 2026-12-17; the WP-C12 record is the authority if they change.
- **Stays gated.** Calling any figure "approved"; release to real users on unapproved figures.

#### OD-56 — The supported IFC profile for BIM ingest

- **Question.** **Which IFC schema versions, model views, units, georeferencing forms and geometry
  representations does PE accept from a property owner — and what is the declared treatment of everything else?**
- **Why it matters.** M12-BIM-7 requires the supported profile to be evidence-based. A profile declared wider than
  what was tested publishes wrong geometry under a permanent building identity; one declared narrower rejects
  usable files.
- **Options** (as document [26 §10](../26-m12-building-condition-and-property-intelligence.md) puts them).
  (a) Keep `pe-bim-ifc-profile/1` — the narrow profile actually implemented and tested, everything else rejected or
  quarantined with an actionable reason; (b) approve a maintained IFC toolkit (for example IfcOpenShell — LGPL; it
  needs an installable wheel, a licence check under ADR-0008 and a geometry kernel) for booleans, openings and
  curved geometry; (c) require owners to export a simplified model.
- **Recommendation.** (b) once real owner files show what is needed; until then (a). Reasoning: a file outside the
  tested profile fails closed (M12-BIM-2) and the previous accepted output is kept (M12-BIM-5), so a narrow profile
  costs a rejection, never a wrong published product; widening it on the specification alone would not be
  evidence-based.
- **Implemented safely meanwhile.** (a). The profile is documented in
  [26 §6](../26-m12-building-condition-and-property-intelligence.md) and served machine-readably
  (`GET /v1/condition/bim/profile`): ISO 10303-21 clear text, schemas IFC2X3 and IFC4, SI metric length units, one
  project and one building, georeferencing by IFC4 map conversion in EPSG:32736 / EPSG:32737 or by site reference,
  a stated set of element and geometry types; **any file with openings (`IfcOpeningElement` /
  `IfcRelVoidsElement`), boolean or curved geometry is rejected**; an element whose `IsExternal` is unknown is
  treated as interior (fail closed). All fixtures are **synthetic and labelled**; **no genuine owner file was
  processed** — coverage of real exports (Revit, ArchiCAD …) is NOT VERIFIED, and no real BIM verification is
  claimed.
- **Stays gated.** Any claim of real BIM verification; widening the profile without evidence; publication of
  interior or floor-plan content (never public — M12-BIM-6).

#### OD-57 — Validation of ADR-0004 (provenance, confidence and bi-temporal assertions)

- **Question.** **Is [ADR-0004](../decisions/ADR-0004-provenance-and-confidence-envelope.md) accepted as *Agreed*,
  and on what evidence?** Its status since 2026-11-24 is "Recommended — awaiting validation"; its named risk is the
  performance of the history / current-value views (P-03). M12 is the first milestone that stores owner-facing
  attributes as bi-temporal assertions with a deterministic current-value precedence.
- **Why it matters.** M12-COND-1 … 5 build directly on it. If the Owner later rejects the envelope, the condition
  model is rework; if it is accepted without the P-03 evidence, a performance risk is accepted unseen.
- **What M12 exposed** (document [26 §10](../26-m12-building-condition-and-property-intelligence.md)): the
  validation would cover (a) the five-tier precedence and the recency rule as implemented by the existing view
  `v_attribute_current`; (b) one provenance chain per owner submission; (c) `access_class` on provenance as the
  visibility of the assertions that reference it. It is tied to **M12-D4** (below): where an unverified owner
  declaration ranks.
- **Options.** (a) Validate as implemented, with M12-D4 answered, and with the P-03 view-performance measurement
  on the reference environment recorded separately; (b) validate with changes; (c) defer.
- **Recommendation.** (a) — the M12 workstream's recommendation. Reasoning: functional correctness (provenance
  coverage, conflict exposure, precedence) is verifiable now on the development tap; the view performance needs
  reference hardware, which this environment is not, so it stays a separate criterion and is not claimed.
- **Implemented safely meanwhile.** M12 follows ADR-0004 as written: every accepted assertion has a provenance
  reference; a missing record surfaces as `PROVENANCE MISSING` and never as verified; unknown confidence is never
  1.0; history and conflicts are kept. No change is made to the ADR's status.
- **Stays gated.** Marking ADR-0004 *Agreed*; any P-03 claim without the reference environment.

#### M12-D1 … M12-D6 — decisions opened by the M12 Core workstream (by reference)

The full records — question, options, recommendation, safe default, what stays gated — are in document
[26 §10](../26-m12-building-condition-and-property-intelligence.md) and are not restated. None is decided.

| ID | Question | Recommendation there | Safe default implemented | Stays gated |
|---|---|---|---|---|
| M12-D1 | The DPIA for property-condition processing | carry out before any production owner data | development pathway only; [draft](../../privacy/dpia-m12-building-condition-and-shop-floor.md), sign-off empty | production use of owner condition data and owner BIM |
| M12-D2 | May any part of an owner's BIM be public? | exterior shell only, on the owner's explicit, revocable choice, under the floor-plan rules | **none**: no BIM file on any public route; shell and interior kept as separate contents | any public shell; the owner control for it |
| M12-D3 | Should the database itself verify the Weespas ownership attestation? | register a database key profile for a Weespas `property_owner` assertion | API-level verification + database-verified subject + an expiring link (≤ 24 h) | closing the stated residual |
| M12-D4 | Where does an unverified owner declaration rank among evidence tiers? | a new tier below measured remote sensing, decided with OD-57 | tier 2 of the existing view (not redefined), always labelled "Submitted — not verified" | any change of `v_attribute_current` |
| M12-D5 | How does an owner authorise other readers? | with M13 assignments | owner only | recipients, professional and institutional reads |
| M12-D6 | Is the owning agent of a listing enough to be the "verified owner" (with Q-05)? | owning agent + verified, once Q-05 is decided | the existing owner rule of property documents (owning agent; no staff or admin bypass) | — |

### C.3 Roadmap-level decisions opened by the M13 – M23 integration

#### OD-46 — Approval of M18–M23 as governing scope, and of their acceptance criteria

- **Question.** **Does the Owner approve M18 – M23, as defined in
  [`docs/product/roadmap-m13-m23.md`](../../product/roadmap-m13-m23.md), as governing scope of the programme — and
  the proposed acceptance criteria AC-18-… to AC-23-… as the criteria they will be judged by?**
- **Why it matters.** The programme proposal's own safeguard: "the milestones after M17 are an extension that needs
  explicit Owner approval to govern". Until then a session cannot evaluate M18 – M23 against a threshold (the
  milestone tool reports them BLOCKED by design: no approved criteria).
- **Options.** (a) Approve the mapping and the criteria as proposed; (b) approve the mapping, amend the criteria;
  (c) approve milestone by milestone, starting with M18; (d) keep them as a plan only.
- **Recommendation.** (c). Reasoning: M18's foundations shape every later milestone, and its criteria come directly
  from the vision's own security acceptance table, so it can be approved first with the least risk of rework.
- **Implemented safely meanwhile.** The roadmap, with every M18 – M23 criterion labelled *proposed — requires Owner
  approval*; no code, schema or configuration for M18 – M23.
- **Stays gated.** Treating any M18 – M23 criterion as an acceptance threshold; starting M18 – M23 implementation as
  milestone work.

#### OD-47 — The first WeesStock funding products, and the meaning of "levels"

- **Question.** **Which of the candidate funding families — community support; rewards and pre-orders; business
  lending; revenue-sharing; equity / ownership investment — are built first, and what does a funding "level" mean
  (amount, maturity, project size, duration, product type)?**
- **Why it matters.** Each family has its own eligibility, lifecycle, agreements, custody, obligations and
  regulatory treatment (investment-based crowdfunding is licensed by the CMA under Legal Notice 175 of 2022; the
  others are classified separately). The platform must not force every model into identical rules.
- **Options.** (a) Start with the non-investment families (community support; rewards and pre-orders) in
  simulation, then lending / revenue-sharing, then equity; (b) build all five state machines at once in simulation;
  (c) start with the family the Owner considers commercially most important.
- **Recommendation.** (a). Reasoning: the shared infrastructure (applications, analysis, review, activation states,
  suspension, append-only obligations) is exercised end to end by the simplest families first, and no licensing
  dependency blocks their controlled real-world testing. This is an engineering sequencing view, not a regulatory
  opinion.
- **Implemented safely meanwhile.** Nothing of funding exists. WeesStock stays an Owner-consented, seller-oriented
  market with no campaign, commitment or settlement.
- **Stays gated.** Every funding product; any live activation (per product: regulatory classification, custody,
  contractual, security and operational requirements, then the Owner's activation).

#### OD-48 — Encryption and key-management architecture; KMS provider

- **Question.** **Which key-management architecture and provider does the platform adopt** (a cloud KMS, a
  self-hosted vault / HSM, or another arrangement), **for which data** (field-level for particularly sensitive
  data, at rest, backups), **and with what recovery, rotation and compromise procedures?**
- **Why it matters.** WD-24. "Database backup stolen → sensitive fields unreadable without separately protected
  keys" cannot pass while keys live beside the data. The choice also bears on data residency (Q-02) and on M17-D's
  algorithm and key versioning.
- **Options.** (a) Envelope encryption with keys in a dedicated external KMS / HSM service; (b) a self-hosted vault
  on separate infrastructure with separate credentials; (c) database-native encryption with application-held keys
  (does not meet "keys separated from the data").
- **Recommendation.** (a) or (b) — to be chosen on residency, cost and operations after M18's architecture
  investigation; never (c). Reasoning: envelope encryption keeps rotation cheap (re-wrap data keys) and confines
  key use to audited operations; the limitation the vision states stays true — an application authorised to decrypt
  can be abused — so independent access controls remain.
- **Implemented safely meanwhile.** TLS in transit; gpg-encrypted database backups with separate credentials; no
  field-level encryption. No key is hard-coded for new work.
- **Stays gated.** The production tap of every milestone that stores restricted / critical data (M19 supplier
  contacts at scale, M20 funding, M21 location histories).

#### OD-49 — Owl View per-order limit and cooldown

- **Question.** **How many Owl Views may a buyer request per order, and what cooldown separates them?**
- **Why it matters.** Too generous: the five-second view becomes continuous tracking of a rider. Too strict: the
  buyer cannot find the rider at the moment of handover.
- **Options.** The discussed cooldown candidates of 5, 7 and 10 minutes, each with a per-order maximum to be set;
  or limits that adapt to the delivery's remaining time.
- **Recommendation.** None numeric. The Owner's document is explicit that these are **set by pilot evidence and
  privacy assessment**; the 5-, 7- and 10-minute intervals are candidates, not decisions. Engineering recommends
  building both as server-side configuration so that the pilot can vary them.
- **Implemented safely meanwhile.** Nothing of Owl View exists.
- **Stays gated.** Owl View on the production tap. **Fixed regardless:** five seconds per authorised request,
  enforced server-side; order-specific; every request authorised and audited.

#### OD-50 — The proposed 20 % sequencing penalty: contractual terms and legal review

- **Question.** **Is a penalty of 20 % of the rider's delivery earnings for the session — for an unauthorised
  mid-session method change or a deliberate breach of the sequencing commitment — adopted, on what contractual
  terms, calculation, notification, exception and appeal rules, and is it legally enforceable and fair?**
- **Why it matters.** It is a financial deduction from a worker's earnings. The Owner's document requires it to be
  "formalised in clear contractual terms and reviewed for legal enforceability, fairness, notification and appeal
  before any financial deduction is activated".
- **Options.** (a) Adopt after legal review with the full rule set; (b) adopt a non-financial consequence first
  (warning, visibility) and review the deduction later; (c) do not adopt.
- **Recommendation.** Build the **evidence** and the exception process in M21 regardless (method and declaration
  time, session boundaries, sequence positions, attempted changes, reasons, authorised exceptions, earnings basis);
  activate **no deduction** until legal review concludes. Which of (a) – (c) follows is the Owner's, with counsel.
- **Implemented safely meanwhile.** Nothing of Mobility sessions exists.
- **Stays gated.** Any deduction.

#### OD-51 — Relay operating and licensing model

- **Question.** **Under which authorised model does Relay operate — through licensed courier partners, a
  courier-hailing arrangement, or another model — and what are the carrier compensation, liability, insurance and
  dispute arrangements?**
- **Why it matters.** Registration with Weespas is not legal authorisation to carry parcels; bus and other
  operators are not assumed authorised for every commercial parcel; Communications Authority courier licensing,
  insurance and liability must be established before commercial launch.
- **Options.** (a) Licensed courier partners carry every leg; (b) Weespas obtains its own authorisation;
  (c) a hybrid by leg type.
- **Recommendation.** Investigate in M22-A with counsel before choosing; engineering has no basis to recommend a
  licensing position. Architecturally, carriers and their authorisations are data (verified per carrier, per leg
  type), so any of the three can be configured.
- **Implemented safely meanwhile.** Nothing of Relay exists.
- **Stays gated.** Relay on the production tap.

#### OD-52 — Agent model providers and routing

- **Question.** **Which external model providers may Weespas agents use, for which data classes, under what
  retention and privacy terms — and through which routing (a broker such as OpenRouter, direct APIs, or both)?**
- **Why it matters.** Provider independence is a stated principle; sensitive business, customer and financial data
  must not be sent to an external provider automatically.
- **Options.** (a) A provider-independent interface with one initial provider chosen on privacy and retention
  terms; (b) a broker for breadth; (c) both, by data class.
- **Recommendation.** (a) first, behind the provider-independent interface, with the data-class rules of M18-E
  deciding what may leave the platform. Reasoning: one contract to assess before any customer data is processed;
  the interface makes a later change a configuration matter. OpenRouter is "one possible option", not a settled
  dependency.
- **Implemented safely meanwhile.** No PE service calls a language model; no model SDK is in any service's
  requirements.
- **Stays gated.** Any agent on the production tap.

#### OD-53 — The earlier settled Mobile requirements

- **Question.** **Where are the "earlier settled Mobile requirements" that the programme proposal says M18 must
  retrieve and preserve rather than redesign — will the Owner supply them?**
- **Why it matters.** They are not recorded anywhere in the repository (searched 2026-12-17: no document under
  `docs/`, no root document and no code specifies them). Without them M18-A would be a redesign, which the proposal
  forbids.
- **Options.** (a) The Owner supplies the document or restates the requirements; (b) the Owner confirms that the
  Mobile list in the integrations document (§2) is the requirement; (c) M18-A is specified afresh with the Owner.
- **Recommendation.** (a), else (b). Reasoning: neither invents requirements.
- **Implemented safely meanwhile.** The web application is responsive; no mobile application or PWA exists.
- **Stays gated.** M18-A's detailed scope.

#### OD-54 — Weespas-assisted supplier invitations in the first release

- **Question.** **Is the Weespas-assisted invitation channel — Weespas itself sending an SMS or email to a
  supplier's recorded contact at the trader's request — in the first release of M19, and on what lawful basis?**
- **Why it matters.** The Owner's document: automated promotional outreach is not authorised merely because a
  supplier's phone or email was entered for procurement (Data Protection (General) Regulations 2021, regs 14 – 15);
  the lawful basis of each invitation method is established before live outreach.
- **Options.** (a) First release: trader-initiated share link only; Weespas-assisted dispatch later, after
  counsel; (b) both from the start.
- **Recommendation.** (a). Reasoning: the trader sharing a link through their own channel is the trader's
  communication with their own supplier; it needs no Weespas outreach and delivers WD-20 / WD-21 in full.
- **Implemented safely meanwhile.** No supplier invitation exists; the Manager / Staff invitation names an existing
  Weespas identity and is not reused for this.
- **Stays gated.** Any Weespas-sent message to a non-member.

### Summary of this update

| ID | Decision | Depends on | Safe default in force |
|---|---|---|---|
| — | Two data pathways | — | **DIRECTION (Owner, 2026-12-17)**; development tap for development data, production tap strict |
| — | Integration of the vision as M13 – M23 | — | **INSTRUCTION (Owner, 2026-12-17)**, carried out; governing approval is OD-46 |
| WD-01 … WD-27 | The Owner's product decisions | — | as the Owner wrote them (Part B) |
| OD-24 | Retention (M12 categories added) | counsel | nothing deleted automatically except the unopened-prompt body at 10 s |
| OD-25 | Contact sharing defaults | OD-22 | phone shared only by the customer's explicit setting (default off), enforced at Weespas; following is not consent |
| OD-35 | Prompt offline handling; chat retention | OD-24 | no offline queue; contentless prompt audit; conversations kept |
| OD-36 | Presence visibility; staff contact | OD-25 | pseudonymous by default; shop context only; authorised members only |
| OD-37 | Voice-call lifecycle, recording, retention | OD-24 | customer-initiated only; no recording; metadata only |
| OD-55 | Shop-floor rate-limit values | pilot | engineering defaults, configurable |
| OD-56 | Supported IFC profile | a genuine owner file | the tested profile only; synthetic fixtures labelled |
| OD-57 | ADR-0004 validation | M12-D4; reference environment (P-03) | followed as written; status unchanged |
| M12-D1 … D6 | M12 Core decisions (document 26 §10) | — | as the table in C.2 |
| OD-46 | M18 – M23 as governing scope and criteria | — | defined, not started; criteria proposed |
| OD-47 | First funding products; "levels" | regulatory classification | no funding exists |
| OD-48 | Key-management architecture; KMS provider | Q-02 | TLS + gpg backups; no field encryption |
| OD-49 | Owl View limit and cooldown | pilot + privacy assessment | not built; 5 s server-side fixed |
| OD-50 | 20 % penalty | legal review | not built; no deduction |
| OD-51 | Relay operating / licensing model | counsel, CA licensing | not built |
| OD-52 | Agent providers and routing | M18-E classification | no model call anywhere |
| OD-53 | Earlier settled Mobile requirements | the Owner | not in the repository; nothing redesigned |
| OD-54 | Weespas-assisted supplier invitations | counsel | not built |

Unchanged and still open on their safe defaults: the Project-Owner signing key; Manager financial authority;
OD-15, OD-23, OD-31 … OD-34, OD-38 (M13 parts), OD-40 … OD-45; M9 registration and validation; M10 classification,
licences and C4 access; P-07 / P-08; applying migrations to the standing databases. No Owner decision is created,
signed or simulated by this update.

# Update — 2026-12-17 (addendum): OD-58 — account erasure and the payment ledger

Engineering record. **Nothing is decided; no code, guard or foreign key was changed.** This entry gives a number to
a question this register already holds without one — "New — what a deleted account's payment-ledger rows become"
(reconciliation of 2026-12-02, above) — because the M12 shop-floor work met it again: account erasure is the path
through which shop-floor data is erased.

#### OD-58 — How account erasure treats financial ledger rows

- **Question.** **When a Weespas account is erased, what happens to that person's `payment_ledger` rows — are they
  retained with the reference to the person removed or anonymised, is the erasure refused while ledger rows exist,
  or something else?** Decided by: the Project Owner, with counsel (it is a retention-versus-erasure decision; with
  OD-24 and retention row R-05).
- **Why it matters — the verified facts (re-verified in the tree on 2026-12-17).** On a role-separated PostgreSQL
  database the existing erasure path (`weespas/routers/admin.py` `delete_user`, and an approved deletion request —
  a `DELETE` of the `users` row) **fails for every account** with `payment_ledger is append-only (no DELETE
  allowed)`. Cause: `payment_ledger.user_id` is declared `ON DELETE CASCADE` (`weespas/models/billing.py`), and the
  ledger's append-only guard `trg_payment_ledger_no_update` is a **statement-level** trigger
  (`ops/db/privileges.py`; migrations `a1b2c3d4e5f6`, `e8f9a0b1c2d3`: `FOR EACH STATEMENT`), so PostgreSQL issues
  the cascading `DELETE` statement — and the guard refuses it — even when the user has **no** ledger row. On SQLite
  the path works. The gap is pinned by
  `weespas/tests/postgres/test_property_document_events_guard.py::test_KNOWN_GAP_any_account_deletion_is_refused_by_the_payment_ledger_guard_not_by_this_one`
  and was observed again by WP-C12 (evidence `~/.local/share/pe-evidence/2026-12-17-m12/wp-c12/sf-pg-2.log`,
  lines 148 – 308). **Effect:** erasure fails closed on PostgreSQL — nothing is lost, but no account, and therefore
  no shop-floor data (which is erased by a trigger on that same deletion), can be erased there.
- **Options.** (a) Retain the ledger rows and detach them from the person (`user_id` nullable, `ON DELETE SET
  NULL` or an anonymised reference; a row-level guard that lets exactly that change through, plus a TRUNCATE guard —
  the pattern already used for `property_document_events`); (b) refuse to erase an account that has ledger rows,
  allow the others (row-level guard; foreign key `RESTRICT`) — such accounts can only be deactivated until the
  retention period ends; (c) leave as is — no account can be erased on PostgreSQL.
- **Recommendation (engineering; unchanged from 2026-12-02).** (a): a row-level guard so that users **without**
  ledger rows can be erased at once, and ledger rows are **retained with an anonymised reference**. Reasoning: a
  statement-level guard cannot tell a cascade that matches no row from one that would delete history; the row guard
  can, and still refuses any real `DELETE` or content change; it is consistent with the recommended schedule
  (financial records are never removed by inactivity or erasure, the subject pseudonymised where the law allows).
  Whether the law allows the pseudonymisation, and for how long the rows are kept, is counsel's.
- **Implemented safely meanwhile.** Nothing changed: on PostgreSQL **erasure is refused** (fails closed; the
  ledger is untouched). The shop-floor erasure trigger (`weespas/shopfloor/erasure.py`) is built and proven through
  the real route on SQLite; on PostgreSQL it cannot run until the account deletion itself can.
- **Stays gated.** Account erasure — and with it shop-floor erasure — on any PostgreSQL deployment; any change to
  the ledger's guard or foreign key.

| ID | Decision | Depends on | Safe default in force |
|---|---|---|---|
| OD-58 | Account erasure versus `payment_ledger` rows | OD-24, counsel | erasure refused on PostgreSQL (fails closed); ledger untouched |

# Update — 2026-12-17 (landing pass): open questions added under OD-29 / OD-30 and OD-33

Engineering record after the C10, C11, C12 and shop-side-screen work landed. **Nothing is decided; no status of
OD-29, OD-30 or OD-33 is changed** — OD-29 and OD-30 stay as decided by the Project Owner on 8 December 2026, with
the per-operation content of each duty profile still the Owner's; OD-33 stays open. The items below are questions
that work exposed, filed under the existing ids. Sources:
[WP-C10 record §11](../../commerce/wp-c10-acceptance-record.md),
[receipts and notifications §7](../../commerce/receipts-and-notifications.md),
[WP-C12 record §9](../../commerce/wp-c12-acceptance-record.md).

| Under | Question (open) | Why it arose | Engineering recommendation — not approved | Safe default in force |
|---|---|---|---|---|
| OD-29 / OD-30 | **May Staff who hold a financial delegation open the shop's orders?** | A delegation lets a Staff member record a specific payment, but the permission grid denies Staff `sales.order.read`, so in the browser they cannot reach the order to use it (the Staff use is proven at the API only) | give the order-reading permission to the **cashier** duty profile | Staff bundles empty; Staff cannot use a delegation in the browser |
| OD-29 | **Which duty profiles hold the six shop-floor permissions** (`customers.presence.read`, `customers.profile.read`, `customers.conversation.read`, `customers.conversation.reply`, `customers.prompt.send`, `customers.call.answer`)? | The shop floor is built; the generated grid proposal (NOT POLICY) gives them to one profile | **customer_assistant** | Staff denied — only the Owner and Managers in scope use the shop floor |
| OD-30 (with the "financial visibility" item of 2026-12-15) | **May a Manager read the shop's financial record chain?** | `records.statement.read` is Owner-only; the Money tab therefore shows a Manager only the response of their own write | the Owner's to decide; no recommendation beyond keeping it Owner-only until decided | Owner reads; Manager does not |
| OD-33 | **How is SMS / WhatsApp receipt consent recorded?** | It is recorded nowhere: the only recorded preference is push (`users.notify_push`, default off). A phone number on file or any other preference is not consent, so SMS and WhatsApp answer `no_consent` for everybody. Recording it needs a schema addition (a field and a screen) | add an explicit, revocable per-channel consent when OD-33 decides the channels | channels off; no provider; SMS / WhatsApp never attempted |
| OD-33 | **Is the reporting limit acceptable?** A push hand-over whose answer was lost is not recorded as `delivered` by Commerce — the record under-reports, and never causes a second message | Found in the running-services verification | accept (an under-report is the safe direction) or add a provider-side delivery receipt when a real provider exists | as described; at most one hand-over per receipt |

Deployment note recorded with these (not a decision): Weespas needs the setting `TWIN_API_URL`; left empty, every
building-linked answer is withheld (`twin-not-configured`, fail closed). The files under `deploy/` were not edited
in this round — adding the setting there is an operator step.

# Update — 2026-12-19: hardening assignment, adaptive Commerce white paper, Relay re-supplied (OD-59 … OD-62)

Engineering record. **Nothing is decided; no earlier entry's status is changed; no code, schema or credential was
changed by this update.** Plan: [implementation plan M13 – M23](../../product/implementation-plan-m13-m23.md).

| Direction | The Owner's words / instruction | How it is recorded | Effect on implementation |
| --- | --- | --- | --- |
| **Include unplanned and unimplemented work from M13 onwards (2026-12-19)** | *"Check if the implementation of this has been incorporated in our plans from M13 to the last milestone … if it has not been included include its implementation as step by step implementation … What has not been implemented should be part of our implementation starting from M13 going onwards … spread the work out."* Supplied with the hardening assignment, the adaptive POS / storefronts / layouts white paper (v0.1) and the Relay document | Sources [07](../../product/source/07-hardening-gap-closure-assignment.md), [08](../../product/source/08-commerce-adaptive-pos-storefronts-layouts.md), [05](../../product/source/05-weespas-relay.md) (unchanged); the implementation plan; dated criteria in `milestones/M13.toml` … `M23.toml` | Hardening work packages in M13 – M17 (governing hardening criteria); adaptive Commerce in M18 – M21, M23 and Relay completion in M22 (criteria PROPOSED, OD-46 / OD-62). The white paper's own §17 ("does not authorise changes to the roadmap") is superseded **for placement only** by this instruction; its other non-goals stand |

#### OD-59 — A cross-service `PE_DATA_MODE` beside the existing tap settings

- **Question.** **Should a new platform-wide setting `PE_DATA_MODE ∈ {real, synthetic}` (hardening assignment §4) be
  introduced, or is the data mode derived from each service's existing environment setting?**
- **Why it matters.** The two-tap direction of 2026-12-17 (CLAUDE.md §2) says the tap is each service's existing
  setting (`COMMERCE_ENV`, `TWIN_ENV`, Weespas `APP_ENV`) — "no new mode". A second switch could disagree with the
  first and let synthetic data run under a production environment, or the reverse.
- **Options.** (a) No new variable: derive the mode from the existing setting, carry per-record origin; (b) add
  `PE_DATA_MODE` as a cross-check that must agree with the environment setting or startup is refused; (c) replace the
  per-service settings with `PE_DATA_MODE`.
- **Recommendation.** (a), or (b) if the Owner wants one visible name across services. Reasoning: the property the
  assignment needs — default real, unknown values refused, synthetic refused in production at startup and per
  operation, origin carried through every service — is achieved by per-record origin plus the existing settings;
  (b) adds a name without adding a second source of truth; (c) rewrites working guards.
- **Implemented safely meanwhile.** (a) is the plan of AC-13H-17. Nothing is built yet.
- **Stays gated.** Any new environment variable for the data mode.

#### OD-60 — Authority and process for development-identity review cases

- **Question.** **Who may resolve the review cases of the standing development seed run `75ba61c48a00fe88` — the
  shop linked to an identity other than its placement candidate's, the two candidates held as
  `geometry_matches_an_existing_asset`, the ambiguous and the unresolved shop reference — and through which
  process?**
- **Why it matters.** Resolution changes identity or reference state; the assignment forbids writing
  `shops.wsp_id` directly, nearest-building matching, forced registration or fabricated identities.
- **Options.** (a) The existing Twin identity review queue with a named reviewer role; (b) the Owner only;
  (c) leave them as permanent documented exceptions of a synthetic run.
- **Recommendation.** (a) for future cases, with (c) acceptable for these four because they are development
  data. Reasoning: they are legitimate outcomes, not defects; forcing them would only make totals look complete.
- **Implemented safely meanwhile.** All four stay as they are; investigation is AC-13H-13.
- **Stays gated.** Any change to these identities, links or references.

#### OD-61 — BIM georeferencing tolerance and formats beyond `pe-bim-ifc-profile/1`

- **Question.** **What georeferencing accuracy may PE state for an owner BIM product, and which formats or archives
  beyond the tested IFC profile (STEP variants, ifcZIP, other exports) are admitted in the first release?**
- **Why it matters.** H15-BIM measures residuals; a tolerance turns a measurement into a claim. Wider formats bring
  archive and external-reference risks (hardening assignment §7).
- **Options.** (a) Report residuals only, no accuracy claim, narrow profile (OD-56 (a)); (b) a stated tolerance per
  georeferencing form once genuine owner files exist; (c) admit selected formats with their own negative-case suites.
- **Recommendation.** (a) until a genuine owner file is processed, then (b) from that evidence. No invented value.
- **Implemented safely meanwhile.** (a).
- **Stays gated.** Any stated georeferencing accuracy; any format outside `pe-bim-ifc-profile/1`.

#### OD-62 — Placement and first supported set of the adaptive Commerce white paper

- **Question.** **Does the Owner approve the white paper's placement in M18 – M21 and M23 (as the implementation plan
  allocates it) and which operating designs, storefront modules and offer types form the first supported set?**
- **Why it matters.** The paper describes eight designs; delivering all at once repeats the "too many capabilities"
  risk (strategy §7). The paper proposes counter retail, table service and seat / ticketing as the proving set.
- **Options.** (a) The plan's allocation and the paper's proving set; (b) a different order driven by pilot
  businesses; (c) defer the paper until after M23.
- **Recommendation.** (a). Reasoning: each design is placed where its foundations already exist (finance for
  accommodation and wholesale, vehicles for seats and rentals), and the proving set exercises three different
  transaction patterns over the shared foundations.
- **Implemented safely meanwhile.** Nothing; existing Commerce capabilities unchanged; AC-18C … AC-23C criteria
  PROPOSED.
- **Stays gated.** Every adaptive Commerce criterion (with OD-46).

| ID | Decision | Depends on | Safe default in force |
|---|---|---|---|
| — | Include unplanned and unimplemented work from M13 onwards | — | **INSTRUCTION (Owner, 2026-12-19)**, carried out in the plan |
| OD-59 | Cross-service `PE_DATA_MODE` | two-tap direction | no new mode; derived from existing settings |
| OD-60 | Development-identity review cases | Twin review queue | cases held / unlinked; investigation recorded |
| OD-61 | BIM georeferencing tolerance; wider formats | a genuine owner file; OD-56 | residuals reported, no claim; narrow profile |
| OD-62 | White-paper placement and first supported set | OD-46 | criteria proposed; nothing built ahead of M18 |
