# 16 — Milestone 7: the initial Weespas professional CSV data contribution

> Status: **IMPLEMENTED — NOT ACCEPTED** (2026-12-04; uncommitted, awaiting the Owner's review). This is the *initial
> slice* the Owner directed on 4 December 2026 — **not** the adaptive-data-contribution platform of
> [ADR-0014](decisions/ADR-0014-adaptive-data-contribution.md): ADC-01 … ADC-12 keep their milestone allocations and are
> not implemented (ADR-0014 §Reconciliation of 2026-12-04). The **D-3 real-world matching evaluation is deferred by
> the Owner and was not run**; every result in the tests of this slice is computed on SYNTHETIC fixtures and is not
> accuracy evidence. Test status: §11. One narrow Owner decision is open: §3.

## 1. What it is

An authorised professional contributor — an engineer, a surveyor, a geospatial analyst — submits a CSV file to the
twin API for a **declared purpose**. The file is stored verbatim with its SHA-256, validated against the contract of
that purpose, and then exactly one of three things is recorded:

| Result | When | What exists afterwards |
|---|---|---|
| `accepted` | nothing is wrong with the declaration, the file or its references | an **immutable dataset version**, registered with its provenance and lineage, and its rows in the tables of its purpose — available to that purpose's workflow without any manual step |
| `quarantined` | the file reads as the contract, and at least one record or reference is not acceptable | the submission, the original bytes, the reasons (code, message, row, column). **Nothing** in any operational table |
| `rejected` | the declaration or the file cannot be read as the declared contract (not UTF-8, not CSV, a missing or unknown column, a checksum that does not match, an unknown purpose) | the same as quarantined |

A file is accepted **whole or not at all**. Rows are never dropped, repaired or guessed. An upload is never a dataset
by itself, and a dataset is never ground truth because it was uploaded.

Two purposes exist in this slice — the two the downstream schemas need to prepare D-3:

| Purpose | Schema id | Feeds | Downstream workflow |
|---|---|---|---|
| `match_reference_labels` | `weespas.contribution.match-labels.csv/1` | `match_label_set` (with its `purpose`, twin 0015), `match_label` (twin 0007) | matching evaluation and calibration — the D-3 preparation path of the identity workstream: `twin.identity.evaluation` (`evaluate`, `calibrate`), `twin.identity.measure.match_quality()`, `v_match_label_measure`; listed by `v_contribution_label_set`, `GET /v1/reference-label-sets`, `python -m PE.twin.contributions label-sets` |
| `field_observations` | `weespas.contribution.field-observations.csv/1` | `observation`, `field_observation_detail`, `observation_review` (twin 0002) under a `provenance` record | field observations and reference measurements: `v_observation_evidence` |

## 2. Design

```
 contributor (Weespas session)            twin API                                   twin database
 ─────────────────────────────            ────────                                   ─────────────
 POST /v1/contributions  ───────────────► authenticate (RS256 + session authority)
   body = the CSV, byte for byte          authorise (explicit contribution grant)
   Contribution-Declaration: …            bound (size, rate)
   Content-SHA256: … (optional)           FILE it ── twin_contributor ─────────────► contribution_submission
                                                     (INSERT only; reads back only      contribution_original (bytes; DB checks sha256)
                                                      its own rows, never the bytes)
                                          wait ≤ TWIN_API_DECISION_WAIT_S            worker: python -m PE.twin.contributions process --watch
 ◄─ 201 accepted · 200 same again ·       read the result (twin_api, read-only) ◄──   twin_worker, ONE transaction per submission:
    202 pending · 422 rejected /                                                        integrity → declaration → file → registry checks
    quarantined + reasons                                                               → contribution_result
                                                                                        → (accepted) dataset_generation, publication_event,
                                                                                          active_publication, processing_run/-input,
                                                                                          [provenance, observation, …] | [match_label_set,
                                                                                          match_label], contribution_dataset_version,
                                                                                          contribution_event
```

**Why two credentials and a worker.** The twin API holds no credential that can change the registry (12 §10). The
contribution path follows the pattern of the reviewer's decisions (`adjudication_request` → worker): the API's
`twin_contributor` credential can only *file what was received*; `twin_worker` validates and registers. An API process
that is compromised can therefore file submissions — it cannot accept one, write a label, or read a contributed file
back. No new queue exists: a pending submission is a row without a result, as a pending decision is.

**Why the bytes are in the database.** One transaction stores the submission and its bytes; the database checks that
the bytes hash to the recorded SHA-256 (a `CHECK`) and are the ones the submission recorded (a trigger); the backup
contains them; no shared file system between the API and the worker is needed. The bound is 5 MiB per file.

**What is reused.** Registration writes the existing generation / lineage / publication / label / observation tables
(§7). Authentication is the existing Weespas session and session authority (`twin/api/auth.py`). No second ingestion
framework, queue or authentication was added.

Code: `twin/contributions/` (`contract.py` — the contract and every check that needs no database; `service.py` —
submit, process, serve, read; `__main__.py` — the worker and operator commands), `twin/api/contributions.py` (the
routes), `twin/migrations/0016_csv_contribution.sql`, `twin/migrations/0022_contribution_credential_least_privilege.sql`,
`ops/db/privileges.py` (the `twin_contributor` role; `RoleModel.restricted_read`, `RoleModel.submitter_reads`).

## 3. Who may contribute — and the permission that is missing

**Finding (inspected, 2026-12-04).** Weespas has four primary roles (`user`, `agent`, `staff`, `admin`:
`weespas/models/user.py`) and additive roles in `user_roles` (`professional`, `property_owner`, `tenant`,
`authority`). The session authority answers the twin with the **primary** role only
(`weespas/routers/internal_auth.py`: `decide(…, load_roles=False)`), and the `professional` role is granted by an
administrator **without credential evidence** (06 §6; `twin/api/config.py` refuses it as a reviewer role for that
reason). `role_applications` covers agent and staff only. **No existing role or permission means "verified
professional data contributor", and none that the twin could read.** Making `staff`, `admin` or every signed-in user a
contributor would each grant more than was decided; inventing a role would be a product decision.

**What is implemented — the narrowest existing authority.** Contribution is an **explicit grant to an account**, the
mechanism the identity-review grant already uses (OD-3):

- the account's Weespas subject is listed in `TWIN_CONTRIBUTOR_SUBJECTS` (default: empty — **nobody contributes**), or
- the session authority's answer carries the capability `twin:data_contribution` (read when present; Weespas does not
  send it today; never read from a token).

