# 12 — Milestone 5.2, Workstream 1: permanent identity operations, matching and governance

> Status: **implemented** on top of `fe86151` (M5.1c). Everything here extends the M2 spatial foundation
> ([08](08-m2-spatial-foundation.md)) and the M5.1 identity foundation ([11](11-m5-1-identity-foundation.md)); neither
> is rebuilt. Matching quality on real data, identity stability across real releases and every SRV-REF performance
> target are **NOT VERIFIED** (§12). No admission policy is installed: on a database migrated from this repository
> the registry is empty until the owner approves one ([owner-decisions](m5-1/owner-decisions.md) D-1).
>
> **2026-12-04 — Owner decisions.** **D-1 — APPROVED, 4 December 2026**, **D-2 — APPROVED, 4 December 2026**,
> **D-3 — DEFERRED**. The last sentence above is superseded: migration `0015` installs the D-1 admission policies, the
> D-2 authorisation and the operating matcher configuration, and adds the automatic outcome, its reversal and the
> D-3 preparation. What was implemented and verified is in
> [§14](#14-owner-decisions-d-1-and-d-2-2026-12-04); the sections below carry dated corrections where they said
> "no automatic match", "provisional recommendation, not an approved policy" or "all open".

## 1. What this workstream adds

| # | Capability | Where |
|---|---|---|
| 1 | **Registration**: every candidate of an imported M4 run is created (a new permanent asset), reconciled (linked to the asset it already is) or held with the reason | `twin/identity/registration.py`; migration `0009` |
| 2 | **Matching**: the seven documented features in EPSG:32737, persistent version-bound proposals between a candidate and an asset and between two assets | `twin_match_evaluate()` (`0009`); `twin/identity/matching.py` |
| 3 | **Adjudication**: a reviewer's decision (`same`, `different`, `split`, `merge`, `not_a_building`) filed by the API and applied by the worker, with full audit | `twin/identity/adjudication.py`; `adjudication_request`, `identity_adjudication` |
| 4 | **Lifecycle**: geometry refinement, extension, source removal, physical split, physical merge into a new identity, replacement — each with lineage | `twin/identity/lifecycle.py` |
| 5 | **Property hierarchy**: optional parcels, building parts, restricted dwellings; bi-temporal relations | `twin/identity/hierarchy.py`; `asset_registration`, `asset_hierarchy` |
| 6 | **Twin API**: identity and spatial lookup, references, lineage, proposals, the review queue, decisions | `twin/api/` (FastAPI; `uvicorn PE.twin.api.app:app`) |
| 7 | **Reviewer interface**: the identity-review workbench of the twin web client | `InSAR-Final-main/frontend/src/components/identity/` (`?view=identity`) |

Not in this workstream (Workstream 2): re-pointing `weespas/services/insar_resolver.py`, Weespas listing and
Commerce shop integration, InSAR application-level identity changes. The contracts they need are in §11.

## 2. Four operations that are never conflated

| Operation | What it is | What it never does |
|---|---|---|
| **Asset creation** (issuance) | an eligible candidate is admitted under an approved policy: one transaction, one `wsp_id` (M5.1 `admit`) | decide that the new asset matches, duplicates or replaces another |
| **Source-reference reconciliation** | a candidate whose member records all already refer to ONE active asset is linked to it (`identity_resolution`, kind `source_record_identity`); no identity is minted, no reference is added | attach a record the asset does not already hold |
| **Proposed matching** | the matcher records what the evidence suggests about two subjects (`match_proposal`, `authority = non_authoritative_proposal`) | change an identity, a reference or a candidate's state |
| **Authoritative adjudication** | an authenticated, authorised reviewer's decision, applied under the database's identity rules (`identity_adjudication`) | happen without a reviewer: there is no automatic match |

> **Correction, 2026-12-04 (D-2 approved).** There is now a fourth operation, also never conflated with the others:
> **automatic match** — a candidate that the *operating* configuration classifies as an unambiguous match of one
> active building is attached to that building's identity without a reviewer (`identity_resolution`, kind
> `automatic_match`; §14.3). It creates, changes, merges and ends no identity, it is reversible, and it never
> concerns two existing identities — those are still decided by adjudication only.

The **issuance guard** connects the first and the third: registration does not issue an identity to a candidate whose
geometry matches an active asset in the review or automatic band — it holds it (`held_for_review`) until a reviewer
decided that pair. `different` releases the candidate; `same` attaches its records to the asset. A marginal overlap
or a shared wall (distinct band) holds nothing.

## 3. Schema (`0009_m5_2_identity_operations.sql`; hardened by `0010`, §12a)

Additive: no table, column, index, trigger or grant of `0001`–`0008` is removed, and the files and checksums of the
earlier migrations are unchanged.

| Object | Kind | Purpose |
|---|---|---|
| `twin_match_prepare`, `twin_match_evaluate` | functions (immutable) | geometry preparation (repair, CRS, polygon extraction — each recorded) and the features, rule, score and band of a pair |
| `twin_evidence_fingerprint`, `twin_candidate_records_key` | functions | the value a proposal and a decision are bound to |
| `match_run`, `match_proposal` | tables | one matcher execution with its configuration; one proposal per state of the evidence, method and configuration |
| `adjudication_request` | table, append-only | what a reviewer filed: outcome, reason, payload, the evidence fingerprint, the reviewer and how the session was verified |
| `identity_adjudication` | table, append-only | the decision: `applied` with before / after state, lineage events and affected assets — or `refused` with the reason |
| `identity_resolution`, `identity_resolution_member` | tables, append-only | candidate → asset link (`source_record_identity` or `adjudicated_same`) and the member records it covers |
| `asset_registration`, `asset_hierarchy` | tables | parcels / parts / dwellings with mandatory provenance; bi-temporal parent–child relations |
| `restricted_access_audit` | table, append-only | every read of restricted relations through the API: who, what, when, why |
| `v_asset_current_geometry`, `v_candidate_resolution`, `v_match_proposal_state`, `v_attribute_current` | views | current geometry; the identity a candidate stands for; the derived state of a proposal; the 04 §5 attribute precedence with `has_conflict` |
| `ux_asset_geometry_current` | unique partial index | exactly one current (not superseded) geometry version per asset |
| `asset_lineage.actor_subject`, `.adjudication_request_uid` | columns | the authenticated subject and the request a lineage event follows from (11 §11) |
| `asset_lineage.event_type` | CHECK widened | adds `source_reference_added`, `source_reference_removed` (administrative corrections) |

Two functions of earlier migrations are re-defined with `CREATE OR REPLACE` (the triggers that call them are
untouched):

- `twin_asset_xref_source_record_check` (`0008`) is **widened by one case**: a cross-reference to a source record may
  also be written for a record named in an `identity_resolution` of that asset that follows from an applied `same`.
- `twin_asset_lineage_check` (`0007`) is **narrowed** for event shapes M5.1 never wrote: a split names one parent and
  at least two new assets; a merge one resulting asset; a refinement, an extension or a reference event keeps the
  identity; a replacement names one new asset.

One trigger is added to a table of `0007`: `trg_identity_admission_not_resolved` — a candidate that was resolved to
an existing asset cannot also be admitted as a second one (and `twin_identity_resolution_check` refuses the reverse).

Rules the database enforces from here on (every role except a superuser):

- a proposal is never an identity decision (`authority` is a constant) and never a probability (`score_kind` is a
  constant); a proposed match is always flagged for review (`CHECK`), whatever its band;
- a request names the evidence fingerprint of its proposal — another fingerprint is refused; a decision equals its
  request (proposal, outcome, reviewer, role, reason, fingerprint); ONE decision can be applied per state of the
  evidence (`ux_identity_adjudication_applied`);
- a `same` resolution needs a reviewed `same` request about exactly that candidate and asset, and at COMMIT an
  applied decision; a resolution is complete at COMMIT (every member record has an open reference on the asset);
- a parcel, building part or dwelling that is not simulated exists only with a registration that names its
  provenance, and cannot claim a better origin than that record; a dwelling is `restricted`;
- hierarchy relations are checked for kind, need two active assets when current, and are closed, never edited.

## 4. Registration (`python -m PE.twin.identity register`)

For each open candidate, in `candidate_id` order:

1. **Referenced records.** All member records have an open reference on one active asset → `reconciled`
   (`identity_resolution`). Some, or several assets, or an asset that has ended → `held_partial_reference`.
2. **Policy.** Outside the policy (M4 status, number of sources, M4 review flag, source list, detection
   confidence — all from the M4 output contract) → `not_eligible` with the rule. The database decides again on
   every admission; this step only avoids asking for what the policy visibly excludes.
3. **Issuance guard** (§2) → `held_for_review`.
4. **Admission** with the deterministic idempotency key `register:<run>:<candidate>:<policy>/<version>` → `created`.

Replaying a run creates nothing. One registration runs at a time (a session advisory lock). The report gives the
counts in total, by county and by source combination, with the reasons.

