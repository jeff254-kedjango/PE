# M5.2 WS1 — real-world matching ground truth: acquisition and labelling plan

**Status: PROPOSAL — nothing in this document is approved.** Real-world matching accuracy is **NOT VERIFIED**: no
approved, genuinely labelled real-world dataset exists (search record:
`.ci-work/m5-2/ws1-gap-closure/evidence/real-labelled-data-search.txt` — no tracked or stored label file; the
`reference/` directories of the real M4 runs hold the county boundaries and the H3 sampling frame only; the label
tables `match_label_set` / `match_label` of migration 0007 are empty). Synthetic results
(`12-m5-2-identity-operations.md` §12b) are not a substitute and are not used here. Owner decisions D-2 and D-3
(`../m5-1/owner-decisions.md`) commission and approve what follows; until they do, automatic identity merging stays
disabled and every proposed match is reviewed.
*(Correction, 2026-12-04: **D-2 — APPROVED, 4 December 2026** — automatic matching is authorised now, without waiting for this plan; **D-3 — DEFERRED** — the plan
itself, the independent real-world evaluation, is scheduled for the post-engineering evaluation phase and is not
started. The software it will use is prepared: 12 §14.5.)*

## 1. Data sources and acquisition conditions

| Source | Role | Condition before use |
|---|---|---|
| The real M4 run `m4run-315a9a014dfc261d` (Google Open Buildings v3, Microsoft Global ML Building Footprints, OpenStreetMap; Nairobi, Kiambu, Nakuru) | the pairs to be labelled are drawn from its candidates and from the proposals the M5.2 matcher stores for them | D-4: internal-use authorisation of the three sources (`data_source.licence_verified = false` today) |
| Recent sub-metre imagery (licensed basemap or county orthophoto) | what labellers look at | a licence that permits annotation and retention of derived labels; the acquisition date recorded per tile |
| Field verification (a county surveyor, or a contracted team) for the cases imagery cannot settle | the adjudication tier (§3) | access permits; no entry onto private property; no recording of people |
| County building-permit / demolition records, where obtainable | change cases (demolition, replacement, extension) | a data-sharing agreement; aggregated use only |

No personal data is needed or collected: labels concern footprints and their relation, never owners or occupants
(D-6). Nothing is labelled from production user data.

## 2. Sampling and geographic coverage

- **Frame**: the stored H3 resolution-9 frame of the M4 run (74 445 cells), stratified per county ×
  urban / peri-urban / rural (9 strata).
- **Unit**: a candidate pair as the M5.2 matcher stores it (candidate ↔ identity, identity ↔ identity), plus a
  sample of *unproposed* near neighbours (two footprints within 25 m that the matcher did not propose) so that
  missed matches — recall — are measurable at all.
- **Allocation per county** (≥ 500 labelled pairs per county, ≥ 1 500 in total, as D-3 recommends):

  | Band / source of the pair | Pairs per county | Why |
  |---|---:|---|
  | proposed, would-be automatic band (score ≥ 0.85) | 200 | precision of the band that automation would use |
  | proposed, review band (0.50–0.85) | 150 | what reviewers will see; calibration of the middle |
  | proposed, distinct band (< 0.50) | 75 | how often "distinct" is wrong |
  | unproposed neighbours within 25 m | 75 | missed matches (recall) |
  | change cases (two releases or permit records: demolition, replacement, extension, split, merge) | ≥ 25 | lifecycle decisions, not only same / different |

  Within a county the pairs are spread over the three settlement strata in proportion to the candidate count,
  with at least 30 pairs per stratum and band where the stratum has them (dense irregular settlement is
  over-sampled: the synthetic evaluation shows it is where geometric matching is weakest).
- **Leakage**: the sample is split *by H3 resolution-7 cell* (≈ 5 km²), not by pair, into calibration (40 %) and
  holdout (60 %), so that two pairs about the same building, the same block or the same imagery tile never fall on
  both sides. Thresholds are only ever set on the calibration part; acceptance is only ever measured on the holdout.
  The holdout's labels are not shown to whoever tunes thresholds.

## 3. Labelling instructions and adjudication

- **Labels** (pair level): `same` (both depict the same single structure) · `different` · `partial` (one depicts a
  part of the other, or one outline covers several structures) · `split` / `merge` (a real change between the two
  dates) · `not_a_building` (either side) · `cannot_tell` (imagery insufficient — never coerced into a label).
- **Entity level**: for each `same` / `partial` pair the labeller also marks which structures exist on the ground,
  so that the consequence of a wrong pair decision — a wrong *physical merge* of two real buildings versus a missed
  duplicate correction — can be counted separately (§6).
- **Blindness**: labellers do not see the M4 decision, the matcher's band or score, or the other labeller's label.
- **Two independent labels per pair**; disagreements go to a third, senior adjudicator who sees both labels and
  the imagery, and may send the pair to field verification. The adjudicated label is final; every label, with its
  labeller, date, imagery source and reasoning, is kept (`match_label`, `reference_class = independent_reference`).
- **Guidelines and a calibration round**: a written guideline with worked examples per label (shared walls,
  courtyards, regularised ML outlines, roofs vs. footprints), and a 50-pair calibration round labelled by everyone
  before production labelling; labellers below κ = 0.6 on it are retrained.

## 4. Agreement and disagreement handling