No role grants it, in any environment. A contributor is not a reviewer and gets nothing else. Everyone else is
refused: no session 401, a signed-in account without the grant 403 — an ordinary user, staff and an administrator
alike. Every refusal is an audit event.

**The narrow Owner decision needed** (a new entry of the owner-decision register; its number is the coordinator's to assign).

> *Which accounts may contribute data, and on what evidence?* Either (a) the Owner names the contributor subjects per
> environment (works today, no code change), or (b) Weespas issues the capability `twin:data_contribution` from a
> verified professional credential (the M13 credential workflow) and the session authority reports it — an upstream
> change. Until then (a) is the only grant and production starts with no contributor.

**Ownership.** A contributor reads the submissions filed under their own subject and no others. A platform role is
not ownership: staff and admin sessions receive the same `404` for a submission that is not theirs as for one that
does not exist — and the attempt is recorded. Nobody downloads a file through the API (§9).

## 4. The request

```
POST /v1/contributions
Authorization: Bearer <the Weespas RS256 session token>
Content-Type: text/csv
Contribution-Declaration: <base64url of the declaration, a JSON object of at most 6 000 bytes>
Content-SHA256: <64 hex digits>          optional; when given it is VERIFIED and a mismatch rejects the file unread
Contribution-Filename: holdout.csv       optional; a display name — sanitised, never used as a path

<the CSV file, byte for byte>
```

| Answer | Meaning |
|---|---|
| `201` | accepted; the body is the submission with its dataset version |
| `200` | the same submission was already on file (`"replay": true`): the answer is the result on file |
| `202` | filed; the worker has not judged it yet (`Location`, `Retry-After`) |
| `422 contribution_rejected` / `contribution_quarantined` | not accepted; `error.details.submission.reasons` lists why |
| `400` / `415` / `413` / `429` | the request could not be filed at all (no or malformed declaration header; not `text/csv`; larger than 5 MiB — refused before authentication; too many submissions). Nothing is stored; the refusal is an audit event |
| `401` / `403` / `503` | no valid session / no contribution grant / the session authority or the contribution credential is unavailable |

Other routes: `GET /v1/contributions` (own submissions), `GET /v1/contributions/{submission_uid}` (one, with reasons,
report, dataset version and history), `GET /v1/contributions/contract` (this contract as JSON), and — for identity
reviewers — `GET /v1/reference-label-sets` (§8).

## 5. The CSV contract (version 1)

### 5.1 The file

| Rule | |
|---|---|
| Media type, encoding | `text/csv`, **UTF-8**. A byte-order mark is accepted and reported. UTF-16 and other encodings are rejected (`not_utf8`) |
| Content sniffing | a file that starts like a zip / xlsx, PDF, image, gzip, OLE2 (`.xls`), Parquet, SQLite or executable, or contains NUL or control characters, is rejected (`not_csv`) whatever its name or declared type |
| Delimiter, quoting | comma; `"` quotes; strict parsing — a malformed quote rejects the file (`csv_syntax`). A semicolon- or tab-separated file reads as one unknown column and is rejected |
| Header | the first line. Names are compared **trimmed and lower-cased** — no other alias exists. Every column must be known to the schema (`unknown_column`), none may repeat (`duplicate_column`), every required column must be present (`missing_column`) |
| Missing value | an **empty cell**. `NA`, `null`, `NaN`, `-` are values — and are not numbers |
| Numbers | plain decimals (`-3.2`, `1e-3`). No `NaN` / `Infinity`, no thousands separator, no decimal comma |
| Times | ISO-8601 date **and** time **with a UTC offset** (`2026-11-30T09:15:00+03:00`, `…Z`); not in the future; inside the declared collection period (by the date as written) |
| Text | does not start with `=`, `+`, `-` or `@` (`formula_like_value`): a stored value must be safe to open in a spreadsheet |
| Blank lines | ignored, and counted in the report |
| Limits (engineering bounds of the slice, not product limits) | 5 MiB per file · 50 000 data rows (5 000 for a label file, §5.3) · 1 000 characters per cell · 200 reasons reported per submission (the total is always reported) |
| Echo | a value of the file quoted in a reason is cut to 80 characters, stripped of control characters and prefixed with `'` when a spreadsheet would read it as a formula |

What is normalised applies to the **parsed copy** only and is listed in the report and in the dataset version
(`transformations`): the byte-order mark, the case and surrounding blanks of header names, surrounding blanks of cells,
the order of a pair, a coordinate transformation. **The original bytes are never changed** and stay recoverable (§9).

### 5.2 The declaration (both purposes)

| Field | Required | Rule |
|---|---|---|
| `purpose` | yes | `match_reference_labels` or `field_observations` |
| `schema_id` | yes | the schema id of the purpose (§1) |
| `dataset_key` | yes | the contributor's name for the dataset: `^[a-z][a-z0-9_.-]{2,63}$`. Versions accumulate under (contributor, purpose, `dataset_key`) |
| `title` | yes | 3 … 200 characters |
| `evidence_class` | yes | `real_world` or `synthetic_fixture`. A fixture is recorded as **simulated** and can never be registered as a field observation or an independent reference |
| `source` | yes | `name`, `organisation`, `method` (how the data was collected or labelled), `licence` — each required; `reference` optional. The licence is **as declared, not verified** |
| `collected_from`, `collected_to` | yes | dates; from ≤ to ≤ today |
| `notes` | no | ≤ 1 000 characters |

Unknown fields are refused. The contributor is **not** a declaration field: it is the authenticated session.

### 5.3 `match_reference_labels`

Declaration, additionally: `processing_run_id` (the imported M4 run whose footprints are labelled), `label_role`
(`calibration` or `evaluation`), `reference_class` (`independent_reference` or `artificial_test_fixture`),
`independence_statement` (required for an independent reference: how the labels were made without sight of the
matcher's or M4's decision), `sampling_design` (optional object).

**`reference_class` is a declaration, not a class the contributor can confer** (twin `0017`, 2026-12-05). The value
is recorded verbatim with the submission and in the label set's `sampling_design.declared_reference_class`; what is
STORED on the label set is `contributor_declared` for real evidence (`artificial_test_fixture` for a fixture) —
never `independent_reference`. See §8a.

| Column | Required | Rule |
|---|---|---|
| `a_footprint_id`, `b_footprint_id` | yes | two **different** footprints of the declared run (`m4_footprint_key`). Stored with `a < b` as `match_label` requires; a row written the other way round is the same pair and the swap is reported |
| `label` | yes | `same` · `different` · `split` · `merge` · `not_a_building` — the vocabulary `match_label` can hold. `partial` and `cannot_tell` of the ground-truth plan have no column yet: a file that carries them is quarantined, never coerced |
| `labelled_by` | yes | a labeller **identifier** (`[A-Za-z0-9._:-]`, ≤ 64) — never a name, an e-mail address or a phone number |
| `labelled_at` | yes | time (§5.1) |
| `evidence_ref` | yes | what was looked at (imagery source and date, field visit reference); ≤ 300 characters |
| `pair_id` | no | when given, it must be the pair M4 evaluated for these two footprints. When absent it is resolved (a pair M4 never evaluated is stored with no `pair_id`: no evidence is invented) |
| `county_key` | no | when given, it must be the county of the pair (or of footprint *a* when M4 evaluated no pair) |

Purpose-specific rules: the run exists and its import is complete; **one label per pair** in a file
(`duplicate_pair`); an artificial run takes `artificial_test_fixture` labels only and real evidence never takes them
(`reference_class_mismatch`); and **calibration and evaluation never share a pair** (`role_leak`).

That last rule is **not** this slice's own: it is the rule of twin migration 0015 (identity workstream, D-3
preparation). The contribution path feeds it — a contributed label set declares `match_label_set.purpose`
(`label_role` `calibration` → `calibration`, `evaluation` → `independent_evaluation`), and the database trigger
`trg_match_label_separation` then refuses, for **every** caller, a pair that is already labelled in a set of the other
purpose — of any run, whoever wrote it, whatever its version. The validator asks the same question first
(`twin_match_label_set_purpose()`), so that a contributor gets every such pair with its line instead of one exception.
`contribution_dataset_version.label_role` and the label set's `purpose` always agree (checked by the database).