Identity stability does not rest on geometry or on a source identifier: an identity is issued once per admission
(`UNIQUE (run_no, candidate_id)`, `ux_identity_admission_member_record`), a later candidate reaches it through its
source records (reconciliation) or through a reviewer (`same`), and the ULID is random.

## 5. Matching (`python -m PE.twin.identity match`)

- **Subjects.** Open candidates of a run against active building assets (`candidate_asset`), and active assets
  against each other (`asset_asset`). Candidate generation is the GiST spatial join on stored geometry.
- **Features** (04 §3.3), all in EPSG:32737: IoU, overlap of the smaller polygon, centroid distance, discrete
  Hausdorff distance, area ratio, source confidence (recorded, not scored), height agreement where both heights
  exist. A missing value is `not_available`, never a disagreement.
- **Geometry handling.** NULL, empty, undeclared CRS and non-areal geometries give `not_comparable` with the reason
  and no number; an invalid geometry is repaired and the repair is recorded; another declared CRS is transformed
  and recorded; multipart footprints are compared whole.
- **Score.** The rule baseline of 04 §3.3 / M4 (`R1` … `R5` → 0.9 … 0.1; `R0` no overlap). It is an **uncalibrated
  rank**, not a probability. Bands: ≥ 0.85 automatic, 0.50–0.85 review, < 0.50 distinct — the documented
  **provisional** recommendation, not an approved policy. A height that disagrees removes a pair from the automatic
  band. *(2026-12-04: the thresholds are unchanged and still provisional and uncalibrated; what changed with D-2 is
  that the automatic band may now have an automatic outcome where the automatic mode operates — §14.3.)*
- **Operating mode.** `review_every_proposed_match`: every proposed match (automatic or review band) is queued; a
  proposed non-match is recorded and not queued. Any other mode is refused — `match_validation` is empty.
  *(Correction, 2026-12-04: two modes exist — `review_every_proposed_match` and `automatic_unambiguous_match`. Which
  one operates is the configuration promoted for the scope of the evidence (`match_config_promotion`): production —
  the automatic mode, on the D-2 authorisation recorded in `match_validation`; a test database — none unless its
  fixture promotes one. A call cannot switch a mode on. §14.2, §14.3.)*
- **Not one-to-one.** Every overlapping pair is recorded. `relationship` (`one_to_one`, `one_to_many`,
  `many_to_one`, `many_to_many`) labels a candidate over several assets or an asset under several candidates.
- **Reuse of M4.** Where the asset was built from footprints of the same run, the pairs M4 itself evaluated between
  the two subjects' footprints are stored with the proposal (`m4_pairs`).
- **Deterministic.** The same inputs and configuration give the same proposals; a repeated run stores nothing.

**Review-queue rate** (`queue-rate`): unique eligible candidate groups requiring human review ÷ eligible candidate
groups evaluated, with numerator, denominator and breakdowns by county and source combination. A decided candidate
still counts; a rejected one leaves both. The 10 % of 05 §6.2 is reported as a proposed target and never applied.

## 6. Adjudication

Two steps and two credentials. The API files an `adjudication_request` with the `twin_reviewer` credential — the
only table that credential can write besides the access audit. `python -m PE.twin.identity adjudications --watch`
applies it as `twin_worker`, in one transaction, under every identity rule of the database; a refusal is recorded
with its reason and changes nothing.

| Outcome | Effect |
|---|---|
| `same` | the candidate's records are registered on the asset (`identity_resolution` `adjudicated_same`, references `reviewed`, lineage `source_reference_added`); no identity is created or ended. Refused for two assets — that is a duplicate |
| `different` | nothing changes; the decision stands for this evidence, so the pair is not proposed again and the candidate is released for registration |
| `split` | the asset ends (`split`); each named candidate is admitted as a new identity under a reviewer policy; lineage `split` (parent → children). All or nothing |
| `merge` / `duplicate_correction` | two identities of one unchanged building: the earliest `created_at`, then the lexically smaller `wsp_id`, is kept — the reviewer does not choose; the other is retired and its references are carried over; lineage `duplicate_correction` (administrative, never `merge`) |
| `merge` / `physical_merge` | separate structures became one: the old identities end (`merged`), the named candidate is admitted as the new identity; lineage `merge` (physical change) |
| `not_a_building` | the candidate is rejected (`identity_decision`), or the named asset is retired; every source record and reference stays |

A new identity is created only by an admission under a policy that allows reviewer decisions. None is installed:
until the owner approves one, `split` and `physical_merge` are refused and say so.
*(Correction, 2026-12-04: migration `0015` installs `owner.d-1.reviewer/1` for production evidence — D-2 sends
ambiguous and conflicting cases to this adjudication, and its successor identities are admitted under that policy,
limited to the D-1 sources. OD-6 / OD-16 — who may record a physical merge or split, and whether a second person
must confirm — are unchanged and still open: the policy makes the path work, it does not answer them.)*

**Version binding.** `evidence_fingerprint` hashes the candidate's member source-record keys (source, release, file,
record) and geometry hash, and the asset's id, geometry version and geometry hash. When the evidence changes — a
refined asset geometry, another release of a record — the earlier decision stays exactly as recorded and is not
applied to the new evidence; the matcher stores a new proposal that names the proposal it supersedes and the earlier
decision (`prior_adjudication_uid`), and it is reviewed again. Unchanged evidence is never proposed twice.

## 7. Lifecycle

| Event | Operation | Identity |
|---|---|---|
| Initial creation | `admission.admit` / `register` | new `wsp_id` |
| Source added | `same` adjudication | kept; lineage `source_reference_added` |
| Source removed | `lifecycle.remove_source_reference` | kept; the reference is closed, lineage `source_reference_removed` |
| Geometry refined | `lifecycle.refine_geometry` | kept; the current version is closed, a new one recorded with its provenance |
| Extension / modification | `lifecycle.extend` | kept; new version valid from the change; lineage `extension` |
| Source update (new release) | reconciliation or `same` | kept; the new record refers to the same `wsp_id` |
| Duplicate correction | `merge` / `duplicate_correction` | the earlier identity kept; the duplicate retired |
| Genuine merge | `merge` / `physical_merge` | old identities `merged`; one new identity |
| Physical split | `split` | parent `split`; new child identities |
| Demolition | `lifecycle.demolish` | `demolished`; never reused; parts and dwellings end with it |
| Replacement | `lifecycle.replace_tx` | old `demolished`; lineage `replaced_by` to the new identity |
| Retirement | `lifecycle.retire` / `not_a_building` | `retired`; reversible only by `reinstate` |

An identity that has ended is still found by its `wsp_id`; `lifecycle.identity_state` and the API follow the lineage
to the identities that replaced it. Observations are never re-pointed.

## 8. Property hierarchy

`parcel ─contains→ building ─has part→ building_part ─has dwelling→ dwelling` (a dwelling may also hang directly
off a building). Each level is an asset with its own `wsp_id`; a building needs none of the others.

- Relations are bi-temporal: `valid_from` / `valid_to` (the world), `recorded_at` / `superseded_at` (the registry).
  `children()` / `parents()` take `valid_at` and `known_at`.
- Provenance is mandatory (database rule); unit attributes are `attribute_assertion` rows.
- Nothing legal or personal is stored: no ownership, title, tenure, tenant or occupant — the module refuses such
  attributes and the tables have no column for them. A parcel is a spatial unit a source describes.
- Dwellings are restricted in the database and withheld by the API unless a reviewer asks with a reason, which is
  audited first.
- **Limits.** No parcel or dwelling source exists in the catalogue, so with real data the hierarchy is empty. The
  DPIA that 06 §2 requires before dwelling data is processed has not been done (D-6), and the owner-decision register
  schedules the hierarchy decision for M5.3 (D-5): the capability exists and is tested on synthetic units; real
  dwelling records must not be loaded before the DPIA.

## 9. The twin API (`twin/api/`)

One deployable. Contract: `/openapi.json`, `/docs`. Every `/v1` path requires a Weespas session; `[R]` = reviewer.

| Method and path | Purpose |
|---|---|
| `GET /v1/assets?bbox=…` · `?lon=&lat=&radius_m=` · `POST /v1/assets/search` | spatial lookup of building assets (bbox ≤ 1 km², ≤ 1 000 features, keyset pagination) |
| `GET /v1/assets/{wsp_id}` | identity status, validity, current geometry, where an ended identity leads |
| `GET /v1/assets/{wsp_id}/xrefs` · `/geometry-versions` · `/lineage` · `/attributes` · `/hierarchy` | references, versions, lifecycle, attributes, permitted hierarchy |
| `GET /v1/xrefs/resolve?source_id=&external_id=` | the building an external identifier refers to |
| `GET /v1/candidates/{run}/{candidate_id}` `[R]` | a candidate, its member records, the identity it resolves to |
| `GET /v1/match-proposals` · `/{uid}` `[R]` | proposals and one proposal with all its evidence |
| `GET /v1/review-queue` · `/rate` `[R]` | open items needing a decision; the queue rate of a run |
| `POST /v1/match-proposals/{uid}/adjudications` `[R]` | file a decision (`Idempotency-Key` required; version-bound) |
| `GET /v1/adjudications/{request_uid}` · `GET /v1/assets/{wsp_id}/adjudications` `[R]` | a decision and the decision history |
| `GET /v1/me` · `/healthz` · `/readyz` | the session's permissions; liveness; readiness |