- Cohen's κ per labeller pair and per stratum, reported with the results; overall raw agreement and κ for the
  binary `same` vs. not-`same` decision.
- Proposed quality bar: κ ≥ 0.7 overall and ≥ 0.6 in every stratum; a stratum below the bar is relabelled before
  any metric from it is reported.
- `cannot_tell` above 10 % in a stratum means the imagery is inadequate there: the stratum is reported as
  NOT VERIFIED rather than measured on the easy remainder.

## 5. Sample-size methodology

The decision rule is a one-sided 95 % Wilson lower bound on the holdout. With 80 % power, the number of holdout
pairs needed (computed exactly from the binomial distribution; `.ci-work/m5-2/ws1-gap-closure/scripts` record):

| Claim to demonstrate | If the true value is | Holdout pairs needed | of which correct (minimum) |
|---|---:|---:|---:|
| precision of the automatic band ≥ 0.97 | 0.99 | 300 | 296 |
| precision of the automatic band ≥ 0.97 | 0.985 | 600 | 589 |
| precision ≥ 0.95 | 0.98 | 230 | 224 |
| recall ≥ 0.90 | 0.94 | 300 | 279 |
| recall ≥ 0.90 | 0.95 | 180 | 169 |

So ≥ 1 500 labelled pairs (≈ 900 in the holdout after the 60 % split) can demonstrate the proposed precision of the
automatic band *overall* only if it is truly near 0.99; per county (≈ 120 automatic-band holdout pairs each) it can
estimate precision to about ± 0.03 but cannot demonstrate ≥ 0.97. **A per-county acceptance of the automatic band
needs ≈ 300–600 automatic-band holdout pairs per county** — about 2 000–3 000 labelled pairs in total. This is the
main quantitative input D-3 needs.

## 6. Metrics

Pair level (per band, county, settlement stratum, source combination): precision, recall, F1, false-positive rate,
specificity, the confusion matrix over all labels, calibration (observed `same` rate per score level of the rule
baseline — the score is a rule level, not a probability, and is reported as such), the share of `cannot_tell`.

Entity level: **false-merge rate** = share of would-be automatic merges that join two structures that are distinct on
the ground (the harmful error: two physical identities collapsed); missed-duplicate rate (one structure left with two
identities: recoverable later by a duplicate correction); split / merge detection on the change cases.

Operational: the review-queue rate the thresholds would produce, and the abstention zone (§8) size.

## 7. Confidence intervals

95 % Wilson intervals for every proportion; one-sided 95 % Wilson lower bounds for acceptance claims; per-stratum
results with fewer than 30 pairs are shown but not used for decisions; strata are combined with their population
weights (not the sample weights) when an overall figure is reported. Clustering by H3 cell is accounted for with a
cluster bootstrap (2 000 resamples of res-7 cells) — the reported interval is the wider of the two.

## 8. Proposed acceptance thresholds (PROPOSED — for D-2; not approved)

> *2026-12-04: still PROPOSED and not approved. D-2 authorised automatic matching without adopting these thresholds; they are provisional quality targets for the D-3 evaluation and for candidate-configuration promotion (12 §14.6), not preconditions of matching.*


| Use | Proposed threshold on the holdout |
|---|---|
| enable automatic matching for a band (any county) | precision lower bound ≥ 0.97 in that county **and** false-merge rate upper bound ≤ 1 % **and** κ ≥ 0.7 |
| keep a review (abstention) zone | every score level whose precision lower bound is < 0.97 and whose `same` rate upper bound is > 0.05 stays in review |
| treat "distinct" as settled without review | `same` rate in the distinct band upper bound ≤ 0.02 |
| recall (unproposed neighbours) | ≥ 0.90 lower bound, else the candidate-generation radius is revisited before any automation |

Even when met, enabling automation is a separate owner decision (D-2) with its own operational-risk review; a
physical merge (two identities ending, a new one issued) stays a reviewer decision regardless (decision OD-6 of
the acceptance report).

## 9. Data governance, privacy and access

- Labels, imagery excerpts and field notes are stored in the twin database (`match_label`) and an access-controlled
  object store, readable by the evaluation role only; retention as the D-9 register decides.
- No personal data is collected; photographs from field verification must not show people or vehicle plates, or
  are not kept.
- Licences: each label records the imagery source and its licence; footprints derived from OSM keep their ODbL
  obligations (D-4).
- The holdout is held by a person who does not tune thresholds; access to it is logged.

## 10. Effort and dependencies (estimate, for planning)

| Item | Estimate |
|---|---|
| Sample design, guideline, tooling for labelling in the existing reviewer workbench (read-only evidence view + a label form; the planned reference-data workflow of `12-…` §12c) | 3–4 engineer-weeks |
| Labelling: 1 500 pairs × 2 labels at ≈ 2 min, + adjudication of ≈ 15 % at 5 min, + calibration round | ≈ 120 labeller-hours (≈ 2 analysts × 2 weeks); ≈ 300 hours for the 3 000-pair per-county design |
| Field verification of ≈ 5 % of pairs | 4–6 field days per county |
| Evaluation and report | 1 engineer-week |

Dependencies: D-4 (source licences), imagery licence, D-3 (commissioning, who labels), D-6 (privacy review for field
work), the evaluation tooling (`measure.match_quality()` exists; a labelling interface does not).