A label file holds at most **5 000** rows (other files: 50 000): every label takes a transaction-scoped advisory lock
in that separation rule and one registration is one transaction, while PostgreSQL's default lock table holds 6 400
locks. The bound is an engineering bound; see §12.

A footprint ↔ `wsp_id` label is **not** part of this contract: `match_label` holds footprint pairs only. The relation
of a labelled footprint to a permanent identity stays where it is — the admission and resolution records of the
registry.

### 5.4 `field_observations`

Declaration, additionally: `crs` — `EPSG:4326`, `EPSG:4210`, `EPSG:32736`, `EPSG:32737` or `EPSG:21037`, the CRS the
`x` and `y` columns are in (ADR-0002; `EPSG:3857` is a display CRS and is refused); `credential_ref` (optional: the
contributor's professional registration, recorded — **not verified**).

| Column | Required | Rule |
|---|---|---|
| `record_id` | yes | the record's stable key within the dataset (`[A-Za-z0-9._:+-]`, ≤ 80); unique in the file. A later version supersedes the record with the same `record_id` |
| `quantity` | yes | `^[a-z][a-z0-9_]*$` — what was observed (`settlement_reference`, `building_height`, …). No catalogue of quantities exists in this slice |
| `value` / `value_text` | one of them | a finite number, and/or a text (≤ 300). Text only: the unit is `1` |
| `unit` | yes | `mm`, `cm`, `m`, `mm/yr`, `deg` or `1`. Values are stored **in the unit given** and never converted |
| `observed_at` | yes | time (§5.1) |
| `x`, `y` | yes | easting / longitude and northing / latitude in the declared CRS: finite numbers inside the range of that CRS. After the transformation to EPSG:4326 the point must lie inside the extent the twin works in — the Kenya bounding box of the inventory checks (longitude 33 … 42, latitude −5 … 5) |
| `method` | yes | the measurement method (≤ 300) |
| `uncertainty`, `uncertainty_kind` | both or neither | a non-negative number and `1sigma` / `2sigma` / `range`. Neither: recorded as `unknown` — never as zero |
| `position_accuracy_m`, `position_accuracy_basis` | both or neither | neither: recorded as `not_assessed` |
| `wsp_id` | no | the permanent identity of the building observed. It must name an **active building**; anything else — unknown, ended, not a building — gets one answer (`wsp_id_not_usable`), so a contributor learns nothing about records that are not theirs to see |
| `equipment`, `equipment_serial`, `calibration_ref`, `calibration_date` | no | absent ones are listed in `field_observation_detail.missing_metadata`, as the table requires |

A `real_world` file is registered with origin `field_observation` under the data source `field.weespas_personnel`,
with a `field_observation_detail` row per record (observer = the contributor's Weespas subject and role) and an
`observation_review` row `submitted` — collected, **not** reviewed and never automatically authoritative. A
`synthetic_fixture` file is registered with origin `simulated` under the same catalogued source (the convention of
the M5.1 fixtures: the source a fixture stands in for, the origin that says what it is), with a `simulation_run`, the
source classification "SYNTHETIC engineering fixture (simulated)" and no observer. The data-source catalogue is not
changed by this slice. A dataset keeps its evidence class across versions. Contributed observations are
generations of `weespas_contribution`: the InSAR read path (`source_system = 'insar'`) never returns them.

## 6. Idempotency, duplicates and versions

| Case | Rule |
|---|---|
| The same contributor sends the same bytes with the same declaration | **the same submission**: no second row anywhere; the answer is the result on file (`200`, `replay: true`) — whether it was accepted, quarantined or rejected. A file name or a checksum header is not content |
| Changed bytes (or a changed declaration) for the same `dataset_key` | a new submission; when accepted, **version N + 1**, which names the version it supersedes. Version N is untouched and says `is_current: false` |
| Another contributor sends the same bytes | their own submission, of their own dataset |
| A duplicate record inside a file | a reason (`duplicate_pair`, `duplicate_record`) — the file is quarantined |
| A corrected observation | a new observation row that supersedes the earlier one of the same `record_id` (append-only, as `observation` requires); a record absent from the new version stays on record as part of the superseded version |
| A submission repeated after the registry changed | still the result on file. To have the same bytes judged again, change the declaration (e.g. `notes`) |

The submission key is SHA-256 over (contributor, purpose, dataset key, declaration, bytes), length-prefixed. Versions
are consecutive and name their predecessor: the database refuses anything else
(`trg_contribution_dataset_version_check`). `active_publication` (source system `weespas_contribution`, one scope per
dataset) points at the current version's generation.

## 7. What an accepted version registers

| Table | What |
|---|---|
| `contribution_result` | `accepted`, the validation report, the validator version |
| `dataset_generation` | source system `weespas_contribution`; the manifest: declaration, contributor, original checksum / size / name, validation summary, every transformation; `contains_simulated` is true for a fixture |
| `publication_event`, `active_publication` | `registered`, `activated`; the current version of the dataset |
| `processing_run`, `processing_input` | the tool and validator version; the original file by checksum (`contributor_original`) |
| `contribution_dataset_version` | version, predecessor, checksum, generation, label set or provenance, role, records, transformations |
| labels | `match_label_set` (`reference_class` = `contributor_declared` or `artificial_test_fixture` — never the declared `independent_reference`, §8a; `purpose` = `calibration` or `independent_evaluation`; role, version, the declared class, the independence statement, `reference_authority` and the note "declared by the contributor; not verified and not approved" in `sampling_design`), `match_label` |
| observations | `provenance` (access class `professional`, review state `unreviewed`, the declared CRS and the transformation in `quality`), `observation`, `field_observation_detail`, `observation_review`, or `simulation_run` for a fixture |
| `contribution_event` | `integrity_verified`, `accepted`, `registered`, `made_available` — or `rejected` / `quarantined` / `processing_failed` |

All of it in **one transaction**. A fault rolls everything back: nothing of the failed submission exists and no earlier
version changes. The fault is recorded (`processing_failed`); after three attempts the submission is quarantined
(`processing_failure`) instead of being retried for ever.

## 8. Downstream availability

An accepted label set is a row of `match_label_set` like any other, with its declared `purpose`. The D-3 preparation
path reads it with no change and no manual step: `twin.identity.evaluation.evaluate(engine, label_set_id, …)` measures
a registered matcher configuration on an `independent_evaluation` set and stores the record (`match_evaluation`, bound
to the version of the labels); `evaluation.calibrate()` takes a `calibration` set; each refuses a set of the other
purpose. `measure.match_quality(conn, label_set_id)` and `v_match_label_measure` read it as before. What tells that
path *which* contributed sets exist, and what they are, is `v_contribution_label_set` — role and purpose, reference
class, run, dataset version, whether it is current, contributor, checksum, generation and manifest hash — through
`service.label_sets()`, `GET /v1/reference-label-sets` (identity reviewers) and
`python -m PE.twin.contributions label-sets [--role evaluation]`.

Tested end to end on a synthetic label set (`test_contributions.py`): accepted → listed → `evaluation.evaluate()` stores
a `match_evaluation` row whose evidence class is `synthetic_fixture` and whose status reads "SYNTHETIC — software
validation only; NOT real-world accuracy evidence". **That is a statement about the plumbing, not about the matcher.**

A submission that is pending, quarantined or rejected is in none of them: no row of it exists in `match_label_set`,
`match_label`, `observation` or `dataset_generation`.

**What acceptance does not do.** It approves nothing. No `match_validation` row is written (that stays a reviewed
migration with the Owner's approval reference), no threshold, band, policy or matcher configuration changes, and
`match_quality()` still answers `NOT_VERIFIED` for anything but an independent reference with enough pairs. A
contributed set is **not** an independent reference, whatever its contributor declared (§8a) — verifying and
approving one is ADC-11 and D-3, and no such process exists.

## 8a. The independent-reference trust boundary (twin `0017`, 2026-12-05)

**The defect.** `0016` stored a contributed label set with the reference class its contributor declared. For real
evidence the only accepted declaration was `independent_reference`, so every real contributed label set became an
`independent_reference` on the contributor's own word — and the rules of `0015` then treated it as one: a calibration
or evaluation on it was stored as `real_reference` evidence ("measured on an independent real-world reference"), and
such an evaluation satisfied the database's condition for a **production** promotion of a matcher configuration.

**The boundary now.**

| Layer | Rule |
|---|---|
| contract (`contract.py`) | `reference_class` stays a declared field (`independent_reference` \| `artificial_test_fixture`), so ordinary submissions are unchanged. `STORED_REFERENCE_CLASS` maps the declaration to what is stored; `GET /v1/contributions/contract` says so. Unknown declaration fields, unknown classes and extra CSV columns are rejected as before |
| service (`service.py`) | the label set is written with `contributor_declared` (or `artificial_test_fixture`); `sampling_design` keeps `declared_reference_class`, the independence statement and `reference_authority`; the `made_available` event and the contributor's own view carry the same |
| database (`0017`) | `twin_match_label_set_evidence_class()` is the one reading of what a label set is evidence of: a set registered by the contribution path is `contributor_declared_unverified` (or `synthetic_fixture`) **whatever its stored column says**. `trg_contribution_dataset_version_check` refuses a contributed label set stored as `independent_reference` or `review_queue`. `twin_match_measurement_check` refuses a calibration / evaluation row whose `evidence_class` is not that reading. `twin_match_config_promotion_check` refuses a production promotion unless that reading is `real_reference` |
| evaluation (`evaluation.py`, `measure.py`) | the evidence class is read from the database function, not derived from the column; `contributor_declared_unverified` is reported as "NOT ACCURACY EVIDENCE"; `match_quality()` is `NOT_VERIFIED`. Calibration and evaluation still RUN on a contributed set (software plumbing, non-authoritative evaluation) |
| API (`GET /v1/reference-label-sets`) | each set shows `declared_reference_class` and `reference_authority` |
| contributor credential | unchanged in what it WRITES: INSERT on `contribution_submission` and `contribution_original` only. It cannot write, re-class or evaluate a label set, or promote a configuration (pinned by test). Since twin `0022` it no longer reads like the API's read credential: it reads no label set, evaluation or registry table at all (§9a) |

**Databases that already hold such a set.** Nothing is rewritten (the tables are append-only). The function above
covers a label set that `0016` stored as `independent_reference`: after the upgrade it is `contributor_declared_unverified`
for every measurement and promotion. An evaluation row that was stored as `real_reference` before the upgrade keeps
its text, but can no longer support a production promotion (the trigger reads the label set, not the row). The
upgrade **stops** if a production configuration already operates on such an evaluation and names it — roll it back
first (`evaluation.rollback`).

**What does not exist.** A way to make a contributed label set an independent reference. There is no verification
record, no approver role and no criterion: that process is the Owner's to define (D-3 — DEFERRED; ADC-11). Until then
a contributed set stays unverified. The operator path `evaluation.create_label_set(reference_class =
'independent_reference')` (the D-3 preparation of `0015`, worker credential, no contributor involved) is unchanged
and is not an approval either.

Tests: `twin/tests/test_contribution_reference_trust.py` (the production path in a disposable database; the upgrade
of a database that already holds a self-declared set; the database refusing when the service mapping is bypassed).

## 9. Security and privacy

| Control | How |
|---|---|
| Authentication | the existing path: RS256 Weespas token verified with the public key, then the session authority on every request. No parallel authentication |
| Authorisation | the explicit contribution grant (§3); deny by default; refusals are audit events (`authz.denied`, reason `not_data_contributor`) |
| Attribution | `contribution_submission`: the subject and role the session authority reported, how the session was authenticated (token hash, session id, grant, request id), server-assigned time and filing credential |
| Ownership | own submissions only; `404` for anyone else, staff and admin included, recorded as `contribution_not_disclosed` |
| Source-evidence confidentiality | the original bytes live in `contribution_original`, which **only `twin_worker` and `twin_backup` can read** (`RoleModel.restricted_read`): not the API's read credential, not the reviewer credential, not the contribution credential that wrote them. No route returns a file. An operator recovers one with `python -m PE.twin.contributions export-original` (checksum verified, never overwrites) |
| Least privilege | `twin_contributor`: `INSERT` on `contribution_submission` and `contribution_original`; `SELECT` on four tables only — the two readiness records and, **by row** (the database-verified session's own), `contribution_submission` and `twin_operator_designation`; no other table, no view, no sequence, no other write (§9a, twin `0022`). The API refuses to start when that credential can do more or less (`verify_credentials`) |
| Integrity | SHA-256 computed on receipt; the database refuses bytes that do not hash to it; a client checksum, when declared, is verified before anything is read |
| Immutability | all five tables are append-only for every role (guard triggers) and the worker holds no `UPDATE` / `DELETE` on them |
| Audit | durable: `contribution_submission`, `contribution_result`, `contribution_event`. Operational: one `contribution.filed` line per submission (subject, submission, outcome, replay — never the declaration, the file or its name) |
| Abuse bounds | body limit 5 MiB on this one path (262 144 bytes everywhere else), enforced before authentication; per-contributor rate limit (`TWIN_API_CONTRIBUTIONS_PER_MINUTE`, default 10); bounded reasons; formula-safe echo; file names are display names only |
| Personal data | the contributor's Weespas subject and role; a labeller is a pseudonymous identifier by contract (names, e-mail addresses and phone numbers are refused); `wsp_id` references are resolved without disclosing restricted records |

### 9a. What the contribution credential reads (twin `0022`, 2026-12-06)

**The residual it closes.** Until `0022` the role model gave `twin_contributor` the reads of a read-only role.
Measured on `85389df`, in a database provisioned and migrated as production: `SELECT` on 83 of 86 tables (all but
the three restricted-read ones), on 18 of 18 views and on the state of 10 of 10 sequences, and `SELECT` by default on
every table a future migration creates. A process holding the credential could read every contributor's declaration
and authorisation evidence, every Owner designation and the whole registry — none of which filing a submission needs.

**The rule now.** The credential holds `SELECT` on **4** tables, 0 views, 0 sequences, and nothing by default:

| Table | Why it is read | Which rows |
|---|---|---|
| `twin_database_identity`, `twin_schema_migrations` | the readiness gate of every runtime credential (`twin/schema_check.py`): is this a twin database, of this release | all (bookkeeping; no contributed data) |
| `contribution_submission` | the idempotent replay lookup (§6), `INSERT … RETURNING`, and `0016`'s trigger that checks the bytes against the submission they belong to | **only those the verified session filed** |
| `twin_operator_designation` | `0021`'s trigger: the verified account must be a designated data contributor | **only the verified account's own `data_contribution` designation** |

"The verified session" is `twin_verified_session()` (`0021`): the subject of the Weespas session authority's assertion
that the API presented in this transaction — never a column value, an argument or a setting. Without one the
credential reads **no row** of either table. It cannot read another contributor's submission (by identifier, by key,
by subject, through a join or `COPY`), the original bytes, a validation result, a dataset version, the history, a
label set, an observation, an asset, any view or any sequence; it cannot switch the row security off.

| Layer | What enforces it |
|---|---|
| role model (`ops/db/privileges.py`) | `RoleModel.submitter_reads` — a submitter with a read allow-list (`TWIN_CONTRIBUTOR_READS`): `apply_grants` grants `SELECT` on the allow-list only and no default privilege; `audit()` reports any other table-, column-, view- or sequence-level privilege, a default privilege, and a missing allow-list grant |
| database (`0022`) | row-level security on `contribution_submission` and `twin_operator_designation` (enabled; not forced — the owner's views are how `twin_api` reads, and the contribution credential holds no view): policies `…_filer` (the contribution credential: rows of the verified session; the same binding as `WITH CHECK` for what it inserts), `…_registrar` (`twin_worker`: every row, as before), `…_readers` (`twin_api`, `twin_reviewer`: as before). The migration also revokes what the previous release granted, so an upgraded database has no window before the role model is re-applied |
| readiness (`twin/schema_check.py`) | `contribution_row_security_findings`: a database without the row security, with a missing, extra or re-targeted policy, or with a contributor policy that is not bound to the verified session, is not ready — every runtime credential refuses to start |
| API start-up (`twin/api/app.py`) | `verify_credentials`: `TWIN_CONTRIBUTION_DATABASE_URL` is refused when its role reads any relation beyond the allow-list, the state of a sequence, less than the allow-list, or a row-bound table without row security |

**What did not change.** The two-credential boundary (the API files, `twin_worker` validates and registers), `0021`'s
verified-filer trigger (it fires before the policy is checked, so its refusals are the answers a caller gets), the
append-only guards, and the read path of a contributor's own submissions: `GET /v1/contributions…` reads through
`twin_api` and `v_contribution_submission`, filtered by the API on the authenticated subject.

**What is NOT closed (residual).** The database does not bind those *status reads* to the verified subject: `twin_api`
is not a presenter of the `twin-session` assertion profile (`ops/db/assertions.py`), so it presents no assertion, and
it reads every contributor's submission metadata, results, history and dataset versions (never the bytes) like every
other table of the twin. Binding them would need (a) `twin_api` — or the contribution credential — as the presenter
for those reads, and (b) row security on `contribution_result`, `contribution_event` and
`contribution_dataset_version` as well, with a policy for the reviewer's `GET /v1/reference-label-sets`. That is a
change to the read credential's model, not to this slice: recorded, not attempted. The ownership rule of §3 is
therefore enforced by the API for reads (tested: another contributor's submission is the 404 of an unknown one) and
by the database for filing.

Tests: `twin/tests/test_contribution_credential_least_privilege.py` (direct SQL on the real credential: what it can
and cannot read and write; drift reported, refused and repaired; a version-21 database with the previous release's
grants upgrades additively to the schema, policies and privileges of a fresh install).

Open privacy points — proposed to the coordinator for `docs/privacy/*` (they are not decided here): the retention of
submissions and of the original bytes of rejected and quarantined files (kept indefinitely today: the tables are
append-only), and how an erasure request of a contributor's account is honoured for attribution records.

## 10. Operating it

```bash
# API (deploy/twin.env): the contribution credential and who may contribute
TWIN_CONTRIBUTION_DATABASE_URL=postgresql+psycopg2://twin_contributor@db:5432/twin
TWIN_CONTRIBUTOR_SUBJECTS=<weespas subject>,<weespas subject>      # default: none

# worker (twin_worker), next to the adjudication worker
python -m PE.twin.contributions process --watch

python -m PE.twin.contributions label-sets --role evaluation       # what the evaluation path can read
python -m PE.twin.contributions export-original <submission_uid> --out file.csv
python -m PE.twin.contributions contract                           # this contract as JSON
```

Migration `0016` is applied by `python -m PE.twin.migrate apply` like every other; provisioning
(`python -m PE.ops.db provision --service twin`) creates the `twin_contributor` role. Without
`TWIN_CONTRIBUTION_DATABASE_URL` the API answers `503 contribution_writes_unavailable` — it never falls back to
another role.

## 11. Verification (2026-12-04 / 05)

Tests: `twin/tests/test_contribution_contract.py` (58 — the contract, no database) and
`twin/tests/test_contributions.py` (24 — the API, both credentials, the worker and the registry on a disposable
PostgreSQL + PostGIS). Fixtures: `twin/tests/fixtures/contributions/` — **synthetic engineering fixtures**, described
there. Existing tests that pin the route inventory and the role matrix were extended, not relaxed
(`test_twin_api_residual_hardening.py`: 24 → 29 routes, each new one with its session dependency;
`test_twin_api_hardening.py`, `test_database_privilege_boundary.py`, `test_identity_m5_2_migration.py`: the
`twin_contributor` role and the restricted-read table).

| Run | Command | Result |
|---|---|---|
| the touched test files, together | `ci/test-backend.sh twin -k "test_contribution or test_twin_api_residual_hardening or test_twin_api_hardening or test_database_privilege_boundary or test_identity_m5_2_migration"` | exit 0 — 137 passed, 0 failed, 0 skipped |
| existing suites the role-model change can affect | the runner's pytest step, invoked directly, `-k "test_twin_api or test_privileges or test_provisioning or test_backup or dwelling or test_ingest_m3 or test_identity_evidence or test_identity_evaluation or test_identity_references"` | 270 passed, 0 failed |
| demonstration | `test_demonstration_submit_valid_then_invalid_then_the_same_again` with `PE_CONTRIBUTION_DEMO_OUT` | valid → `201 accepted`, version 1, listed and consumed downstream; invalid → `422 contribution_quarantined` with row and column; the same file again → `200`, `replay: true`, no new row |

Evidence (logs, JUnit, the demonstration transcript): `~/.local/share/pe-evidence/m7-eng-2026-12-04-s0bde277a/contributions/`.
The full twin suite and the release gates were not run by this workstream (they are the coordinator's). **Every
figure a test computes is on synthetic fixtures: none is accuracy evidence.**

## 11a. Verification of 2026-12-06 (after the M7 checkpoint `85389df`)

| What | Where |
|---|---|
| Two tests of §11 failed on `85389df` and were corrected (the tests, not the product): one pinned the restricted-read list of before `0021`; one filed rows on the contribution credential without the verified session `0021` requires | `twin/tests/test_contributions.py` |
| Contract rules that had one example or none — every binary signature, delimiter and quoting, header normalisation without aliases, the number and time grammar, formula-like text in every free-text column, each required column and each row-level reason code of both purposes, the row bound of an observation file; and with the database: a byte-order mark end to end, every supported CRS with its transformation, an ended building identity, eight identical submissions at once | `twin/tests/test_contribution_contract_rules.py` |
| A defect found by those tests and fixed: numbers and the CRS code were matched with `\d`, which also matches the digits of other scripts (`١٢` was read as 12.0, `EPSG:٤٣٢٦` and `EPSG:04326` as EPSG:4326). A plain decimal is ASCII and a CRS is one of the five spellings, exactly. The contract text of §5 did not change | `twin/contributions/contract.py` (`_number`, `_date`, `parse_crs`) |
| Least privilege of the contribution credential (§9a) | `twin/tests/test_contribution_credential_least_privilege.py`; matrix and pins updated in `test_database_privilege_boundary.py`, `test_contributions.py`, `test_identity_m5_2_migration.py`, `test_verified_reviewer_identity.py` |
| The real-process check: unauthorised submissions (no token; an ordinary user, staff, an administrator; designated but not granted; granted but not designated — refused by the database), accepted label and observation files, replay, a new immutable version, quarantined and rejected inputs, ownership, the bytes, attribution to the Weespas-verified subject | `dev/e2e/csv_contribution_e2e.py --out DIR` (62 checks; fewer than 62 fails the run) |

Evidence (commands, exit codes, logs, the e2e record): `~/.local/share/pe-evidence/m7-post-checkpoint-2026-12-06/csv/`.
The full twin suite and the release gates are the coordinator's. **Everything is synthetic; none of it is accuracy
evidence.**

## 12. Limits of the slice

- **No web interface.** The capability is the API; the upload and management screens of 12 §12c step 8 are not built.
- **No real dataset was submitted.** Everything exercised is synthetic. D-3 is deferred and was not run.
- **One fixed pair of purposes**, in code. No purpose catalogue service, no subscription, no refresh of derived
  products, no adaptation, promotion, rollback or approval workflow (ADC-01 … ADC-12, unchanged allocations).
- **The label vocabulary is that of `match_label`.** `partial`, `cannot_tell`, double labelling with agreement
  measures and the entity level of the ground-truth plan need schema work that belongs to D-3's design.
- **Independence is declared, not verified** — and since `0017` a declaration confers nothing (§8a): a contributed
  label set is `contributor_declared`, never an independent reference, and there is no process that verifies one. The
  licence and the contributor's credential are declared, not verified, too.
- **The calibration / evaluation separation is per pair** (twin 0015). The plan's split by H3 resolution-7 cell (so
  that two pairs about the same block never fall on both sides) is a property of the sample design and is not checked
  here.
- **A label file holds at most 5 000 rows.** The bound follows from the per-label advisory lock of the separation
  rule and PostgreSQL's default lock-table size; the exhaustion itself was reasoned, not reproduced (SUSPECTED). A
  larger label set is submitted as several datasets, or the rule's locking is revisited by its owner.
- **The contribution credential read like the API's read credential** — CLOSED 2026-12-06 (twin `0022`, §9a): it
  reads four tables, two of them by row. What remains: a contributor's *status reads* go through the read credential
  and are bound to the subject by the API, not by the database (§9a, residual).
- **The extent check is the Kenya bounding box**, not the accepted processing extents of M3.
- **Quantities are not catalogued**; units are an allow-list. A reference-measurement standard per quantity is future
  work.
- **Processing is serial** (one advisory lock) and sized for files of at most 50 000 rows. No latency or throughput
  target is stated or measured (ADC-12 / M16).
- **A real-process check was missing** — ADDED 2026-12-06: `dev/e2e/csv_contribution_e2e.py` (§11a) drives the route
  over HTTP with the real Weespas process as session authority, the real twin API on the three production
  credentials and the real worker process. It is an engineering check on a throwaway stack with synthetic accounts
  and test-only designations; it is not part of `ci/test-backend.sh` (it is run like `ws2_identity_e2e.py`).
- **Retention and erasure** of submissions are undecided (§9).