- **Authentication.** RS256 tokens of Weespas, verified with the public key only; on every request the Weespas
  session authority is asked (`POST /internal/auth/introspect`) whether the session is in force and what the
  account's role is now. The role used is the authority's answer, never the token's claim. No answer → 503.
- **Authorisation.** Any signed-in user: assets. Reviewer roles (`TWIN_REVIEWER_ROLES`, default `staff,admin`;
  `professional` is refused at start-up): candidates, proposals, the queue, decisions, restricted relations.
- **Errors.** `{"error": {"code", "message", "request_id", "details?"}}` — 400, 401, 403, 404, 409
  (`stale_evidence`, `idempotency_conflict`, `decision_refused`), 413, 422, 503.
- **Decisions.** 201 applied · 200 replay · 202 filed and pending · 409 refused. The API waits up to
  `TWIN_API_DECISION_WAIT_S` for the worker.
- **Nothing is anonymous** except liveness and readiness: the licences of the footprint sources are not verified
  (D-4), so geometry and references are shown only to a signed-in user. The API must not be exposed publicly before
  that legal review.

## 10. Roles and privileges

| Role | Used by | May |
|---|---|---|
| `twin_api` | the API, every read | SELECT |
| `twin_reviewer` (new) | the API, decisions and restricted reads | SELECT; INSERT on `adjudication_request` and `restricted_access_audit` only |
| `twin_worker` | registration, matching, the adjudication worker | as M5.1 (no UPDATE / DELETE on append-only tables) |

`twin_reviewer` is a *submitter* role of the privilege model (`ops/db/privileges.py`, `RoleModel.submitters`): the
audit checks that it holds exactly SELECT plus INSERT on its two tables. The API holds no credential that can change
an identity. The Weespas side: `TWIN_INTROSPECTION_SECRET`, a third introspection caller limited to the audience of
the token the twin web client holds.

## 11. Contracts for Workstream 2

> Workstream 2 has since been implemented against these contracts (not accepted): see
> [13](13-m5-2-ws2-application-integration.md). The text below is the contract as WS1 left it.

- `asset_xref` accepts any catalogued `source_id` with a non-`srk1:` `external_id`; the `0008` rule and the
  one-open-reference index apply to source records only. Registering `insar` `building_id`, Weespas `property.id`
  and Commerce `shop.id` needs their `data_source` rows (a migration) — none is added here, because nothing in this
  workstream produces such a reference.
- `GET /v1/xrefs/resolve` already answers for any `source_id`; `GET /v1/assets?lon=&lat=` is the point lookup the
  Weespas resolver needs. A native identifier is a reference, never a `wsp_id`.
- A dedicated token scope and minter for the twin (today the twin API accepts the scope of the token the twin web
  client already holds) is a Workstream 2 item.

## 12. What is NOT VERIFIED

| Item | Why |
|---|---|
| Auto-merge precision ≥ 0.97, match recall ≥ 0.90 (real data) | no labelled real pairs exist (≥ 500 per county are needed); none are fabricated. Synthetic pairs (§12b) are not a substitute |
| Review-queue rate ≤ 10 % | measured only on synthetic fixtures; the policy and its validation are not approved *(2026-12-04: automatic matching is authorised — D-2 — but the 10 % target is still PROPOSED and no real-data rate exists)* |
| Identity stability ≥ 0.99 | needs two real consecutive source releases; `measure.identity_stability` reports the measurement |
| P-01 / P-03 API latency, county-scale matching | DEV measurements on a bounded synthetic workload only ([performance](m5-1/performance-and-resources.md) for M5.1) |
| Real-data registration | no production policy is installed (owner decision D-1) — *superseded 2026-12-04: D-1 is approved and the policies are installed (§14.1); the full-scale registration itself has not been run (post-engineering data population)*. M5.1's full-scale evidence import was **loaded and verified on 2026-12-02** ([report](m5-1/full-scale-verification-report.md)) — until then this row read "not signed off (deferred to after the engineering phase)"; the import admitted no permanent identity |
| Parcels and dwellings with real data | no source; DPIA outstanding |

## 12a. WS1.b hardening (migration `0010_m5_2_identity_hardening.sql`)

WS1.b reviewed the WS1.a implementation, reproduced each defect below with a test, and corrected it. Nothing of the
architecture changed: the four operations, the two-credential write path, the role model and the identifier are as
described above. `0001`–`0009` are byte-identical to the commits that introduced them; `0010` is forward-only and
re-defines five trigger functions of `0009` (each the `0009` text plus marked lines) and adds two triggers.

| Defect in WS1.a | Correction | Where |
|---|---|---|
| A decision was applied to **stale evidence** when an asset's geometry had changed and the matcher had not run again (staleness was inferred from a later proposal existing) | the worker compares the proposal's geometry versions with the current ones under the asset row locks, and the database refuses an applied decision whose proposal names another version | `adjudication._stale_evidence`, `twin_identity_adjudication_check` |
| A request with a wrongly typed payload **crashed the worker**; after a restart it was the oldest pending request again, and every later decision waited for ever | `validate()` checks types; the worker validates again; a request it cannot execute is recorded as *refused*; a lost connection leaves it pending and the requests behind it are still decided; the loop survives a failed pass | `adjudication.validate`, `_apply_once`, `apply_pending`, `serve` |
| Decisions on **different proposals about one asset** raced (the asset was read without a lock): a record could be attached to an identity being retired | the proposal's assets are locked for the decision; the resolution and hierarchy triggers read the asset `FOR SHARE` | `_apply_once`, `0010` |
| A **physical merge** could end any building named in the request | every merged asset must overlap the successor's footprint | `adjudication._do_merge` |
| A **corrected duplicate could be reinstated**: two live identities on one building, undecidable | refused | `lifecycle.reinstate` |
| Units of a duplicate stayed current on the retired identity; a retired building kept active units | a duplicate correction carries parts, dwellings and the parcel relation to the surviving identity (system-time correction); a retirement withdraws the units | `lifecycle._carry_hierarchy`, `retire_tx` |
| Two parcel relations could **overlap in valid time**; a dwelling could be in **two buildings**; an ended unit could be set active again | refused by the hierarchy trigger; `trg_asset_unit_final_state` | `0010` |
| A lineage `merge` could name its successor among the merged assets; a split could name one child twice | refused | `0010` |
| The reviewer credential could write `submitted_at` / `recorded_by` (the queue is oldest-first) | assigned by the server | `0010` |
| Identifier patterns used `$`: an identifier followed by a line feed was accepted | `\Z` / `fullmatch` everywhere | `identity/keys.py`, `api/app.py` |
| Reviewers read a **dwelling by its identifier** with no reason and no audit record | every by-identifier read of a restricted record needs `X-Access-Reason` and is recorded before data is returned | `api/app.py` (`_restricted_gate`) |
| Every signed-in user was told whether a building **has dwelling records** | `restricted_relations: not_disclosed` for every session that is not a reviewer | `api/app.py` |
| Request bodies were read and parsed **before authentication**, without a limit | 256 kB limit in an ASGI middleware, before parsing | `api/app.py` (`_BodyLimit`) |
| Wrongly typed cursors, NUL characters and driver errors surfaced as `503 database_unavailable` or a bare `500` | typed cursors (422); one error envelope for every failure, faults included (`500 internal_error`, no internals) | `api/queries.py`, `api/app.py` |
| The reviewer's token hash and session id were echoed inside `evidence.authorization` | redacted in every response | `api/app.py` |
| The API started with **any** database credential | at start-up the database is asked what both roles may do; a read credential that can write, or a review credential that can do more than its two INSERTs, is refused | `api/app.py` (`verify_credentials`) |
| `TWIN_REVIEWER_ROLES` accepted any role but `professional` | only `staff`, `admin` | `api/config.py` |
| `/readyz` did a database and an authority round trip per anonymous request; `/docs` loaded scripts from a CDN in production | 2 s answer cache; interactive docs are development-only; the gateway block routes `/v1/` only | `api/app.py`, `deploy/insar-gateway.conf` |
| The point lookup could not use the spatial index (every current footprint was read per click); the asset–asset matcher joined a materialised CTE with itself (quadratic) | an index-supported box that contains the search circle, then the exact geodesic test; the second side of the matcher's join reads the indexed table | `api/queries.py`, `identity/matching.py` |
| Per-asset lists were unbounded; the decision history returned the *oldest* 100 | the newest 500 / 100, oldest first | `api/queries.py`, `adjudication.history` |

Known limits that WS1.b did **not** change (each needs a decision, not a patch):

- A split is refused when a child candidate rests on a source record the parent was admitted from (a record refers
  to one asset at a time; the parent keeps its references). The most natural split of a wrongly grouped candidate
  therefore needs the parent's reference to be removed first (`lifecycle.remove_source_reference`).
