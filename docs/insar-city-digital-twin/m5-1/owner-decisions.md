# M5.1 — owner decisions (D-1 and D-2 approved 4 December 2026; D-3 deferred; the others as recorded below)

> **Update of 2026-12-04 — decisions of the Project Owner.** The title of this register was "owner decisions still
> outstanding" until this date. Three entries have a recorded state now; the text of each entry below is kept as the
> record of the options as they stood, with a dated status block above it.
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
> Authority: the Project Owner (M7 engineering assignment of 4 December 2026). Implemented by twin migration
> `0015_owner_decisions_d1_d2.sql` and `twin/identity` — what exactly, and what was verified:
> [11 §13](../11-m5-1-identity-foundation.md#13-owner-decisions-d-1-and-d-2-2026-12-04) and
> [12 §14](../12-m5-2-identity-operations.md#14-owner-decisions-d-1-and-d-2-2026-12-04). D-4 … D-12 are not changed
> by these decisions: in particular D-4 (licensing) stays open — D-1 clears no licence and authorises no
> redistribution.

> *(Text of the register before 2026-12-04, kept:)* Nothing in this register is decided here. Each item states what is needed, why the implementation depends on
> it, what happens today without it (the safe default that is implemented), a recommendation, and what each
> option would mean in numbers. The numbers are counts over the real M4 run `m4run-315a9a014dfc261d`
> (4 563 860 candidates), read from its files; they describe the run, not the accuracy of any option — no
> reference sample exists, so the precision and recall of every option are **NOT VERIFIED**.
>
> Already approved by the assignment and **not** reopened: three identity levels; candidate ids are not
> permanent ids; no review of every candidate; eligible single-source records may be admitted under an approved
> policy; unresolved identity questions stay unresolved; unvalidated cross-source matching never merges
> automatically; permanent ids are immutable, idempotent and never reused.

> **Owner direction of 2026-12-01 — sequencing (established; not a decision of this register, and not reopened).**
> *Complete the software engineering phase and its required engineering verification before full-scale project
> data population and subsequent real-world matching accuracy evaluation*
> ([engineering-collaboration-standard.md §16](../../engineering-collaboration-standard.md#16-authoritative-owner-sequencing-decision)).
> For this register it means:
> - the full-scale M5.1 population (27 datasets, 32 048 704 rows) is **DEFERRED — POST-ENGINEERING DATA
>   POPULATION**. It is still required, and its acceptance criteria are unchanged
>   ([full-scale-runbook.md §5](full-scale-runbook.md)). It is not a prerequisite for completing the engineering phase;
> - **D-10** (its destination) is **deferred until that population is scheduled** (entry below);
> - the importer itself — contracts, validation, integrity, resumability, replay safety — is engineering, and is
>   verified **now** on the representative 120k sample and in the test suites
>   ([acceptance register §2](../engineering-acceptance-register.md));
> - real-world matching evaluation (D-2, D-3, D-11 and the related OD entries) stays in the phase after.
>   **2026-12-04:** D-2 is no longer part of that list — the Owner approved automatic matching itself; what stays in
>   the phase after is the *evaluation* of its real-world quality (D-3) and the performance targets (D-11).

How a decision takes effect: an admission policy is a row of `identity_policy`, a validation approval a row of
`match_validation`. Both are written by a reviewed migration carrying the owner's approval reference
(`approval_ref`); the runtime credentials cannot write them. Until a row exists, nothing is admitted.

**2026-12-04 — the rows exist.** Migration `0015` is that reviewed migration for D-1 and D-2. It writes five
`identity_policy` rows (`owner.d-1.google`, `owner.d-1.microsoft`, `owner.d-1.project-held`,
`owner.d-1-d-2.cross-source`, `owner.d-1.reviewer`; scope `production`, `approval_ref` "D-1 — APPROVED, 4 December
2026 — Project Owner") and two `match_validation` rows (`owner.d-2.m4-rule-baseline`, `owner.d-2.identity-matcher`;
`basis = owner_authorisation`, `approval_ref` "D-2 — APPROVED, 4 December 2026 — Project Owner"). The second kind of
row is recorded for what it is: an authorisation, not a measured validation — `metrics.measured = false`, because
D-3 is deferred. Which matcher configuration operates is a third kind of approved row (`match_config_promotion`).

The candidates of the run, by what M4 recorded about them:

| M4 candidate status | Not flagged for review | Flagged for review | Total |
|---|---:|---:|---:|
| `single_source` | 1 814 221 | 1 997 135 | 3 811 356 |
| `multi_source_consistent` | 401 555 (3 282 with a shared-origin signal) | 300 005 | 701 560 |
| `ambiguous` | — | 50 874 | 50 874 |
| `within_source_duplicate` | — | 70 | 70 |
| **all** | 2 215 776 | 2 348 084 | 4 563 860 |

Unflagged single-source candidates by source: Google 1 048 784 (confidence ≥ 0.75: 518 228; 0.70–0.75: 275 429;
< 0.70: 255 127), OpenStreetMap 540 990, Microsoft 224 447 (no confidence in the files). By county: Mombasa
170 454, Nairobi 469 197, Nakuru 1 174 570. Of the flagged single-source candidates, all 1 997 135 carry a
review-band link to another candidate.

---

## D-1 Automated admission of single-source candidates: rules and thresholds

> **D-1 — APPROVED, 4 December 2026** — Any qualifying building footprint represented in Google Maps, Microsoft Maps or
> project-held documents is eligible for permanent `wsp_id` issuance without requiring a second source or D-3
> confirmation. Incorrect footprints can be removed from active use through the identity lifecycle while preserving
> identity history and audit records.
>
> **What was implemented (verified — tests and evidence in 11 §13):**
> - one policy per source category, each `max_sources = 1`, no confidence floor (none was approved; Microsoft
>   records carry none), candidates flagged for review included — the registration's issuance guard holds a candidate
>   whose geometry matches an existing identity, so a flagged pair gets one identity and a review, never two. In the
>   terms of the table below this is **option E restricted to Google, Microsoft and project-held footprints**, not
>   option B: the recommendation of item 4 (unflagged only, confidence floor after D-3) was not what the Owner
>   decided — one qualifying source is sufficient and D-3 is not a precondition;
> - the sources are the openly licensed releases the M4 inventory already holds — Google Open Buildings v3 and
>   Microsoft Global ML Building Footprints — not Google Maps or Bing Maps content: nothing is scraped and no map
>   service's terms are involved ([ADR-0008](../decisions/ADR-0008-licensing-strategy.md), update of 2026-12-04).
>   Project-held documents are a new, optional M4 source (`project`, `footprints.project_held`; pipeline 1.3.0);
> - **OpenStreetMap is not named by D-1 and is not admitted**: OSM-only candidates (540 990 unflagged in the run
>   counted below) and groups with an OSM member stay candidates. Whether OSM footprints count as "project-held
>   footprint information" is a question for the Owner, not something this implementation assumed;
> - an incorrect footprint is withdrawn with `lifecycle.withdraw_incorrect_footprint` (a retirement with its reason
>   and, where known, a `replaced_by` link), corrected in place with `refine_geometry`, or — two identities of one
>   building — with `correct_duplicate`. The `wsp_id`, its ledger row, admission, geometry versions, source references
>   and every earlier event stay; the identifier is never issued again.
>
> No real candidate has been admitted yet: the full-scale registration is data population, scheduled after the
> engineering phase (sequencing direction of 2026-12-01). The counts in item 5 are unchanged and describe the run.

1. **Decision needed.** Which single-source candidates may be admitted automatically: which sources, whether a
   minimum source confidence applies (and its value, per source), and whether candidates flagged for review
   (review-band or conflicting links to other candidates) are admissible.
2. **Why the implementation depends on it.** `identity_policy` has a column for each of these rules
   (`source_ids`, `min_detection_confidence`, `allow_review_required`, `candidate_statuses`, `max_sources`); the
   database enforces whatever the row says and admits nothing without a row.
3. **Safe default today.** No policy row: 0 real candidates admitted; all 4 563 860 stay addressable at
   candidate level.
4. **Recommendation.** Start with the narrowest rule that the evidence can later be checked against: unflagged
   single-source candidates only (`allow_review_required = false`, `max_sources = 1`), one policy per source so
   that each can be withdrawn on its own, and decide the Google confidence floor only after the reference sample
   (D-3) has measured precision by confidence band. Leave the 1 997 135 flagged candidates unadmitted until
   adjudication exists (M5.2): each of them has an open question against a neighbour.
5. **Consequences of the options (counts, not accuracy).**

   | Option | Candidates admitted | Left at candidate level |
   |---|---:|---:|
   | A. No automated admission (today) | 0 | 4 563 860 |
   | B. Unflagged single-source, all three sources | 1 814 221 (39.8 %) | 2 749 639 |
   | C. As B, Google only at confidence ≥ 0.75, plus OSM and Microsoft | 1 283 665 (28.1 %) | 3 280 195 |
   | D. As B, OSM only | 540 990 (11.9 %) | 4 022 870 |
   | E. Every single-source candidate, flagged or not | 3 811 356 (83.5 %) | 752 504 |

   Option E includes 1 997 135 candidates that M4 linked to a neighbour in the review band and gives each its own
   identity; each later confirmed duplicate becomes a `duplicate_correction`. Microsoft records carry no confidence:
   any confidence floor excludes all of them unless the policy for Microsoft has none.

## D-2 Conditions for enabling automated cross-source merging

> **D-2 — APPROVED, 4 December 2026** — Automatic real-world building matching is authorised across eligible source
> evidence. Matching must retain evidence, scores, configuration and version information and support review,
> reconciliation, correction and later calibration.
>
> **What was implemented (verified — 12 §14):**
> - the authorisation is two `match_validation` rows with `basis = owner_authorisation`. The table rule that a
>   *measured* production validation needs an independent reference is unchanged; the recommendation of item 4 (adopt
>   the 05 §6.2 thresholds as approval criteria, measured first) was **not** what the Owner decided — those values stay
>   provisional quality targets and no numeric threshold was approved or changed;
> - a group M4 matched across the D-1 sources (unflagged, every member pair `likely_same` — the 0007 trigger still
>   requires that) is admitted as one identity under `owner.d-1-d-2.cross-source`;
> - the identity matcher has an operating configuration per scope (`match_config_promotion`). For production it is
>   the unchanged M5.2 thresholds in the mode `automatic_unambiguous_match`: a candidate that is an unambiguous
>   automatic-band match of ONE active building is attached to that building's identity without a reviewer
>   (`identity_resolution` kind `automatic_match`, reversible). Two existing identities are never merged
>   automatically; the review band, conflicts and one-to-many cases stay with the reviewers;
> - every proposal keeps its features, score, source records with releases, geometry versions, matcher id and
>   configuration hash; a wrong automatic match is reversed (`registration.reverse_resolution`) without erasing it.
>
> **Not claimed:** any precision or recall on real buildings. The consequence stated in item 5 ("at a precision of
> exactly 0.97 about 3 % … would be wrong merges; the true figure is unknown until measured") still holds: the true
> figure is unknown, and it is D-3 that measures it.

1. **Decision needed.** The criteria under which a group of footprints from several sources may be admitted as
   one asset without a reviewer: the metrics, their thresholds, the size and independence of the labelled
   reference, and who approves the measured result.
2. **Why.** A `system` policy with `max_sources > 1` is refused by a table constraint unless it references a
   `match_validation` row; a production validation must rest on an independent reference. The measurement
   (`v_match_label_measure`, `measure.match_quality`) and the label tables exist; no label and no validation row
   does.
3. **Safe default.** Automatic cross-source merging is disabled. 701 560 multi-source groups stay candidates;
   a reviewer-only policy (when one is approved) can admit them one by one.
4. **Recommendation.** Adopt the thresholds 05 §6.2 proposes — auto-merge precision ≥ 0.97, match recall ≥ 0.90,
   ≥ 500 labelled pairs per county from an independent reference — as the approval criteria, measured on the
   run that will be admitted, and enable only groups that are complete cliques of `likely_same` pairs without a
   review flag.
5. **Consequences.** Enabling it for unflagged `multi_source_consistent` groups would admit 401 555 groups
   (one asset each instead of two or three separate ones); 3 282 of them rest on a suspected shared origin between two
   sources and are not independent corroboration. At a precision of exactly 0.97 about 3 % of the pairs behind
   those groups would be wrong merges (order of 10⁴ groups); the true figure is unknown until measured. Not
   enabling it costs nothing in correctness: the groups remain candidates.

## D-3 Evidence sufficient for automated single-source admission; the reference sample

> **D-3 — DEFERRED** — Independent real-world matching-quality evaluation using authorised staff/engineer reference
> data remains scheduled for the post-engineering evaluation phase.
>
> **2026-12-04.** The first half of this entry — what evidence makes a single-source candidate admissible — is
> answered by D-1 (the source alone). The second half, the reference sample, is not started. What exists is the
> plumbing it will use, verified on synthetic labels only (12 §14.5): label sets with a declared purpose and no pair
> shared between calibration and evaluation, measurement by county / source pair / stratum, versioned candidate
> configurations, promotion with evidence and rollback. Item 3's "Safe default. No admission" is superseded by D-1;
> "quality reported as NOT VERIFIED" stands.

1. **Decision needed.** What evidence makes a single-source candidate admissible (source alone; source plus
   confidence; absence of review flags; a measured precision for the stratum), and the commissioning of the
   independent reference sample that would measure it — who labels, where, how many, and by when.
2. **Why.** Without a reference sample every quality statement about the inventory and the matcher is NOT
   VERIFIED (M4 §6.1 and M5 §6.2 alike), and D-1 / D-2 can only be decided on counts.
3. **Safe default.** No admission; quality reported as NOT VERIFIED.
4. **Recommendation.** One labelling campaign serving both M4 §6.1 (existence, shape) and M5 §6.2 (pairs): the
   H3 res-9 cells of the M4 sampling frame (stored: 74 445 cells), stratified urban / peri-urban / rural, ≥ 500
   labelled pairs per county drawn from all three bands (`likely_same`, `review`, `distinct`), by people who do
   not see the M4 decision. Labels are stored in `match_label` with `reference_class = independent_reference`.
5. **Consequences.** ≥ 1 500 labelled pairs in total. With them, precision and recall become measurable per
   county and band; without them, any admission policy rests on source reputation alone.

## D-4 Licensing and use of the three footprint sources

1. **Decision needed.** Internal-use authorisation for Google Open Buildings, Microsoft Global ML Building
   Footprints and OpenStreetMap as identity evidence; the licence choice for Google (CC BY 4.0 or ODbL); whether
   candidates and assets derived from OSM form a derivative database under ODbL share-alike (Q-08, ADR-0008);
   and what may be shown or exported downstream, commercially.
2. **Why.** `data_source` records `licence_verified = false`, `internal_use = not_authorized`,
   `distribution_clearance = pending_legal_review` for all three (and for `m4.building_candidates`); M4 recorded
   no authorisation for its sources. Every provenance record of an imported run carries the licence statement as
   found, marked not verified. An admitted asset's geometry is, by the recorded basis, one source's footprint.
3. **Safe default.** Evidence is stored for engineering use in the twin database only; nothing is published,
   exported or exposed by M5.1 (there is no API). No clearance is asserted anywhere.
4. **Recommendation.** Record an explicit internal-engineering authorisation for the three sources (as was done
   for the M3 sources), obtain the legal review before M5.2 exposes any geometry or cross-reference through an
   API, and until then prefer non-OSM representative geometry where a group has a choice (M4's representative
   priority already is Google, Microsoft, OSM).
5. **Consequences.** Share-alike exposure concerns the 1 661 702 OSM footprints and the candidates that contain
   one. If OSM-derived assets may not be redistributed, option D of D-1 is unusable for any public product and
   those footprints remain internal evidence only.

## D-5 Parcel, dwelling and property hierarchy

1. **Decision needed.** The model of parcels, building parts, dwellings and their relation to listings and
   shops (04 §2), including the source of parcel data (R-01) and ownership verification (Q-05).
2. **Why.** M5.1 admits `building` assets only (`identity_policy.asset_kind`); `asset.parent_uid` exists and is
   unused; no InSAR, Weespas or Commerce cross-reference is created.
3. **Safe default.** No hierarchy; a listing or a shop is not linked to a building; nothing is inferred about
   ownership.
4. **Recommendation.** Decide in M5.3 with the property/building relationship foundation; keep listings and
   shops as cross-references with their own review state, never as identities.
5. **Consequences.** Until decided, M5.2 can resolve a point or a source record to a building or a candidate,
   not to a parcel or a dwelling.

## D-6 Dwelling privacy and the DPIA

1. **Decision needed.** Approval of the DPIA for dwelling-level records and their access classes (06 §1, C3).
2. **Why.** 06 requires it before dwellings are stored. M5.1 stores none: no dwelling, no interior data, no
   personal data — source footprints and open-data attributes only.
3. **Safe default.** No dwelling records.
4. **Recommendation.** Complete the DPIA before M5.3 designs dwelling tables.
5. **Consequences.** None for M5.1 or M5.2.

---

Decisions raised by the implementation itself:

## D-7 Database rule: a real building identity only through an admission

1. **Decision needed.** Confirm the database rule that a `building` asset that is not `simulated` must have an
   admission record at COMMIT (`trg_asset_admission_required`).
2. **Why.** It is what makes "a `wsp_id` is created only by an admission decision" a property of the database
   and not of one program. It required one line of one existing M2 test to change
   (`twin/tests/test_insar_publication.py::test_field_and_satellite_observations_of_one_asset_stay_distinct`
   inserted an `external_reference` building directly; it now inserts a `simulated` one — its assertions are
   unchanged).
3. **Safe default (implemented).** The rule is on.
4. **Recommendation.** Keep it.
5. **Consequences of the alternative.** Dropping the trigger restores that test line and leaves admission-only
   creation to the service: any holder of the `twin_worker` credential could then insert a building with a
   well-formed id and no admission.

## D-8 A separate credential for identity writes

1. **Decision needed.** Whether evidence import and admission get their own database role instead of the shared
   `twin_worker` (08 D-M2-1 already recommends a split per process kind).
2. **Why.** `twin_worker` can insert evidence rows and decisions; the acting person or service (`actor`) is
   supplied by the caller and not authenticated by the database.
3. **Safe default.** One writer role; policies and validation approvals are out of its reach.
4. **Recommendation.** In M5.2, when the API introduces authenticated subjects: a dedicated role for identity
   decisions, and the authenticated subject recorded as `actor`.
5. **Consequences.** With the split, a leaked publication or ingestion credential cannot record identity
   decisions; without it, the blast radius of `twin_worker` includes the decision log (never the policies).

## D-9 Which imported run is the current evidence, and how long superseded runs are kept

1. **Decision needed.** The rule that makes one imported M4 run "current" for consumers (M5.2 resolver), and the
   retention of earlier runs' evidence.
2. **Why.** M5.1 stores every run side by side and marks none as current (`active_publication` is untouched).
   Evidence is append-only: a superseded run is not removed.
3. **Safe default.** Every query names its run; nothing is deleted.
4. **Recommendation.** Activate a run explicitly (the existing `publication_event` / `active_publication`
   mechanism) once M5.2 defines continuity between runs; decide retention after the first second run exists.
5. **Consequences.** Storage grows by one full evidence set per run (measured size:
   [performance-and-resources.md](performance-and-resources.md)); admitted assets are unaffected by which run is
   current.

---

Decisions raised by M5.1b (the hardening pass). D-1 … D-9 above are unchanged and still outstanding; M5.1b decided
none of them, installed no policy, labelled no pair and enabled nothing.
*(2026-12-04: true of M5.1b when it was written. D-1 and D-2 were approved on 4 December 2026 and D-3 is deferred —
see the top of this register.)*

## D-10 The full-scale acceptance run: a fresh cluster, or the historical one continued

> **DECIDED by the Project Owner** (directive "M5.2 Workstream 2 implementation and M5.1 full-scale import
> resumption", 2026-12-01): *continue the historical cluster*, including crash recovery, with the existing importer —
> "Do not ask for this authorisation again". Executed 2026-12-01 / 02: the cluster recovered, was brought to the
> current schema with no row changed, the interrupted import was completed and then verified
> ([full-scale-runbook.md](full-scale-runbook.md), [ingestion-and-accounting.md §5](ingestion-and-accounting.md)).
> A cold copy of the cluster as it was before the resumption is kept beside it. The text below is the record of the
> options as they stood; items 3, 4 and 7 are superseded by this decision.

1. **Decision needed.** Whether the one full-scale import that M5.1 sign-off needs starts in a fresh, dedicated
   cluster, or continues the import that attempt 3 left in the historical cluster
   (`~/.local/share/pe-m5-identity/b12d2391/pg-full/`, 19 GB, schema version 7, 15 of 27 files reported loaded).
2. **Why.** Both are possible: an M5.1a database upgrades to `0008` and an interrupted import resumes (tested).
   They differ in what the evidence is worth and in what happens to historical work.
3. **Safe default (what the runbook describes).** A fresh cluster; the historical cluster is not touched.
4. **Recommendation.** Fresh. It is one continuous, measured run made entirely by the reviewed implementation,
   and it keeps the historical evidence as it is.
5. **Consequences.** Fresh: the 16.8 M rows already loaded are loaded again (of the order of 1.5 h at the rates
   attempt 3 logged) and ≥ 60 GB of free disk are required while both clusters exist (892 GB were free in M5.1b).
   Continued: less time, but the import was started by importer 1.0.0 and finished by 1.1.0, its performance
   figures are per invocation and not comparable with a single run, and the historical cluster is modified.
6. **State on 2026-12-01 (read-only inspection; the decision is still open).** The historical cluster was **not
   stopped cleanly**: `pg_controldata` reports `in production`, `postmaster.pid` is stale and nothing listens on its
   port — the server was killed while the Nakuru candidates were loading. Continuing it therefore begins with crash
   recovery, which rewrites the historical cluster before the import even resumes; and the tree that would resume it
   is no longer importer 1.1.0 alone (M5.2 Workstream 1 and migration `0012` followed). Both strengthen the
   recommendation: **fresh**. 895 GB were free. The audit and the preflight of the fresh run pass
   ([full-scale-runbook.md §1.1](full-scale-runbook.md)); what is missing is the authorisation and the designation
   of the **one** session that executes it — the host is shared, and the run now holds a host-wide lock.
7. **Status from 2026-12-01: DEFERRED until the full-scale population is scheduled** (owner sequencing direction
   above). D-10 is **not** a blocker of the engineering phase, and no choice is asked of the owner now; item 6 is
   kept as the record of that day's inspection, and its last sentence no longer describes a current need. When the
   population is scheduled, the destination is reassessed from the evidence of that day — the condition of the
   historical cluster, any recovery evidence, the availability of the M4 run files (they are intact and match their
   manifest: M51-AUD-02), the resources of the host and the runbook's safeguards — and whatever then needs the owner
   is presented with that evidence. Until then the historical cluster is preserved exactly as it is: not started,
   recovered, migrated, modified or deleted. Its state (not cleanly shut down) says nothing about the Weespas
   application database and does not by itself establish whether its contents are complete or recoverable.

## D-11 Performance targets and the regression budget for evidence import and identity operations

1. **Decision needed.** Whether the 10 % regression budget used in M5.1b (median end-to-end throughput and peak
   RSS against the previous commit, same input and machine) and the starting points proposed in
   [performance-and-resources.md §8](performance-and-resources.md) become approved targets, and on which
   environment class they are judged.
2. **Why.** The repository defines no target for these operations; M5.1b measured against a *proposed* budget
   and reports the result as such. A developer laptop on a shared host resolves differences of a few percent
   poorly (the spread of identical runs is reported next to every comparison).
3. **Safe default.** Measurements are reported with their spread; a comparison whose noise exceeds the budget is
   NOT VERIFIED, never PASS.
4. **Recommendation.** Adopt the 10 % budget as a regression gate for the importer on the 120k sample, judged on
   medians of at least three alternating runs; set absolute targets only after one measurement on the reference
   server (SRV-REF, 05 §1.2).
5. **Consequences.** Without approved targets every performance statement stays a measurement.

## D-12 Sealing of completed evidence and the guard on source-record cross-references (M5.1b database rules)

> **Status after the owner directive of 2026-12-02: ESTABLISHED — not awaiting approval.** The directive states that
> D-12 "must not be repeatedly treated as an unresolved policy question" and is not to be classified "as awaiting
> owner approval merely because an older document carries a stale status". Both rules below are in force since
> migration `0008` and stay as they are; the text that follows is kept as the record of what was confirmed.
> **D-12 is not OD-12.** D-12 (this entry) is about sealing imported evidence and guarding `srk1:` cross-references —
> it is not a privacy decision. **OD-12** ([M5.2 register](../m5-2/owner-decision-register.md)) is the database-level
> read restriction for dwelling-level records; it is a different entry with its own state. Where an older report
> lists "D-1 … D-12" as open, D-12 is no longer part of that list.
> *(2026-12-04: nor are D-1 and D-2 — approved 4 December 2026 — or D-10, decided 2026-12-01.)*

1. **Decision needed.** Confirm two rules migration `0008` turns on: (a) nothing can be added to the candidates,
   members, footprint keys or pairs of a run once its import is complete; (b) a cross-reference whose
   `external_id` is a source record key is written only by an admission or a duplicate correction, one open
   reference per record.
2. **Why.** Without (a) a holder of the `twin_worker` credential could add a candidate to a reconciled run and
   have it admitted under a policy written for that run. Without (b) the same credential could point any source
   record at any asset. Both were listed as residual risks of M5.1a.
3. **Safe default (implemented).** Both rules are on; they bind the owner role too.
4. **Recommendation.** Keep them. M5.2 reference kinds (InSAR, Weespas, Commerce identifiers) are not affected
   by (b): it concerns `srk1:` keys only.
5. **Consequences of the alternative.** Dropping (a): a completed run can grow after its reconciliation — a
   correction of imported evidence would then be possible, but so would a forged candidate. With (a), a corrected
   M4 output is a new run (a new `processing_run_id`), which is how M4 identifies its outputs anyway.

## Records needed from the owner (not decisions; recorded 2026-12-01)

These are not choices between options; they are things only the owner can supply, and work is blocked on them.

| Needed | Why | What is blocked | What continues |
|---|---|---|---|
| The original M5.1c acceptance contract (`m5-1c-original-acceptance-contract.md`) — a copy from a backup or another machine — or a re-issued contract | it existed only in an ignored directory of an earlier checkout and is not on the development machine; the script that computed gate statuses from evidence (`build_acceptance.py`) went with it | closing any individual lettered gate A1 … F2, and F1 / F2 as a whole. Engineering does not reconstruct acceptance criteria from memory | every check is still run and reported with its evidence ([register §3](../engineering-acceptance-register.md#3-m51c--verification-closure)) |
| A terminal of the owner's (`tmux`) for runs that must outlive an agent session | an agent session's processes are stopped when the session ends | a Stage II level that a session cannot finish (level 4 takes 4 – 7 hours here); later, the deferred full-scale population | preparation, preflight and evidence handling |
| A NASA Earthdata Login account with the GES DISC application approved, credentials in `~/.netrc` (mode 600) | IMERG granules are not downloadable without it | every real-data statement about IMERG | IMERG stays implemented and tested on synthetic fixtures |
| ~~Merge of branch `post-selection-continuation-2026-12-01` into `main` on GitHub~~ | **done by the owner**: `origin/main` is at `9703103` (checked 2026-12-01). Under the collaboration standard (§13) engineering pushes nothing until the owner authorises it | — | — |
