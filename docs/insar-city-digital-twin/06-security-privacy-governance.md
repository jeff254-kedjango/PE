# 06 — Security, privacy and professional governance

> Status: **PROPOSED**. The architecture builds on the existing controls in `SECURITY.md` (trust
> model §1, data-API access §2, session introspection §11.12) and does not weaken any of them.
> Trust diagram: [diagrams/05-security-trust-boundaries.md](diagrams/05-security-trust-boundaries.md).
>
> **Platform policy (2026-12-01).** The canonical privacy and data-access policy of the whole Weespas platform is
> [`docs/privacy/README.md`](../privacy/README.md), with its requirements
> [traceability record](../privacy/privacy-traceability.md), [access matrix](../privacy/access-matrix.md) and
> recommended [retention schedule](../privacy/retention-schedule.md). This document remains the **digital twin's**
> design: its data classes C0–C5 and access categories apply that policy to twin data. Where the two differ, the
> platform policy governs; §5 below (retention, provisional) is kept as the earlier record and is superseded as a
> recommendation by the platform schedule (owner decision OD-24).
>
> **Pointer (2026-12-17) — the platform-wide classification and reauthentication are planned in M18.** The classes
> C0 – C5 below classify **twin data**. The product vision adds a platform-wide requirement: a classification of data
> **and actions** (view, edit, export, delete, assign permissions, authorise transactions) by role, business scope
> and operation (WD-26), sensitive-action reauthentication with short-lived, operation-bound grants that never grant
> permissions (WD-25, WD-27), an encryption and key-management architecture, independent audit checkpoints, export
> controls and backup / restore proof. These are work packages M18-E … M18-J of the
> [product roadmap](../product/roadmap-m13-m23.md#m18); they extend this document's scheme and the
> [platform privacy policy](../privacy/README.md) and are not built yet. Nothing below is changed by this pointer.
> The M12 data-protection impact assessment (draft, not approved):
> [`docs/privacy/dpia-m12-building-condition-and-shop-floor.md`](../privacy/dpia-m12-building-condition-and-shop-floor.md).
>
> **Legal note:** this is an engineering design, not legal advice. Legal obligations under the Kenya
> Data Protection Act, 2019 and the ODPC regulations must be confirmed by qualified counsel. The
> regulatory facts below are graded `S` (search-attributed, page not read; see
> [03](03-data-source-catalogue.md)).

## 1. Regulatory context

| Item | Engineering consequence | Evidence |
|---|---|---|
| Data Protection Act, 2019: registration of data controllers and processors (s.18) | Weespas must register before processing personal data at scale. Treat as an M2 gate. | ODPC Registration Regulations, Legal Notice 265 of 2021: https://kenyalaw.org/akn/ke/act/ln/2021/265/eng@2022-12-31 (S, 2026-11-24) |
| Registration guidance and exemption thresholds | Applicability must be confirmed by counsel; do not rely on exemption | https://www.odpc.go.ke/wp-content/uploads/2024/02/ODPC-Guidance-Note-on-Registration-of-Data-Controllers-and-Data-Processors.pdf (S, 2026-11-24) |
| Data protection principles (lawfulness, purpose limitation, minimisation, accuracy, storage limitation, security) | Map to §§3–5 below | Act text — URL NOT VERIFIED in M1 |
| Data protection impact assessment for high-risk processing | DPIA required before M5 (dwellings), M12 (property condition) and M13 (field evidence) | NOT VERIFIED (counsel) |
| Cross-border transfer | Object storage and CDN region choice (ADR-0005) depends on it | NOT VERIFIED (counsel) |

## 2. Data classification

| Class | Examples | Default access |
|---|---|---|
| C0 Public geographic | Boundaries, terrain, public footprints, aggregated coverage, public hazard layers | Public |
| C1 Public-derived analytics | Ward-level aggregates, building-level screening indicators (with disclaimers) | Public or registered user (product decision, open Q-04) |
| C2 Personal | Owner identity, contact, phone, listings' exact location (already fuzzed: `weespas/services/geo_fuzz.py`) | Owner-controlled |
| C3 Sensitive personal | Occupancy, floor plans, dwelling interiors, inspection photos showing people or interiors | Owner + assigned professional |
| C4 Sensitive infrastructure | Utility networks, substations, dam internals, water-network topology | Institutional / authorised operator |
| C5 Professional evidence | Inspection reports, engineering assessments, verification records | Per evidence ownership (§6) |

## 3. Access categories

| Category | Who | Can see | Can write | Authentication |
|---|---|---|---|---|
| **Public** | Anyone; registered users for rate-limited tiers | C0, C1 | Nothing (flags/corrections via request) | None or Weespas session |
| **Owner-controlled** | Verified owner of a parcel/building/dwelling | Their C2/C3 records; who accessed them | Own attributes (as assertions, `evidence_state = submitted`), grant/revoke access | Weespas session + ownership verification (M5; mechanism open Q-05) |
| **Assigned professional** | Credential-verified professional assigned to a specific asset by the owner or an institution | C3/C5 for assigned assets only, time-boxed | Inspections, observations, verifications | Weespas session + `professional` role + verified credential + active assignment |
| **Institutional / authorised operator** | County authority, infrastructure operator, under agreement | C4 for their jurisdiction / network; C5 where agreement allows | Authority determinations (separate from engineering evidence) | Weespas session + `authority` role + organisation agreement record |
| **Platform staff** | Weespas staff | Operational need only; break-glass for C3/C4 with reason logged | Moderation, review-queue decisions | Existing `staff`/`admin` roles |

Implementation direction (M2/M5):

- Use PostGIS row-level security keyed on `access_class` + an assignment table.
- The twin API passes the introspected subject and roles from Weespas. This reuses the existing
  RS256 + `/internal/auth/introspect` pattern (`weespas/routers/internal_auth.py`,
  `InSAR-Final-main/backend/app/session_authority.py`).
- It fails closed, as all PE services already do.

## 4. Controls

| Control | Requirement | Existing basis | Gap / milestone |
|---|---|---|---|
| Data minimisation | Public responses never include C2+; exact coordinates of owner-linked assets are released only under owner grant | `geo_fuzz.py`, `routers/reveal.py` | Generalise to twin API (M5) |
| Sensitive-infrastructure generalisation | C4 geometries published publicly only generalised (e.g. ≥ 500 m) or not at all | — | M10 |
| Audit history | Append-only log of every read of C3/C4/C5 and every write/decision: who, what (`wsp_id`), when, why | `NotificationAudit` hash-chain pattern (`weespas` migration `e8f9a0b1c2d3` append-only guards) | **General audit log absent** ([01 §2.4](01-current-state-audit.md#24-authentication-authorization-and-access-control)); M2 |
| Encryption | TLS in transit (existing `DATABASE_SSLMODE`, gateway TLS 1.2/1.3); object storage server-side encryption; backups gpg (existing `ops/backup/pg_backup.py`) | yes | Extend to object storage (M2) |
| Least privilege DB roles | Owner/migrator/app/worker/backup separation | `ops/db/privileges.py` | Apply to `twin` DB (M2) |
| Rate limiting | Per-subject | `InSAR-Final-main/backend/app/ratelimit.py` (fails open) | Decide fail-closed for C3+ endpoints (M16) |
| Secrets | No secrets in repo; env templates checked | `.gitignore`, `ci/security.sh` (gitleaks), `ci/scripts/check_config.py` | Remove hard-coded dev seed credentials (`weespas/add_roles.py`, `add_staff_roles.py`, `seed_stats.py`) — M16 |
| Evidence file safety | Malware scan, EXIF stripping for public derivatives, original retained in C3/C5 | image processing in `weespas/services/image_processing.py` | M13 |

## 5. Retention and deletion

Provisional, subject to counsel review:

| Data | Retention | On deletion request |
|---|---|---|
| Account and contact (C2) | While account active + 12 months | Delete or anonymise. Existing workflow: `weespas/models/deletion_request.py` |
| Owner-submitted attributes | While asset exists | Personal attributes removed. Non-personal physical facts (e.g. height) may be retained as anonymous assertions if consent allowed it |
| Inspection evidence (C5) | 7 years after inspection (provisional; professional-record norms NOT VERIFIED) | Not deletable unilaterally by the owner where a professional or institutional record-keeping duty applies; access is restricted instead |
| Audit logs | 7 years (provisional) | Not deletable; subject IDs pseudonymised after account deletion |
| Field photos containing third parties | Minimise; blur faces and plates in derivatives | — |

Deletion must propagate to object storage, tile caches and analytical snapshots within 30 days
(provisional). Published GeoParquet generations that contain C2+ fields are prohibited by design:
public releases are C0/C1 only.

## 6. Professional governance and evidence states

### 6.1 Credential verification (absent today)

Today the `professional` role is admin-granted with no credential evidence
(`weespas/routers/admin.py:155`; `models/role_application.py:33-34`). M13 must add:

- a credential record: body (e.g. Engineers Board of Kenya, NOT VERIFIED as an API source;
  DS-PRO-005), registration number, verification method, verified_by, verified_at, expiry;
- periodic re-verification;
- automatic suspension of `professionally_verified` issuance when a credential lapses.

### 6.2 Evidence states

```
submitted → under_review → professionally_verified
                        ↘ rejected
professionally_verified → contested → under_review (re-review) → professionally_verified | rejected
any → superseded (by a newer verified record; history retained)
```

| State | Meaning | Displayed as |
|---|---|---|
| `submitted` | Received, unchecked | "Submitted — not verified" |
| `under_review` | Assigned reviewer working | "Under review" |
| `professionally_verified` | A credential-verified professional attests to the observation within stated scope | "Verified by <profession>, <date>, scope: …" |
| `contested` | Owner / professional / authority dispute lodged with reason | "Contested" + both positions |
| `rejected` | Not accepted, reason recorded | Hidden publicly; retained for audit |
| `superseded` | Newer record exists | In history only |

Evidence ownership and attribution:

- The submitter is the **author**.
- The asset owner controls **access** to C3 material.
- Institutional records follow the agreement.
- Attribution is never removed. Corrections are new assertions; they do not overwrite old ones
  ([04 §5](04-spatial-asset-data-model.md#5-attribute-model)).

### 6.3 What indicators must never claim

| Never represent as | Because |
|---|---|
| Structural-safety certification | Only a qualified professional under the applicable legal framework can certify. Satellite and model outputs are screening indicators. |
| Evacuation order | Issued only by competent authorities |
| Demolition determination | Legal process (county / national authority) |
| "Safe" from absence of data or flags | Existing invariant: absence of a flag never lowers risk (`README.md`, `postprocess.py:255-277`); coverage states in [02 §4.4](02-target-architecture.md#44-coverage-model) |

**InSAR rule:** InSAR measures line-of-sight ground or structure motion with stated uncertainty. It
is **never** proof, by itself, that a building is structurally safe or unsafe. The existing README
framing already says so ("screening/triage tool… not a predictive collapse model",
`InSAR-Final-main/README.md`), and the twin preserves that framing.

**Copy requirement:** UI copy for any risk indicator includes:

- the method;
- the observation date range;
- the coverage state;
- the statement "screening indicator — not a safety certification".

Authority determinations (the existing `AUTH_UNSAFE`) are stored and displayed as **authority
records**, distinct from engineering evidence and from satellite indicators.

## 7. Disputes and corrections

- Anyone with standing (the owner, an assigned professional or an institution) can contest a
  record, with a reason and optional evidence.
- A contested record stays visible as contested. It is not silently removed.
- Resolution is logged with the decision maker and the basis.
- A provisional SLA of 30 days for first response is a product decision (Q-06).
- The anti-corruption constraint on clearing flags is preserved and generalised: a `CLEARED`-type
  record can never suppress an active, gated movement signal (`postprocess.py:255-277`).