- One applied decision per state of the evidence is final. A candidate of a later run with the same records and
  geometry as one decided `not_a_building` stays held (not registered, not queued) until the evidence changes.
- A demolished building keeps its (historical) parcel relation open in valid time.
- A reviewer's request id in the audit record is the client's `X-Request-ID` when one is sent.
- The registration lock is a session lock on its own connection; if that connection is lost mid-run a second run
  could start (identities are still unique per candidate and per source record by constraint).
- ~~`TWIN_ENV` defaults to `development` when unset (M2 behaviour); the production template uses `http://` to the
  internal session authority.~~ Corrected by the residual hardening (m5-2/ws1-residual-hardening-report.md §6): the
  API requires an explicit `TWIN_ENV`, and production requires `https` to the authority (loopback excepted).
  (`twin/db.py` — migrations, workers — still reads an unset `TWIN_ENV` as development.)

Tests: `twin/tests/test_identity_ws1b_hardening.py`, `test_twin_api_hardening.py`, the additions to
`test_identity_m5_2_migration.py` (interrupted and failed migrations, the 9 → 10 upgrade of a database that already
holds WS1.a decisions and hierarchy), three more browser tests (`different`, `not a building`, physical merge).
Like-for-like performance comparison against the WS1.a commit: `dev/m5/identity_ops_compare.py`.

## 12b. Validation on realistic synthetic data (WS1.b acceptance closure)

**Synthetic matching validation: measured (below). Operational matching quality using real data: `NOT VERIFIED`.**
The two statements are separate and the first never substitutes for the second.

No approved, independently labelled real-world reference dataset exists (D-3). Until one does, the matcher is
validated on a synthetic set that emulates the conditions the platform is expected to meet.

**Generator** — `dev/m5/synthetic_pairs.py` (`pe-m5-2-synthetic-pairs` 1.0.0; standard-library Python; seed 5201;
deterministic: `pairs.jsonl` of the default set has SHA-256 `8500a5bc…0292`, pinned by `test_synthetic_pairs.py`).
1 800 pairs, 600 per profile:

| Profile | Emulates | Assumed positional-error multiplier |
|---|---|---:|
| `dense_urban` | regular blocks, shared walls and narrow passages, multi-storey, some large footprints | 1.0 |
| `dense_irregular` | small (3–9 m), irregular, closely packed, randomly oriented structures | 1.25 |
| `periurban_rural` | sparse homesteads, farm buildings, large sheds; 3° from the central meridian, next to the UTM 36S / 37S boundary | 1.6 |

Four assumed source models (survey-grade reference; two ML footprint sources with different georeferencing error,
regularisation and attributes; volunteered digitising), two releases, fifteen scenarios: the same building across
sources, within one source, across releases, after an extension, as difficult geometry (multipart, self-intersecting,
spike, repeated vertices, courtyard); different buildings with a shared wall, a narrow gap, far apart, a replacement
on the same site, a small structure inside a larger outline; one outline over two buildings, a part of a building,
a merge and a split event; and unusable geometry (empty, no CRS, point, line, zero area). About a third of all sides
are delivered in EPSG:4326, 3857 or 32736 instead of 32737, written by the generator's **own** projection formulas
(they agree with PostGIS / PROJ to < 0.1 mm on control points).

**Ground truth is independent of the matcher.** The generator invents the true buildings and their history first.
A label follows from *which true buildings the two drawings depict*: the same single building → `same`; overlapping
sets, or a split / merge lineage → `partial` (a relation only a person can settle); disjoint → `different` (a
replacement is a new identity); an unusable side → `not_comparable`. No overlap or score is computed to assign a
label; the module imports nothing of the twin package or a database (asserted by a test).

**Evaluation** — `dev/m5/synthetic_matching_eval.py` applies `twin_match_evaluate()` with the matcher's canonical
configuration to every pair, as the read-only role `twin_api`, on a disposable cluster.

Results (default configuration; synthetic; 95 % Wilson intervals in the evidence file):

| Truth \ band | automatic-match band | review band | distinct band | not comparable |
|---|---:|---:|---:|---:|
| same (900) | 412 | 313 | 175 | 0 |
| partial (220) | 15 | 176 | 29 | 0 |
| different (630) | 11 | 90 | 529 | 0 |
| not comparable (50) | 0 | 0 | 0 | 50 |

| Measure | Dense urban | Dense irregular | Peri-urban / rural | All |
|---|---:|---:|---:|---:|
| Proposal recall (same building in the automatic or review band) | 0.993 | 0.614 | 0.806 | 0.806 |
| Proposal precision (same / (same + different) among proposed) | 0.894 | 0.850 | 0.879 | 0.878 |
| Would-be automatic band: precision | 0.960 | 0.917 | 0.928 | 0.941 |
| Would-be automatic band: recall | 0.669 | 0.270 | 0.434 | 0.458 |
| Would-be wrong automatic matches (different + partial in the automatic band) | 8 | 7 | 11 | 26 |
| Partial relations surfaced for review | 0.975 | 0.729 | 0.886 | 0.868 |
| Share of pairs a reviewer would see (current mode) | 0.667 | 0.428 | 0.600 | 0.565 |

What the synthetic results show about the software (not about the world):

- Unusable geometry is always recognised (50 / 50) and usable geometry is always compared, whatever its CRS or
  validity (no usable pair came back `not_comparable`; multipart and invalid rings are repaired and reported).
- The rule baseline misses the same building when the assumed offsets are large relative to the footprint: recall
  falls from 0.99 (urban) to 0.61 (small irregular structures). A missed pair is not proposed — under a policy that
  admits unmatched candidates it would become a second identity, to be corrected later as a duplicate.
- A replacement on the same site cannot be told from the old building by geometry: 65 of 85 such pairs are
  proposed, 10 in the automatic band. With heights on both sides a disagreeing height keeps a pair out of the
  automatic band (0 `same` pairs had disagreeing heights; 23 `different` pairs did) — but most sides have no height.
- The would-be automatic band is **below the proposed 0.97 precision** in every profile (0.94 overall, 26 wrong
  matches in 438). Raising `match_iou` to 0.6 gives 0.977 at a recall of 0.37; 0.7 gives 1.0 at 0.26 — the sweep is
  an evaluation, not a recommendation: thresholds are tuned on approved real data, not on a generator's assumptions.
- Results are deterministic: identical on repetition, in another input order and on a second database.

**Operating restrictions — unchanged.** Bands stay provisional (≥ 0.85 proposed automatic-match candidate band,
0.50–0.85 review, < 0.50 proposed distinct). `review_every_proposed_match` is the only operating mode; a
configuration asking for an automatic mode is refused. Automatic cross-source merging needs approved real-data
validation and the owner's authorisation (D-2). Nothing in a synthetic evaluation changes any of this.

> **Correction, 2026-12-04.** The Owner's authorisation was given (**D-2 — APPROVED, 4 December 2026**) without
> real-data validation, which is deferred (**D-3 — DEFERRED**). The bands are unchanged and still provisional; the
> automatic mode exists and operates for production evidence (§14.2, §14.3). It is still true that nothing in a
> synthetic evaluation changes an operating configuration: only an approved promotion does (§14.5).

## 12c. Planned: staff-operated reference data and calibration — NOT IMPLEMENTED

**Status: design direction only. Nothing in this section exists in the code.** There is no upload interface, no
reference-data registry beyond the two empty label tables of M5.1, no evaluation pipeline that runs on upload, no
calibration profile and no approval workflow. WS1.b documents the intent so that the later design starts from it.

> **2026-12-04 (M7) — partly superseded.** The database and service side of this direction now exists, as the
> preparation of D-3 (§14.5): label sets with a declared purpose and no pair shared between calibration and
> evaluation, stored evaluations and calibrations bound to a label version, versioned candidate configurations,
> promotion by an approved record, rollback. It was verified on synthetic labels only. Still not implemented here:
> the management interface, labelling quality control, monitoring and drift detection, and — because D-3 is deferred
> — any real reference dataset. The staff upload path is the M7 CSV-contribution workstream's and is documented by it.

**Why.** Today a new labelled dataset could only be used by an engineer: loading labels, running a measurement and
changing thresholds are code and migration work. The intended operating model is that authorised staff — engineers,
surveyors, geospatial analysts and other explicitly authorised data-quality personnel — manage reference data
through the application, and that routine uploads and recalibration need **no application-code change**.

**Intended workflow.**

