# M5.1 — owner decisions still outstanding

> Nothing in this register is decided here. Each item states what is needed, why the implementation depends on
> it, what happens today without it (the safe default that is implemented), a recommendation, and what each
> option would mean in numbers. The numbers are counts over the real M4 run `m4run-315a9a014dfc261d`
> (4 563 860 candidates), read from its files; they describe the run, not the accuracy of any option — no
> reference sample exists, so the precision and recall of every option are **NOT VERIFIED**.
>
> Already approved by the assignment and **not** reopened: three identity levels; candidate ids are not
> permanent ids; no review of every candidate; eligible single-source records may be admitted under an approved
> policy; unresolved identity questions stay unresolved; unvalidated cross-source matching never merges
> automatically; permanent ids are immutable, idempotent and never reused.

How a decision takes effect: an admission policy is a row of `identity_policy`, a validation approval a row of
`match_validation`. Both are written by a reviewed migration carrying the owner's approval reference
(`approval_ref`); the runtime credentials cannot write them. Until a row exists, nothing is admitted.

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
