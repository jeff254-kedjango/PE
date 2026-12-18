# The two data pathways — development and production ("the two-tap rule")

> **Status: Owner direction of 2026-12-17, recorded and applied as binding engineering design.** The Project Owner
> gave the direction in the assignment of that date; the rule below is how the lead engineer implements it. It is
> recorded in the owner-decision register
> ([Update — 2026-12-17](../insar-city-digital-twin/m5-2/owner-decision-register.md#update--2026-12-17-two-data-pathways-m13m23-integration-open-decision-records))
> as an **Owner direction** — no signature, signed Owner decision (`pe_auth` `owner_decision`) or key exists for it,
> and none is implied.
>
> This file is the one place the rule is stated. Milestone documents, the roadmap
> ([roadmap-m13-m23.md](roadmap-m13-m23.md)) and the acceptance records point here and do not restate it.
> Live status of the capabilities that use it is in
> [`milestones/STATUS.md`](../insar-city-digital-twin/milestones/STATUS.md), never here.

## 1. Purpose

The project builds the **complete software-engineering side first, on synthetic development data, and then goes to
the ground for real data**. There are two pathways — synthetic / development and real / production — and moving from
one to the other is, in the Owner's words, "like switching a tap from hot to cold": the same code and the same user
interface, pointed at different data.

The direction corrects earlier engineering rounds, which stopped seeding and building-linked features because no
"real building identity" exists anywhere this project can reach. The building maps **are** available: 4,563,860
genuine M4 candidate footprints in the M6 tiles. Therefore:

- **Missing real-world data, real identities, real customers or real approvals is never a reason to stop a
  development capability.** Build it and run it on the development pathway, labelled as development data.
- The Owner is not asked for real identities in order to continue development.
- The production pathway stays strict. Nothing synthetic is ever presented as genuine.

## 2. The tap is the existing environment setting

There is **no new "mode" authority**. The tap is each service's existing environment setting:

| Service | Setting | Production tap | Development tap |
|---|---|---|---|
| Commerce | `COMMERCE_ENV` | `production` | `development` / `test` |
| Twin | `TWIN_ENV` (required by the API; unset refuses to start) | `production` | `development` |
| Weespas | `APP_ENV` | `production` | `development` / `test` |

**One further setting, not a tap.** Weespas reaches the Twin's identity authority through `TWIN_API_URL`. Left
empty, every building-linked answer is withheld (`twin-not-configured`, fail closed) on either tap — discovery
building markers and the owner's condition / BIM area included. It must be set in every environment that is meant
to show building-linked features; the files under `deploy/` do not carry it yet (an operator step, 2026-12-17).

Switching taps means pointing the environment at real data and setting production. A flag, a request parameter or a
frontend toggle never switches the tap, and no second, parallel setting may be introduced that could disagree with
these.

## 3. What the development tap allows

**Development building identities.** A development identity is a `wsp_id` issued by the **Twin's own identity
authority**, in a development database, for a **genuine M4 candidate footprint** read from the M6 tiles. It is
recorded with a **non-real** evidence / origin class (the Twin's existing simulated / synthetic origin and its
limitation text) — never as a real-data admission. It is not a second identity authority and adds no schema:
[`twin/identity/development.py`](../../twin/identity/development.py) orchestrates the existing acquisition → M4
pipeline → evidence import → registration → admission path under a development policy, and keeps the original M4
`candidate_id` as provenance, never as the identity.

**Workflow-linked seeded shops.** Seeded shops are linked to those identities through the **real reference
workflow** — the `pe-identity-reference-result/1` round trip: export → Twin resolve → apply. No link is written
directly; the seeder ([`dev/seed/`](../../dev/seed), record: [development-seed.md](../commerce/development-seed.md))
goes through the same operations a real shop does.

**Everything building-linked works.** On development identities, discovery, building markers, multi-shop building
popups and the M11 / M12 building features all work, so that the complete journey — backend, API, permissions,
frontend, user action, observable result — can be built and tested before real-data identities exist.

**Simulation of later products.** The same pathway carries the simulation stages of the later milestones: synthetic
businesses, participants and simulated funds for WeesStock Funding (M20), synthetic fleets and location feeds for
Mobility (M21 / M22), fake provider adapters for agents and connectors (M23). See each milestone's "development tap"
paragraph in the [roadmap](roadmap-m13-m23.md).

## 4. Labelling

- Every surface that shows development data labels it **"Development data"** — every card, marker, popup, panel and
  profile, not only a banner.
- **Synthetic provenance survives every service boundary**: Commerce `synthetic_provenance`, the Twin origin class
  and limitation text, the Weespas flags. A response that crosses Commerce → Weespas → frontend keeps the mark at
  each hop; an allowlist that drops it is a defect.
- Synthetic accounts, shops, products, orders, reviews and simulated sales stay durably identifiable in storage, not
  only in the interface.

## 5. What the production tap refuses — server-side

- Only **genuine, active, admitted, real-data identities with an allowlisted origin** are eligible for
  building-linked presentation.
- Development / simulated identities, development placements and synthetic shops, products, orders, reviews and
  sales are **refused or excluded by the server, regardless of flags**. A hidden button is not a control.
- Development tooling refuses to run: the development identity pathway requires `TWIN_ENV=development` **and** a
  database that carries the development marker and holds no real-data identity evidence; the seeder runs against
  disposable / development environments only.

## 6. What never happens on either tap

- Fabricating footprints, roads, boundaries or addresses.
- Presenting a `candidate_id` as a `wsp_id`.
- Writing development data into a production database.
- Creating Project-Owner decisions, keys or approvals.
- Making synthetic sales look like real payments — they stay in `dev_simulated_sales` and create no payment,
  financial record, receipt, settlement, commission, eTIMS submission or WeesStock revenue record.
- Counting synthetic activity in genuine ratings.
- Real external calls from development or test runs (SMS, WhatsApp, push, email, voice / TURN provider, payment
  rail, eTIMS, scanner service, model provider, telematics provider): fake adapters only.

## 7. How a capability moves from development evidence to real-data evidence

The two kinds of evidence are kept apart in every record and are never merged into one "PASS".

| Step | What it shows | What it does not show |
|---|---|---|
| 1. Built and exercised on the development tap (synthetic data, disposable databases, fake adapters) | The software works end to end for its intended user: backend, API, permissions, frontend, journey test | Anything about real-world accuracy, real customers, real money or legal clearance |
| 2. Engineering verification recorded | Commands, exit codes, counts, evidence paths; statuses PASS / FAIL / NOT RUN / BLOCKED / NOT VERIFIED / PASS WITH LIMITATIONS / NEEDS OWNER DECISION; labelled **development evidence** | Fixture identities are never "genuine linked-shop" evidence; component / mocked tests are never "browser" or "integration" evidence |
| 3. Real data or real participants become available (ground data, admitted identities, authorised pilot participants, regulatory clearance) | The same code runs on the production tap against real inputs | — |
| 4. Real-data evidence recorded separately | The capability's real-world criteria (accuracy, quality, performance on reference hardware, operating measures) | — |
| 5. Owner acceptance / activation | The Owner's decision; for controlled features the platform feature state moves (OFF → SIMULATION → PILOT → LIVE, [roadmap M18](roadmap-m13-m23.md#m18)) | Engineering never records this on the Owner's behalf |

Engineering verification, real-world validation, regulatory clearance and Owner acceptance are four separate
states. A capability can be complete on step 2 and remain **DATA-BLOCKED** or **NEEDS OWNER DECISION** on steps 3 – 5
without the development work stopping or being reported as failed.

## 8. Relation to the platform feature states (planned, M18)

The two taps select **which data** an environment holds. The feature states planned for the Platform Administration
control plane in M18 (OFF / SIMULATION / PILOT / LIVE / SUSPENDED) select **which services may operate** in an
environment and are refused by the backend when disabled. They are complementary and neither replaces the other:
SIMULATION runs on the development tap; PILOT and LIVE exist only on the production tap and only after the Owner's
activation; a state can never make synthetic data eligible on the production tap.