| # | Step | What the system would do | Exists today |
|---|---|---|---|
| 1 | Upload | an authorised staff member uploads an independently labelled reference dataset through the Weespas application | no |
| 2 | Validate | file structure, schema, CRS, geometry validity, metadata, provenance, licence and label completeness are checked; a file that fails is refused with reasons | no (the M5.1 importer validates M4 runs, not label files) |
| 3 | Register | the dataset is versioned and registered immutably: who, when, source, method of labelling, licence, checksum | partly: `match_label_set` / `match_label` (0007) can hold a label set with its `reference_class`; nothing writes them |
| 4 | Evaluate | matching is evaluated against the independent labels automatically | partly: `measure.match_quality()` computes precision / recall per county and band from stored labels; `dev/m5/synthetic_matching_eval.py` shows the evaluation on synthetic pairs |
| 5 | Report | precision, recall, false-positive and false-negative rates, calibration of the score, behaviour by geographic and building condition | synthetic only (§12b) |
| 6 | Diagnose | weaknesses are identified and calibration recommendations prepared | no |
| 7 | Profile | a versioned calibration profile is created: dataset versions, parameters, evaluation results, limitations | no (the matcher configuration is already canonical, hashed and stored with every proposal — the natural carrier of a profile) |
| 8 | Approve | an authorised approver — not the uploader, not the calibration run — reviews and approves activation | no (`match_validation` and `identity_policy` rows are written only by a reviewed migration carrying an approval reference; an in-application approval is future work) |
| 9 | Operate | approved profiles are compared, monitored for drift, rolled back and audited | no |

**Rules the design must keep** (they are constraints of the current implementation too):

- An uploaded file is **not** ground truth because it was uploaded. Labels must be independently established (people
  who do not see the matcher's or M4's decision) and the label set says so (`reference_class`).
- Data used to calibrate and data used to evaluate are **separate** (training / calibration vs. holdout), or the
  evaluation is leaked.
- Labels that are not approved cannot establish operational matching quality.
- A calibration run cannot approve its own production policy: approval is a separate, authorised, audited act.
- A high score never authorises an identity merge. Whatever a future profile says, an identity changes only through
  an authorised decision; automatic cross-source merging additionally needs approved real-data validation and the
  owner's authorisation (D-2). *(2026-12-04: the authorisation is given; the validation is D-3, deferred. A score
  still never merges two identities — the automatic outcome attaches a candidate's records to ONE existing
  identity and nothing else, §14.3.)*
- Reference data is subject to the same licence and privacy rules as any other source (D-4, D-6).

**Dependencies and outstanding design work** (none started):

1. A reference-data schema and file standard (formats, CRS rules, required metadata and provenance, label
   vocabulary: at least `same` / `different` / partial relations / not a building; pair and footprint levels).
2. Authorisation: which Weespas roles upload, which approve; separation of duties; audit of every step.
3. Storage and versioning of reference datasets; immutability; retention; licence and privacy classification.
4. Sampling and labelling methodology with quality control (double labelling, agreement measures) — owner
   decision D-3 commissions the first sample.
5. The evaluation pipeline as a service: stratification, confidence intervals, minimum sample sizes, holdout
   management, reports.
6. Calibration: what may be tuned (rule thresholds, bands, a calibrated score replacing the rule baseline),
   how recommendations are generated, how a profile is validated before approval.
7. Activation, monitoring, drift detection and rollback of profiles; their effect on open proposals and on the
   review queue (a proposal is bound to a configuration hash).
8. The upload and management interfaces (web client), their API and their tests.

This is a separate engineering workstream with its own design review. It is not part of M5.2 WS1 or WS1.b and is
not WS2.

## 12d. Acceptance closure: what was verified, how to reproduce it, what remains

> **Superseded in part by the residual hardening** ([m5-2/ws1-residual-hardening-report.md](m5-2/ws1-residual-hardening-report.md)):
> the twin API now refuses to start without an explicit `TWIN_ENV`; production requires `https` to the session authority
> (loopback excepted) and serves no `/docs`, `/redoc` or `/openapi.json`; identity review is an explicit grant in
> production (a staff / admin role is necessary, not sufficient — no reviewer is named by default); refusals and
> reviewer operations are audit events; real dwelling records are refused at registration until D-6 / OD-12 are
> decided; Weespas accepts only its own access tokens on its API. Statements below that say otherwise describe
> `616a882`.
>
> **Superseded in part by the acceptance-gap closure** ([m5-2/ws1-acceptance-gap-closure-report.md](m5-2/ws1-acceptance-gap-closure-report.md)):
> security findings attributed per revision (WS1.a introduced three CRITICAL dev-only dependency advisories — remediated;
> the dependency gate is now lock-aware); the M3 crash located in test 28 and not reproduced in 48 fresh-process runs
> (root cause unexplained); a paired WS1.a / WS1.b performance campaign at 1 / 5 / 20 callers; the session-ended
> browser test corrected; the API's default port moved to 8005 (8003 is commerce's); the owner decision register
> OD-1 … OD-12 and a real-world ground-truth plan. Its final acceptance matrix is the current status.

Evidence of the WS1.b acceptance closure is written under the ignored `.ci-work/m5-2/ws1b-closure/` (reports, raw
logs, JUnit files, datasets, per-run records); it is not part of the repository. Every result can be reproduced:

```bash
PY=.ci-work/venvs/twin/bin/python; ALIAS=$(mktemp -d); ln -s "$PWD" "$ALIAS/PE"; export PYTHONPATH=$ALIAS
bash ci/test-backend.sh twin                      # M3 QA unit tests + the whole Twin suite (disposable cluster)
bash ci/test-backend.sh weespas                   # Weespas backend;  … weespas-postgres for its PostgreSQL suite
bash ci/test-frontend.sh insar-frontend           # the twin web client: unit tests, type-check, production build
bash ci/test-twin-e2e.sh                          # the reviewer workbench in a real browser, all five outcomes
$PY dev/m5/identity_db_acceptance.py --out OUT --runs 3     # three independent database acceptance runs
$PY dev/m5/synthetic_matching_eval.py --out OUT             # synthetic dataset + matching evaluation
$PY dev/m5/identity_ops_compare.py --out OUT                # WS1.a vs WS1.b vs working tree, verified revisions
bash ci/security.sh sast deps secrets config workflows      # the security gates
```

`identity_db_acceptance.py` runs the migration, privilege, lifecycle, hierarchy and lineage tests as separate
sessions, each on a cluster it creates with `initdb` and removes afterwards; a run records the cluster's system
identifier (unique per `initdb`), its PostgreSQL / PostGIS versions and settings, the migration checksums, the server
log and a PASS / FAIL per acceptance requirement — a requirement passes only if every test it rests on ran and
passed. `identity_ops_compare.py` proves which code each side measured: every run reports the hashes of the source
files it loaded, and the driver checks them against `git show <commit>:<file>`.

Corrections made in the closure (each with a test): independent test operations no longer share idempotency keys
(and replay / conflict / race behaviour of a key is tested on its own); the conversion test reads the admission
schema as it is (`identity_admission` is keyed by `asset_uid`); sequence privileges are read from `pg_sequence` (the
API's start-up check now also refuses a credential that may advance a sequence or create objects); the
interrupted-migration test terminates the exact backend that is inside migration 0010; the 9 → 10 catalogue
difference is asserted line for line.

Remaining, by kind:

- **Technical**: an independent acceptance review and the owner's formal sign-off; the intermittent native crash of
  the GDAL-based M3 QA step (observed once, not reproduced, M3 unchanged — see the acceptance package); the
  inherited static-analysis, dependency and secret-scan findings outside the identity code; SRV-REF performance
  acceptance (only developer-machine comparisons exist); the limits listed in §12a.
- **Reference data and calibration** (§12c): everything — schema and file standard, upload and management
  interfaces, independent labelling and quality control, the evaluation and calibration pipeline, versioned
  profiles, approval / monitoring / rollback / drift, and real-world matching-quality validation.
- **Owner decisions** — *(2026-12-04: **D-1 — APPROVED, 4 December 2026**; **D-2 — APPROVED, 4 December 2026**;
  **D-3 — DEFERRED**; D-4 and the others below still open. The sentence that follows is the record of 2026-12-02.)*
  all open; none is assumed here ([register](m5-1/owner-decisions.md)): **D-1** the
  production admission policy (without it no real candidate becomes an identity); **D-2** the thresholds and
  conditions for automatic cross-source merging (without it the bands stay provisional and merging stays manual);
  **D-3** the independent reference sample — who labels, how many, by when (without it real matching quality is
  NOT VERIFIED); **D-4** the licence review before wider API exposure (without it the API stays internal).
  Also open and relevant: D-5 / D-6 (hierarchy sources, dwelling privacy and the DPIA), D-11 (performance targets).

## 13. Operations

```bash
PY=.ci-work/venvs/twin/bin/python      # PE importable as a package: see 11 §10
export TWIN_DATABASE_URL=postgresql+psycopg2://twin_worker@db:5432/twin

$PY -m PE.twin.identity register --run RUN_ID --policy POLICY_ID/VERSION --actor WHO
$PY -m PE.twin.identity match --run RUN_ID
$PY -m PE.twin.identity queue-rate --run RUN_ID
$PY -m PE.twin.identity adjudications --watch          # the worker that applies reviewers' decisions
$PY -m PE.twin.identity integrity                       # the registry's invariants, counted
$PY -m PE.twin.identity identity --wsp-id wsp:building:…

uvicorn PE.twin.api.app:app                             # the API (deploy/twin.env.prod.example)
dev/twin-api.sh · dev/twin-adjudications.sh             # local, against a disposable database
```

Tests: `twin/tests/test_identity_registry_ops.py`, `test_identity_matching.py`, `test_identity_adjudication.py`,
`test_property_hierarchy.py`, `test_twin_api.py`, `test_identity_ws1b_hardening.py`, `test_twin_api_hardening.py`
(`ci/test-backend.sh twin`); the client's unit tests
(`ci/test-frontend.sh insar-frontend`); the browser suite `twin/e2e/` (`ci/test-twin-e2e.sh`). Bounded performance
measurements: `dev/m5/identity_ops_benchmark.py` (one run); `dev/m5/identity_ops_compare.py` (repeated, verified runs
of several revisions on the same workload). Synthetic validation: `dev/m5/synthetic_pairs.py`,
`dev/m5/synthetic_matching_eval.py`. Database acceptance runs: `dev/m5/identity_db_acceptance.py`.


## 14. Owner decisions D-1 and D-2 (2026-12-04)

> - **D-1 — APPROVED, 4 December 2026** — Any qualifying building footprint represented in Google Maps, Microsoft Maps
>   or project-held documents is eligible for permanent `wsp_id` issuance without requiring a second source or D-3
>   confirmation. Incorrect footprints can be removed from active use through the identity lifecycle while preserving
>   identity history and audit records.
> - **D-2 — APPROVED, 4 December 2026** — Automatic real-world building matching is authorised across eligible source
>   evidence. Matching must retain evidence, scores, configuration and version information and support review,
>   reconciliation, correction and later calibration.
> - **D-3 — DEFERRED** — Independent real-world matching-quality evaluation using authorised staff/engineer reference
>   data remains scheduled for the post-engineering evaluation phase.

Implemented by migration `0015_owner_decisions_d1_d2.sql`, `twin/identity/matching.py`, `registration.py`,
`lifecycle.py`, `evaluation.py` and the CLI. The admission side (policies, sources, provenance, incorrect
footprints) is in [11 §13](11-m5-1-identity-foundation.md#13-owner-decisions-d-1-and-d-2-2026-12-04). Everything
below was run (§14.7). **No precision or recall on real buildings is claimed anywhere**: the thresholds are the
provisional, uncalibrated rule baseline M5.2 has always used, and measuring them is D-3.

### 14.1 Registration under the D-1 policies

`register --owner-decisions` (`registration.register_run(policies=owner_decision_policies(conn, scope))`) registers a
run under every `system` policy in force for the run's evidence, in a fixed order; a candidate is admitted under the
first policy that does not visibly exclude it, and the database decides as before. The outcomes of §4 are unchanged
(`created`, `reconciled`, `held_for_review`, `held_partial_reference`, `not_eligible`, `refused`); with several
policies `not_eligible` names every rule that excluded the candidate. A group M4 matched across the D-1 sources is
admitted as ONE identity under `owner.d-1-d-2.cross-source/1` — the automatic cross-source outcome D-2 authorises —
when it is unflagged and every pair of its members is `likely_same` (the `0007` trigger, unchanged).

### 14.2 How D-2 is recorded, and the operating configuration

Before 2026-12-04 D-2 was encoded in three places: `match_validation` was empty; `canonical_config()` refused every
operating mode but `review_every_proposed_match` ("automatic matching is not available: no validation evidence is
approved"); and nothing could attach a candidate to an asset except a reviewer's `same`. All three are changed in
the mechanism that was already there:

- **The authorisation** is two rows of `match_validation` — `owner.d-2.m4-rule-baseline` (for groups M4 matched)
  and `owner.d-2.identity-matcher` (for this matcher) — with the new column `basis = owner_authorisation`,
  `independent_reference = false` and `metrics.measured = false`. A *measured* production validation still needs an
  independent reference (the constraint keeps its name and that rule); an authorisation cannot claim one. This
  records the decision truthfully: the Owner authorised automatic matching; nobody measured it.
- **Configurations are registered and versioned** (`match_config`: method, SHA-256 of the canonical JSON,
  `config_version`, `origin` `baseline` | `candidate`). Two exist: v1, the M5.2 defaults in the mode
  `review_every_proposed_match`; v2, the SAME thresholds in the mode `automatic_unambiguous_match`.
- **Which configuration operates is an approved record** (`match_config_promotion`, migration-only like
  `identity_policy`; `v_match_config_operating`, `v_match_config_status`). For production: v1 (recorded
  retrospectively as the mode of M5.2), then v2 with `approval_ref` "D-2 — APPROVED, 4 December 2026 — Project
  Owner". A test database has no promotion unless its fixture writes one. `run_matching()` without an explicit
  configuration uses the operating one and says so in the run's summary; an explicit configuration is evaluated and
  stored under its own hash and never yields an automatic outcome.
- `canonical_config()` accepts the two modes and refuses any other. A mode in a configuration switches nothing on
  by itself — the database checks the promotion and the authorisation (§14.3).

Returning production to review-only is one row: `evaluation.rollback(scope='production', …)` (tested in a
disposable database).

### 14.3 What the matcher does (assignment §6.1)

| Capability | Where |
|---|---|
| discovers candidate pairs | every open candidate of a run against every active building it intersects, and every pair of intersecting active buildings (`_CANDIDATE_ASSET_SQL`, `_ASSET_ASSET_SQL`; GiST) — unchanged |
| evaluates geometry, location, overlap | `twin_match_evaluate()` in EPSG:32737: IoU, overlap of the smaller, covered fractions, centroid distance, Hausdorff distance, area ratio, height agreement, geometry conflict — unchanged |
| source evidence and source pairs | `a_source_records` / `b_source_records`: source id, source-record key, **source release**, native id, footprint id, geometry hash; the M4 pairs between the two subjects' footprints |
| score / confidence | the rule baseline R1 … R5 → 0.9 … 0.1, `score_kind = rule_baseline_uncalibrated` (a rank, not a probability) — unchanged |
| classifies | `v_match_proposal_classification`: **likely_same** (automatic band, one to one, no geometry conflict, no earlier decision to the contrary), **different** (distinct band), **ambiguous_conflicting** (everything else — with `uncertainty` naming why: review band, not comparable, one-to-many / many-to-one / many-to-many, geometry conflict, height disagreement, contradiction of an earlier decision) |
| persists | `match_run` (method, configuration, its hash, scope, summary) and `match_proposal` (append-only; one row per evidence state, method and configuration) |
| matcher and configuration versions | `method_id` (`m5.2-identity-matcher/1`), `config_sha256`, `match_config.config_version`; an automatic match also records the validation id and the match run |
| inspectable, reproducible | `ranked` (CLI, `matching.ranked`) lists the proposals by class and score with their uncertainty; the same evidence and configuration again store nothing |
| correction, recalibration | adjudication (§6); `reverse_resolution` (below); candidate configurations, evaluation, promotion, rollback (§14.5) |

**The automatic outcome** (`auto-match`, `matching.apply_automatic_matches`). For each candidate of the run with an
open `likely_same` proposal computed with the operating configuration — and no other open proposal that is anything
but `different` — one transaction writes: an `identity_resolution` of the new kind `automatic_match` naming the
proposal, the validation id, the configuration hash and version, the score and the match run; the candidate's source
records as cross-references of the building (`review_state = auto_accepted`, `match_method =
automatic_match:<proposal>`, the source release); and a `source_reference_added` lineage event with the acting
process. The building keeps its `wsp_id`, status, geometry and earlier references. **The rules are the database's**
(`twin_identity_resolution_check`, re-defined by `0015`): the proposal is about this candidate and this asset; the
operating configuration of the evidence's scope is in the automatic mode and is the configuration the proposal was
computed with; an authorisation of this matcher is on record for the scope; the proposal is automatic band, one to
one, without geometry conflict, and was computed from the asset's current geometry; no reviewer has decided about
this evidence, and no earlier `different` stands between the two subjects. Anything else is refused, whoever calls.

**What is never automatic.** Two existing identities that look like one building (an `asset_asset` proposal) are
never merged, retired or corrected automatically — `v_match_proposal_classification.automatic_outcome_possible` is
false for them and they go to adjudication (`merge / duplicate_correction` is an administrative correction that
keeps both identifiers on record). Nothing in the review band, nothing one-to-many, nothing conflicting and nothing
a reviewer already decided is applied automatically. No identity is created, overwritten or ended by matching.

**Review.** `match_proposal.review_required` keeps its meaning (the proposal is a proposed match, a pair that
cannot be compared, or a contradiction); a candidate settled by an automatic match leaves the open queue through
`v_match_proposal_state` (`closed_candidate_settled`). `review_queue_rate` reports `matched_automatically`
separately and does not count those candidates as requiring review.

### 14.4 Correction of a match

`reverse-match` (`registration.reverse_resolution`) undoes a resolution that was wrong — an automatic match or a
reviewer's `same`: every cross-reference the resolution added is closed (not deleted), each with a
`source_reference_removed` event; an `identity_resolution_reversal` row records actor, kind, reason and time; the
resolution, its proposal, score and configuration stay as they were. The building is untouched. From then on the
candidate counts as unresolved (`twin_candidate_resolved`): its proposal is open again, it is not matched
automatically a second time, the issuance guard still holds it, and once a reviewer has decided `different` the
registration gives it an identity of its own. Limit: a reversed candidate cannot be resolved to the same building
again (one resolution row per candidate) — if the reversal was the mistake, the path is a reviewer's decision on a
later proposal (new evidence) or an administrative correction.

### 14.5 Preparation of D-3 (not started) — `twin/identity/evaluation.py`

Verified on SYNTHETIC labels only; every record and every return value says so (`evidence_class =
synthetic_fixture`, "NOT real-world accuracy evidence"), and the database refuses to store such a measurement as
anything else.

- **Separate datasets.** `match_label_set.purpose` is `calibration` or `independent_evaluation` (NULL = undeclared,
  every set written before `0015`: usable for neither). A labelled pair cannot enter a set of the other purpose
  (`trg_match_label_separation`; either order of the pair, any run). A label set registered by the M7 CSV
  contribution path (migration `0016`, `label_role`) is recognised through `twin_match_label_set_purpose()`. Shared
  *footprints* between the two purposes are allowed and counted in every evaluation
  (`shared_footprints_with_calibration_sets`).
- **Measurement.** `measure()` / `evaluate()`: true and false positives and negatives, precision and recall with
  95 % Wilson intervals, for the automatic band at pair level — overall, by county, by source pair, by geography
  stratum (M4's provisional stratum) and by quartile of the smaller footprint's area. `evaluate()` stores the result
  (`match_evaluation`) bound to the label version (count + fingerprint), the matcher and the configuration version,
  as `pre_calibration` or `post_calibration`; `evaluations()` lists them across configuration and matcher versions.
- **Calibration.** `calibrate()` tries the configurations it is given on a calibration set, selects one by a stated
  objective (ties by hash, so the result is a function of labels, candidates and objective), registers it as a
  **candidate** and stores the calibration with every measurement. It supplies no threshold of its own.
- **Promotion and rollback.** A candidate operates only after `promote()` — a `match_config_promotion` row written
  with the migration credential and an approval reference — and the database refuses a candidate without an
  evaluation of exactly that configuration on independent labels, and refuses a production promotion that rests on
  labels that are not an independent real-world reference. `rollback()` returns to the configuration that operated
  before; nothing is deleted.

### 14.6 Promotion criteria — a PROPOSAL, not an approval

No numeric promotion criterion is approved, and none is applied by the code. The following is proposed for the
Owner's decision when D-3 is scheduled; it restates 05 §6.2 and `m5-2/ground-truth-acquisition-plan.md` §8 as
conditions on a stored evaluation rather than inventing new values:

1. The evaluation is on an `independent_reference` label set whose purpose is `independent_evaluation`, with no pair
   in any calibration set (enforced) and the count of shared footprints reported.
2. Sample size per county as the acquisition plan derives it (it shows that the ≥ 500 pairs of 05 §6.2 are too few
   to demonstrate 0.97 with a useful interval); the *lower* bound of the 95 % interval of automatic-band precision
   is the quantity compared with the target, not the point estimate — a point estimate of 0.97 on a few hundred
   pairs is compatible with a much worse matcher.
3. Targets as proposed in 05 §6.2 (automatic-band precision ≥ 0.97, recall ≥ 0.90), judged per county and per
   source pair — a configuration that meets them overall and fails one county is promoted for neither or only for
   the counties it meets, which is a product decision.
4. The candidate is compared with the operating configuration on the SAME label version (`pre_calibration` /
   `post_calibration`); a candidate that is not better on the agreed quantity is not promoted.
5. Promotion is recorded with the evaluation it rests on; the previous configuration stays one rollback away.

Why these and not looser ones: an automatic match is cheap to reverse one at a time and expensive to reverse in
bulk, and its errors are silent (no reviewer saw them) — so the criterion that matters is a bound on wrong automatic
matches, per stratum, on data the calibration never saw.

### 14.7 Verification

Run on 2026-12-04 / 05 with the project's runner on throwaway PostgreSQL 14 + PostGIS clusters; ARTIFICIAL fixtures
only (two M4 runs with Google, Microsoft, OSM and project-held footprints — a first release and the same buildings
again). Two kinds of database: `dprod`, where the fixture run is labelled `real_data` so that only the rows migration
`0015` installed decide; `dfix`, the same rules copied to the test scope.

| Command | Result |
|---|---|
| `ci/test-backend.sh twin -k "test_identity_ or test_r4_"` (the twelve `test_identity_*.py` files together, plus the tests that pin the M4 pipeline version) | 299 selected: **298 passed, 1 failed**, 0 skipped. The identity files: 282 tests, 281 passed. The one failure — `test_identity_m5_2_migration.py::test_a_database_that_runs_ws1a_upgrades_to_0010_…` — is an ACL pin that does not yet list the `twin_contributor` role of the M7 CSV-contribution workstream (twin `0016`); it does not involve `0015` |
| the 22 tests of `test_identity_owner_decisions.py` (18) and `test_identity_evaluation.py` (4) | 22 passed |
| `ci/test-backend.sh twin -k "test_identity_matching or test_identity_registry_ops or test_identity_owner_decisions or test_identity_evaluation or test_identity_m5_2_migration"` (after two SQL strings were restructured for the static-analysis ratchet, and after the ACL pin above was updated by its workstream) | **73 passed, 0 failed**, 0 skipped |
| `python dev/m5/d1_d2_demo.py --out …` (twice) | exit 0 both times, identical outcomes and counts; registry integrity PASS |
| the whole `twin` suite | not run to completion by this workstream (the suite's exclusive lock was held by other M7 workstreams on three attempts); the coordinator's gate run is the reference |

What the D-2 tests establish (`test_identity_owner_decisions.py`):

| Requirement | Test |
|---|---|
| the operating configuration is the promoted one; thresholds unchanged; runtime roles cannot promote or write policies | `test_the_operating_matcher_configuration_is_the_promoted_one_with_unchanged_thresholds` |
| matching runs end to end and persists scores, features, source pairs with releases, geometry versions, matcher and configuration versions; the three classes; reproducible; a proposal changes nothing | `test_d2_matching_runs_end_to_end_and_persists_scores_evidence_and_versions` |
| unambiguous matches are applied automatically under the INSTALLED production rows; new evidence joins the established `wsp_id`; no identity, geometry or earlier reference changes; ambiguous cases stay open in the review queue | `test_d2_unambiguous_matches_are_applied_automatically_and_everything_else_stays_in_review` |
| two existing identities are never merged automatically; adjudication records an administrative correction | `test_d2_two_existing_identities_are_never_merged_automatically` |
| the database refuses an automatic match without the operating configuration, the authorisation, an unambiguous current proposal, or against a reviewer's decision; rollback of the mode stops it | `test_d2_the_database_refuses_an_automatic_match_that_does_not_rest_on_the_operating_configuration` |
| a wrong automatic match is reversed without erasing anything; the candidate then gets its own identity through review | `test_d2_a_wrong_automatic_match_is_reversed_without_erasing_anything_and_the_candidate_gets_its_own_identity` |
| ambiguous pairs are decided by the existing adjudication; a `wsp_id` several candidates resolve to is not exported to 3D | `test_d2_ambiguous_cases_are_decided_by_the_existing_adjudication_and_no_3d_identity_is_exported_for_them` |

and the D-3 preparation (`test_identity_evaluation.py`, SYNTHETIC labels):

| Requirement | Test |
|---|---|
| calibration and evaluation data cannot share a pair; purposes are fixed; an undeclared set is usable for neither | `test_calibration_and_evaluation_labels_are_kept_apart_by_the_database` |
| precision, recall, FP, FN — overall, by county, source pair, geography stratum, size quartile | `test_measurement_counts_precision_recall_false_positives_and_negatives_by_county_source_pair_and_strata` |
| reproducible calibration bound to a label version; versioned candidate; pre- / post-calibration evaluations; a record cannot misstate its labels or pass synthetic labels off as real | `test_a_calibration_is_reproducible_versioned_and_produces_a_candidate_that_is_not_promoted` |
| promotion needs the migration credential, an approval reference and an evaluation of that configuration on independent labels; production never rests on synthetic labels; rollback returns to the previous configuration | `test_promotion_is_an_approved_act_with_evidence_and_can_be_rolled_back` |

**NOT VERIFIED** (and not claimed): matching precision or recall on real buildings (D-3, deferred); behaviour and
performance of registration, matching and the automatic outcome at county scale under the D-1 policies (the
full-scale registration is post-engineering data population; `twin_candidate_resolved()` and the classification
view were not benchmarked); a real project-held document; the browser workbench against the new operating mode
(`InSAR-Final-main/frontend` still shows the pre-D-2 sentence "Bands are provisional and enable nothing: every
proposed match is decided by a reviewer" — a text correction for the owner of that client).

## 15. Authority for destructive identity operations (migration `0017`, 2026-12-05) — interim, fail-closed

**No Owner decision is taken here.** OD-6 (who may record a physical merge or a split) and OD-16 (whether a
destructive identity operation needs a second person) are open. D-1 and D-2 do not decide them.

**The gap.** Until 2026-12-04 a split and a physical merge were refused for real evidence because no admission
policy allowed a reviewer's decision to create the successor identity — the "safe default: refused" the register
records for OD-6. Migration `0015` installed `owner.d-1.reviewer/1` (D-2 sends ambiguous and conflicting cases to
adjudication, and a successor identity needs a policy). As a side effect, one staff or admin reviewer's request —
filed through the API, applied by the worker — could END permanent building identities and mint successors.

**The boundary.** Authority to end identities is now a rule of its own, separate from the admission policies:

| Layer | Enforcement |
|---|---|
| database | `identity_operation_authority` (migration-only, append-only; **no row installed**). `trg_asset_lineage_operation_authority` refuses a `split` or `merge` lineage event unless an authority is in force for the operation and the scope of the identities it ends (`test_fixture` only when every one of them was admitted from an artificial run; otherwise `production`). An identity cannot become `split` or `merged` without that event (`0007`), so this binds every caller. SQLSTATE `42501` |
| lifecycle (`lifecycle.py`) | `split_tx`, `merge_new_tx`, `merge_into` call `require_operation_authority()` and raise `LifecycleRefused` |
| worker (`adjudication.apply`) | a `split` or `merge / physical_merge` request is recorded as **refused** with the reason; nothing changes. With the Python check bypassed the database still refuses and the decision is rolled back (tested) |
| API | `POST /v1/match-proposals/{id}/adjudications` answers `403 operation_not_authorised` before anything is filed (audited); `GET /v1/match-proposals/{id}` lists both outcomes with `authorised: false` and the reason |
| CLI | `python -m PE.twin.identity adjudications` is the worker: it reports the refusal. There is no CLI command for a split or a merge |

**What was examined and NOT gated**, and why:

| Operation | Ends an identity? | Status |
|---|---|---|
| `same`, `different`, `not_a_building` on a candidate, automatic match, `reverse-match`, registration | no | ordinary D-1 / D-2 functions — unchanged |
| withdrawal of an incorrect footprint (`withdraw`, `lifecycle.withdraw_incorrect_footprint`; a reviewer's `not_a_building` on an identity; `retire`) | retired; reversible by `reinstate`; nothing erased | **approved by D-1** ("incorrect footprints can be removed from active use through the identity lifecycle while preserving identity history and audit records") — unchanged. Whether it needs a second person is part of OD-16 and is **open**; no control was added or removed |
| duplicate correction (`merge / duplicate_correction`) | the later identifier is retired, its references move to the survivor; **not** reversible by `reinstate` | an administrative correction of the registry that creates no identity; the register never listed it among the refused outcomes. **Not gated** — but it is a one-person, irreversible retirement of a canonical identifier, and whether OD-16 should cover it is a question for the Owner (reported in the M7 hardening handover) |
| `demolish`, `replace` | yes (physical change) | not reachable from a reviewer's request; worker-credential lifecycle functions only. Not gated; no Owner decision names them |

**Granting an authority** is a reviewed migration that inserts a row with the Owner's approval reference **and
installs whatever the decision requires** (for a two-person rule: the approval record and its trigger, OD-16 §4). A
row alone implements no second-person control. Test fixtures state a TEST authority in the `test_fixture` scope
(`identity_support.add_operation_authority`) so that the mechanism stays exercised on artificial evidence; a
test-scope authority authorises nothing for production evidence (tested).

Tests: `twin/tests/test_identity_destructive_authority.py`.

## 16. Dwelling privacy enforced by the database (migration `0018`, 2026-12-05) — PRIV-DWL-03, OD-12 (b)

**Direction.** The Project Owner's assignment of 2026-12-05 directs that the database-level access gap for dwelling
records be resolved (interface hiding is not sufficient; the policy is not weakened; no credential is made
privileged). `0018` implements option (b) of the 2026-12-01 packet; the sub-decisions of (b) stay open (owner
register, update of 2026-12-05). Real dwelling records stay refused by `0012` (D-6).

**Who reads a dwelling row** (policies are an allow-list; `current_user` is the caller, also through a view):

| Role | Rows of `asset`, `asset_registration`, `asset_hierarchy`, `asset_geometry_version`, `attribute_assertion`, `asset_xref`, `asset_lineage`, `wsp_identity_ledger` | Policy |
|---|---|---|
| `twin_api`, `twin_reviewer`, `twin_contributor`, any other role | non-restricted rows only: no dwelling, no restricted relation or registration, no geometry / attribute / reference / lineage event / ledger entry of a dwelling | `<t>_public` (FOR SELECT TO PUBLIC) |
| `twin_worker` | every row, read and write — registration, matching, lifecycle, publication unchanged; a constant-true policy adds no condition to its plans | `<t>_registrar` (FOR ALL, `true`) |
| `twin_owner` (migrations; the function below) | every row while acting as the owner; through the owner's VIEWS (PostgreSQL applies the view owner's policies) only what `twin_restricted_record_reader()` allows the CALLER — a role that may create assets | `<t>_owner` (FOR ALL), and `FORCE` |
| `twin_backup` | every row (`BYPASSRLS`, unchanged); SELECT only, executes no SECURITY DEFINER function, refused as an API or runtime credential | — |

`restricted_access_audit` (who read which dwelling and why) is no longer readable by `twin_api`, `twin_reviewer` or
`twin_contributor` (role model `restricted_read`); the reviewer credential still INSERTs into it.

**The reviewer's read.** `twin_restricted_read(wsp_id, section, subject, role, reason, request_id [, valid_at,
known_at]) → jsonb` — `SECURITY DEFINER` owned by `twin_owner`, `search_path = pg_catalog, public, pg_temp`,
`EXECUTE` for `twin_reviewer` only (PUBLIC revoked). Sections: `asset`, `xrefs`, `observations`,
`geometry_versions`, `lineage`, `attributes`, `hierarchy`, `adjudications` (the same columns the API's read queries
return). It validates every argument (reason 3–500 characters, subject, role, request id, identifier pattern, a
known section), returns NULL for an identifier that was never issued (nothing recorded), refuses a non-restricted
record except for `hierarchy` (the restricted relations of a building), writes ONE `restricted_access_audit` row and
returns the one record — in the caller's transaction — plus a server-log line (never the reason). A direct caller
who rolls back loses the row but not the log line (PostgreSQL has no autonomous transaction). The API's restricted
path (`twin/api/app.py` `_restricted_read`) decides "restricted" from the identifier (`wsp:<kind>:…` — the kind is
checked by the database), answers everyone but a granted reviewer with the 404 of a missing identifier, requires the
reason, and calls the function on the reviewer credential; `/hierarchy` answers `restricted_relations:
"not_disclosed"` to every session unless a reviewer reads them with a reason (until `0018` a reviewer was told
`withheld` / `none` without an audit row).

**Readiness.** `twin/schema_check.py` `row_security_findings` (constants in the TWIN section of
`ops/db/privileges.py`): row security enabled and forced on the eight tables, exactly the three policies each with the
expected command and role, the `_public` policy restricting something, the function a pinned SECURITY DEFINER of the
owner. Any finding makes every runtime credential refuse to start. `P.audit` accepts the function only for the roles
the model names (`RoleModel.definer_functions`) and reports a PUBLIC grant, another owner or an unpinned search path.

**Spatial index under row security.** PostgreSQL uses a caller's condition as an index condition below a
row-security qualifier only when its operator is `LEAKPROOF`; PostGIS's `&&` is not marked so. Without a remedy the
read credential's spatial lookups lost `ix_asset_geometry_geom` (measured: 20 000 synthetic footprints, p50 2.6 s
against 0.09 s — and `test_twin_api_hardening.py::test_point_lookup_uses_the_spatial_index…` failed). Provisioning
(superuser) now marks `geometry_overlaps(geometry, geometry)` — the function of `geometry && geometry`, a
bounding-box comparison whose only error does not depend on a stored row — `LEAKPROOF`
(`RoleModel.leakproof_functions`, TWIN model), and the polygon search states its `&&` explicitly. Every other
spatial predicate (`ST_DWithin`, `ST_Intersects`) is still evaluated after the policy. The worker's plans carry no
qualifier (constant-true policy). A database provisioned without this step is correct but slow; a restored
database needs provisioning again (pg_dump does not carry a property of an extension's function).
**This is an Owner / lead decision to confirm** (it changes a property of an extension function).

**Cost (DEV class).** `test_dwelling_row_security.py::test_the_cost_of_row_security_on_building_reads_is_measured`
(`TWIN_DWELLING_RLS_LATENCY_OUT`), and `test_dwelling_access_matrix.py::test_the_latency_of_the_dwelling_gate_is_measured`.

Tests: `twin/tests/test_database_privilege_boundary.py` (the former `KNOWN_GAP` and `PROTOTYPE` tests, now the
enforcement tests), `test_dwelling_row_security.py`, `test_dwelling_access_matrix.py`.
