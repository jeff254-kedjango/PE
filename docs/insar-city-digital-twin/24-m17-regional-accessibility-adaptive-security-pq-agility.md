# 24 — M17: Regional language accessibility, adaptive AI-era cybersecurity and post-quantum cryptographic agility

> Status: **DEFINED — NOT STARTED.** Owner-directed addition to the roadmap (Project Owner's assignment of
> 2026-12-15). M17 is the **final** milestone: it follows M16. Milestones M2 – M16 keep their numbers, objectives,
> order and acceptance criteria ([07 §2](07-milestone-dependencies-and-risk-register.md#2-milestone-mapping)); nothing
> of M17 is moved into M10 or any other milestone.
> This document is the milestone's **definition**: objectives, workstreams, work packages, dependencies, risk
> controls, phased delivery and acceptance criteria. It is a plan, not an implementation record. **No M17 feature is
> built by the assignment that created this document**, and nothing here is evidence that one works.
> "Starting evidence" sections state what the repository contains on 2026-12-15 (`main` at `10b4fa9` plus the
> uncommitted M9 / M10 work), found by reading the code — they are an inventory's first lines, not the inventory.
>
> **Note 2026-12-17 — position wording and relation to M18 (documentation only; nothing of M17 is changed).**
> At the Owner's instruction of 2026-12-17 the programme is extended by M18 – M23
> ([product roadmap](../product/roadmap-m13-m23.md)). Where this document says M17 is "the **final** milestone", read
> **"the final milestone of the original M1 – M17 programme"**: M17 still follows M16, and M18 – M23 follow. No M17
> workstream, work package, dependency or acceptance criterion (AC-17A … AC-17D) is altered, and nothing of M18 – M23
> is moved into M17. See [§12](#12-relation-to-m18--m23-added-2026-12-17).

## 0. How to read this document

Three kinds of statement are kept apart, as in [15 §0.1](15-commerce-development-plan-m7-m13.md#01-three-kinds-of-statement--kept-apart-throughout):

- **(D) Owner-directed** — stated by the Project Owner in the assignment of 2026-12-15. Not re-decided here.
- **(E) Engineering proposal** — how engineering proposes to meet a directed requirement. Open to review.
- **(O) Open** — needs an Owner decision, external advice or a prerequisite before the work it gates. Listed in §8.

Acceptance criteria use only PASS / FAIL / BLOCKED / NOT RUN / NOT VERIFIED / PASS WITH LIMITATIONS, and are judged
on evidence of a named kind (real data, disposable database, mocked frontend, synthetic fixture, independent review).

## 1. Objective and position in the roadmap

**Objective (D).** Make PE accessible to East African language communities as a core platform capability; give users
an informed, explicit choice about device location; make the platform adaptive and compartmentalised against
increasingly capable automated and AI-assisted attackers; and make its cryptography replaceable through controlled,
versioned interfaces so that standardised post-quantum algorithms can be adopted without architectural reconstruction.

**Position (D).** After M16 ("Complete UX, Production Hardening and County-Wide Release"). M17 depends on M16 because
its acceptance is measured on the released platform: the complete user-facing surface (every screen that M7 – M16
add must exist before it can be translated and reviewed), the production deployment and gateway (TLS termination,
service identities, monitoring) and the security review / penetration test of M16.

**What M17 is not (D).** It does not claim immunity from AI attacks. It is not a quantum communications network. It
does not replace existing authentication merely because a post-quantum library exists. It introduces no experimental
or unverified cryptography into production. It does not force a language or a location on anybody.

**Four workstreams (D):**

| | Workstream | Section |
|---|---|---|
| A | Regional multilingual accessibility | §2 |
| B | Location awareness and informed privacy consent | §3 |
| C | AI-era cybersecurity, adaptive security and compartmentalisation | §4 |
| D | Post-quantum cryptographic agility | §5 |

## 2. Workstream A — Regional multilingual accessibility

### 2.1 Requirements (D)

**The initial five language / country combinations:**

| Country flag | Display code | Language (as displayed) | Locale |
|---|---|---|---|
| 🇰🇪 Kenya | ENG-KE | English | `en-KE` |
| 🇹🇿 Tanzania | SWA-TZ | Kiswahili | `sw-TZ` |
| 🇨🇩 DRC | FR-CD | Français | `fr-CD` |
| 🇸🇴 Somalia | SOM-SO | Soomaali | `so-SO` |
| 🇪🇹 Ethiopia | AMH-ET | Amharic — አማርኛ | `am-ET` |

- The Ethiopian choice is **Amharic**. It is never displayed as a generic "Ethiopian" language and never confused
  with the ethnic term Amhara.
- A flag identifies the selected **locale combination**. It must not imply that the language is spoken only in that
  country.
- **The LAN selector.** A clearly visible **LAN** language selector next to the existing Weespas logo: presents all
  five choices with the correct flag, display code and language name; easy to find and understand; works on mobile,
  tablet and desktop; usable by keyboard and assistive technology; preserves the existing logo artwork, size and the
  approved navigation layout; lets a person choose a language **before** registration or sign-in; remembers the
  choice appropriately; lets the person change it at any time. Nationality, IP address and GPS location are **never**
  used to force a language.
- **The whole product, not the landing page.** *Weespas:* registration and sign-in; OTP and security notifications;
  property search and discovery; advert cards and details; rental and purchase information; seller and buyer
  interactions; customer care; accounts and dashboards; receipts and notifications; privacy and consent; permission
  and security explanations. *Commerce:* shop administration; catalogue; orders; receipts; staff and governance
  interfaces; customer-facing financial information. *Twin and InSAR:* building inspection; map controls; coverage
  indicators; measurements and explanatory information; quality, provenance and validation warnings. *Mobility:*
  user-facing interfaces, where available. A user must not meet an important transactional, privacy or security
  screen that unexpectedly reverts to English.
- **Architecture.** A central internationalisation architecture with reusable translation catalogues; locale-aware
  dates, numbers, currency and measurements; pluralisation; correct Amharic (Ethiopic) script rendering; Somali and
  Kiswahili characters; responsive text layout; accessible language controls.
- **User-generated content.** Original advert and property descriptions are preserved. Where a translation is
  provided: the original is retained; the translated version is identified as a translation; the original can be
  viewed; the original listing record is never silently changed; translation provenance is kept.
- **Review.** Financial, legal, contractual, privacy and security text requires **human-reviewed** translation. An
  unreviewed machine translation is never presented as an authoritative legal or financial instruction.
- **Expansion.** The architecture must accommodate Kirundi, Afaan Oromo and Lingala without substantial redesign;
  they are not part of the initial release.

### 2.2 Starting evidence (2026-12-15)

- Neither frontend has an internationalisation layer: no translation library or catalogue in `weespas-frontend` or
  `InSAR-Final-main/frontend`; both `index.html` files declare `lang="en"`; user-visible strings are literals in the
  components. 16 Weespas frontend source files format numbers or dates with `Intl` / `toLocaleString`, with the
  locale written at each call (`en-KE` or `'en'`).
- Server-generated text (OTP and security messages, notification titles and bodies, receipt text, API error
  messages) is English literals in the Python services.
- Listings store one description; there is no translation record, provenance or "view original".
- Receipts and notifications for Commerce shop orders are being introduced by WP-C10 (M10); their templates are
  therefore new text that M17 must cover.

### 2.3 Work packages (E)

| WP | Content | Depends on |
|---|---|---|
| A1 | Internationalisation foundation: one message-catalogue format and loader shared by the frontends; locale negotiation that reads only the person's explicit choice (stored preference → account preference → the default `en-KE`); locale-aware formatting helpers replacing the per-call locales; pluralisation rules for the five locales; font and script support for Ethiopic; a lint / test that fails on a new hard-coded user-visible string | — |
| A2 | The LAN selector beside the Weespas logo, with the five choices; persistence before sign-in (device) and after (account preference); `lang` / `dir` on the document; accessible name, keyboard operation, focus order | A1 |
| A3 | Message extraction for Weespas, Commerce (seller console and customer), Twin / InSAR and Mobility interfaces; catalogue keys with context notes for translators | A1 |
| A4 | Server-side localisation: OTP and security messages, notification and receipt templates, API error messages surfaced to users; the recipient's stored preference decides the language of a message sent while they are offline | A1; WP-C10 templates |
| A5 | Translation and **human review** workflow: catalogue status per message (source / machine draft / human-reviewed), reviewer identity and date, a release gate that refuses a build in which a message of a protected class (financial, legal, contractual, privacy, security) is not human-reviewed in every shipped locale | A3, A4; reviewers (O) |
| A6 | Translated user-generated content: a translation record beside the original (source language, target locale, method, reviewer if any, timestamps), "Translated — view original" in the interface; the original row is never modified | A1; (O) whether and how listing translation is offered |
| A7 | Layout and accessibility verification on mobile, tablet and desktop for every locale (text expansion, Ethiopic line height, truncation), by browser journeys | A2 – A4 |
| A8 | Expansion proof: adding a sixth locale (a pseudo-locale in tests) needs catalogues only — no code change | A1 |

### 2.4 Acceptance criteria (E — proposed; thresholds are the Owner's to confirm)

- **AC-17A-1** The LAN selector is present beside the logo on mobile, tablet and desktop, lists exactly the five
  rows of §2.1 with flag, display code and language name, is operable by keyboard and screen reader, and the logo's
  artwork, size and the navigation layout are pixel-unchanged outside the selector (visual regression).
- **AC-17A-2** A language can be chosen before sign-in; the choice survives reload and sign-in; it can be changed
  at any time; no code path derives the language from IP address, device location or nationality (test + code scan).
- **AC-17A-3** For each of the five locales, every screen in the inventory of §2.1 renders with **0** untranslated
  catalogue keys and **0** hard-coded user-visible strings (automated scan of the built application and browser
  journeys). No transactional, privacy or security screen falls back to English.
- **AC-17A-4** 100% of messages classed financial, legal, contractual, privacy or security carry a human-review
  record (reviewer, date) in every shipped locale; the release gate fails otherwise.
- **AC-17A-5** Dates, numbers, currency, measurements and plurals are correct per locale on a fixed test table;
  Ethiopic text renders without missing glyphs on the reference clients (05 §1.1).
- **AC-17A-6** A translated listing shows that it is a translation and offers the original; the stored original is
  byte-identical before and after; the translation's provenance is recorded.
- **AC-17A-7** A message sent to an offline recipient (OTP, security notice, receipt notification) uses the
  recipient's stored language.
- **AC-17A-8** A sixth (test) locale is added with catalogue files only.

## 3. Workstream B — Location awareness and informed privacy consent

### 3.1 Requirements (D)

An explanatory location-awareness popup in Weespas explains how location improves nearby property, shop and service
discovery. The Owner's intended message: *"Weespas relies on your location data for greater accuracy. This does not
affect your VPN, and your data will not be shared with anyone you have not authorised us to share it with."* The
implemented wording must be **technically accurate**:

- **VPN behaviour.** A VPN can stay connected while the browser shares device geolocation. Explicit browser
  geolocation can reveal the device's actual location even when the connection is routed through a VPN. Weespas
  never claims that a VPN conceals coordinates the person explicitly grants; it never disables, bypasses, modifies or
  interferes with the VPN.
- **Notice (model wording, to be finalised against the real data flows and the Privacy Notice):**

  > **Improve your Weespas experience**
  >
  > Weespas can use your device location to provide more accurate nearby property, shop and service results.
  >
  > Your VPN connection remains on. Weespas will not disable or change it.
  >
  > However, when you allow device location, your browser shares your device's actual location with Weespas. A VPN
  > does not hide a location you explicitly choose to share.
  >
  > We will use your location only for the purposes explained in our Privacy Notice. It will not be shared with
  > other users or unauthorised third parties.

  The final notice reflects the actual data flows, processors, storage, privacy terms and disclosures; it makes no
  promise the implementation cannot substantiate; it is shown in the person's chosen language (Workstream A).
- **Explicit choice.** **Allow location**, **Not now**, **Choose location manually**, **Privacy Notice**, and a way
  to change or revoke the permission later. Precise device location is **not** requested automatically on page load:
  the browser geolocation API is called only after the person explicitly chooses the location action. Declining never
  blocks ordinary access. Manual city, town or area selection is available.
- **Data protection.** Investigate and document device location APIs, IP-derived location, frontend coordinates,
  backend APIs, database storage, logs and analytics, maps and geocoding providers, external processors, retention
  and deletion, authorisation and auditing. Apply data minimisation; use coarse location when precise coordinates
  are unnecessary; never expose precise coordinates through ordinary logs or analytics; never share location with
  another user or third party without the required authority, the person's choice or a disclosed lawful
  service-processing arrangement.

### 3.2 Starting evidence (2026-12-15) — to be confirmed by the M17 investigation

- `weespas-frontend/src/App.tsx` reads device location **on load, without a prompt, when the browser permission was
  already granted**, and sends the coordinates at full precision to `POST /api/v1/sessions/geo` "for analytics";
  `weespas/routers/sessions.py` stores them on the session row (`geo_lat`, `geo_lng`, `geo_source = "browser"`). A
  GeoIP lookup (`weespas/services/geoip_service.py`) is the fallback. This is the principal behaviour M17-B changes.
- The search "use my location" action rounds coordinates to 4 decimal places (about 11 m) before filtering.
- `useShopHeartbeat` (Commerce shop viewing) acquires device location once per mount; `useGeolocation` is a general
  hook. Reverse geocoding exists in Commerce (`services/reverse_geocode.py`).
- No popup explains location use; no manual-area alternative is offered at that point; no in-product control revokes
  a location choice (only the browser's own setting).
- Related open decisions already recorded: OD-24 (retention), OD-25 (contact / disclosure), the platform privacy
  policy ([`docs/privacy/`](../privacy/README.md), OD-22).

### 3.3 Work packages (E)

| WP | Content | Depends on |
|---|---|---|
| B1 | Location data-flow inventory (every source, hop, store, log, processor, retention) — the document the notice is written from; added to the privacy traceability record | — |
| B2 | Consent state: an explicit, revocable, purpose-bound location choice (allow / not now / manual), stored per device before sign-in and per account after; no geolocation API call without it; the on-load silent read removed | B1 |
| B3 | The popup, the manual city / town / area selector and the "change or revoke" control, in every shipped locale | A1 – A4, B2 |
| B4 | Minimisation: coarse location by default for discovery (precision per purpose, decided from B1); precise coordinates only where a purpose needs them; coordinates kept out of logs and analytics; retention and deletion per the schedule | B1; OD-24 |
| B5 | Server enforcement and audit: endpoints accept location only under a recorded choice; sharing with another user or a third party only under authority; tests | B2, B4 |
| B6 | Privacy Notice alignment (text, processors, lawful basis) with counsel | B1; (O) |

### 3.4 Acceptance criteria (E)

- **AC-17B-1** On first load and on every later load, **0** calls to the browser geolocation API occur before the
  person chooses "Allow location" (browser journey with an instrumented API, permission pre-granted and not).
- **AC-17B-2** "Not now" and "Choose location manually" leave every ordinary Weespas journey usable (journey suite);
  manual selection yields nearby results without device coordinates.
- **AC-17B-3** The notice states that the VPN stays on, that Weespas does not change it, and that a VPN does not hide
  an explicitly shared location; it appears in each shipped locale with human-reviewed text (AC-17A-4).
- **AC-17B-4** Every statement of the notice maps to a row of the data-flow inventory (traceability table reviewed
  by counsel); no statement lacks one.
- **AC-17B-5** Precise coordinates appear in **0** application log lines and analytics events (scan of a journey's
  logs and events); stored precision per purpose equals the documented precision.
- **AC-17B-6** A revoked choice stops collection on the next action, and the stored location is deleted or retained
  exactly as the retention schedule states (test).
- **AC-17B-7** No API response delivers a person's location to another user or a third party without a recorded
  authority (access tests over the route inventory).

## 4. Workstream C — AI-era cybersecurity, adaptive security and compartmentalisation

### 4.1 Requirements (D)

**Threat model to examine:** automated credential attacks; AI-assisted credential stuffing; account enumeration;
session theft and replay; automated API probing; vulnerability discovery and exploitation; cross-tenant data
extraction; malicious property documents and media; supply-chain compromise; service-credential theft; insider
misuse; AI-assisted fraud; prompt injection and malicious retrieved content where AI functionality exists;
unauthorised AI tool calls; AI-generated instructions attempting to bypass permissions.

**Compartmentalisation** across Weespas, Commerce, Twin, InSAR, Mobility, background workers, databases, property
documents and media, payment and financial operations, and administrative services — implement or strengthen:
independent service identities; least-privilege permissions; purpose-restricted authority keys; explicit service
trust relationships; tenant-specific authorisation; short-lived credentials where appropriate; key revocation and
rotation; database-enforced isolation; network and application segmentation; auditable access; fail-closed
behaviour. **Governing principle: compromise of one account, tenant, service or cryptographic key must not
automatically compromise the entire PE platform.** No universal PE credential that bypasses service boundaries. The
distinction between `wsp_id`, `business_id` and `shop_id` is preserved.

**Adaptive security:** proportionate, risk-based responses — request-rate reduction, additional verification,
step-up authentication, session revocation, credential replacement, temporary restriction, service isolation,
enhanced monitoring, incident escalation — with measurable triggers and permitted responses, without unnecessarily
burdening normal users, and resistant to an attacker deliberately triggering escalation to lock legitimate users
out. Critical authority changes and financial operations keep deterministic controls and human approval.

**Containment and recovery:** an auditable incident-response architecture — detection; investigation; risk
classification; credential and session revocation; isolation of affected components; preservation of forensic
evidence; safe key rotation; recovery and re-verification; post-incident analysis. A compromised component is
isolated rather than taking the platform offline where that is safe. Recovery never rewrites or destroys business,
property, financial or analytical records.

**AI-specific protections:** wherever PE uses AI, model outputs and retrieved content are untrusted unless
independently verified. Protect against prompt injection, cross-tenant retrieval leakage, sensitive information in
prompts, unauthorised tool use, malicious uploaded content, model-generated instructions to bypass security,
credential exposure and unverified model-generated decisions. AI never independently grants privileges, changes
authority relationships, bypasses database controls or approves financial transactions; automated systems may
identify risks and recommend responses, while enforcement stays with deterministic policies and approved authority.

### 4.2 Starting evidence (2026-12-15) — what M17-C builds on

- Separate database role models per service with owner / migrator / runtime / purpose roles and audits
  (`ops/db/privileges.py`); forced row-level security for Commerce tenants and Twin restricted data; append-only
  guard triggers on audit, ledger and history tables; fail-closed start-up readiness checks.
- Purpose-bound database identity assertions with separate issuers, audiences, purposes, presenters and key ids
  (`ops/db/assertions.py`, [`docs/production-readiness/DATABASE_IDENTITY_ASSERTIONS.md`](../production-readiness/DATABASE_IDENTITY_ASSERTIONS.md)); key
  registration and revocation commands.
- A Weespas session authority introspected on every protected request by Commerce, InSAR and the Twin API, each with
  its own service secret and audience; session revocation effective within one request.
- OTP and login rate limits in Redis; route-level rate limits; request-id propagation; security gates in CI
  (secrets, dependency vulnerabilities, static analysis, configuration pins).
- Known gaps recorded elsewhere and inherited by M17-C: no general cross-service audit log (06 §2; 01 §2.4); no
  central detection or risk scoring; no step-up authentication; incident response is a document, not a mechanism;
  the Mobility token has no revocation path (OD-15); the dedicated Weespas worker database identity is prepared but
  awaits the Owner's set-up step.
- **AI functionality:** none of the PE services calls a language model today (no model SDK in the service
  requirements). The AI-specific protections of §4.1 are therefore requirements on any AI feature **before** it is
  introduced, and the M17-C threat model must re-check this at its start.

### 4.3 Work packages (E)

| WP | Content | Depends on |
|---|---|---|
| C1 | The platform threat model for the §4.1 list (assets, trust boundaries, attacker capabilities, abuse cases), with a control and a test for each abuse case; refreshed against the M16 security review | M16 security review |
| C2 | Compartment map: every service identity, credential, key and trust edge, with its blast radius; closing of each edge found wider than its purpose; short-lived credentials where a long-lived secret is used today (service secrets → rotatable, time-bounded) | C1; OD-13, OD-15 |
| C3 | Key and credential lifecycle: rotation and revocation procedures exercised as drills for every key class (token signing, assertion, service secrets, database credentials), without downtime of unrelated services | C2; Workstream D (D2) |
| C4 | General audit and detection: an append-only, cross-service security event record and deterministic detection rules (credential stuffing, enumeration, replay, probing, cross-tenant attempts, anomalous service-credential use) | C1; 06 audit requirement |
| C5 | Adaptive responses: a policy table mapping measured triggers to permitted responses (rate reduction → additional verification → step-up → session revocation → restriction → isolation → escalation), with lock-out resistance (responses bound to the attacking origin / session, not only to the victim account; a recovery path the attacker cannot block) | C4; (O) thresholds |
| C6 | Containment and recovery: runbooks implemented as audited operations — revoke, isolate, preserve evidence, rotate, recover, re-verify — each rehearsed on a disposable environment; isolation of one service leaves the others serving | C2 – C4 |
| C7 | Content safety for documents and media: scanning and quarantine of uploads before any processing or display (shared with the WP-C12 / M13 attachment quarantine) | M12, M13 |
| C8 | AI guardrail standard: the rules any AI feature must meet before release (untrusted-output handling, tenant-scoped retrieval, no secrets in prompts, tool allow-lists bound to the caller's own permissions, no authority or financial effect without deterministic approval), with a conformance test suite | C1; exists only if AI is introduced |
| C9 | Independent verification: external security assessment of the compartment boundaries and the adaptive controls | C1 – C8; (O) assessor |

### 4.4 Acceptance criteria (E)

- **AC-17C-1** For each service credential and key in the compartment map, a test using **only** that credential
  reaches nothing outside its recorded purpose (database, API and storage); no credential exists that passes every
  service boundary (inventory + tests).
- **AC-17C-2** Simulated compromise of one tenant account, one service identity and one signing key each yields
  **0** records of another tenant or service beyond the compromised compartment (disposable environment).
- **AC-17C-3** Every key class is rotated and revoked in a drill with no failed request in unrelated services and
  with the revoked key refused within the documented bound.
- **AC-17C-4** Each abuse case of the threat model has a detection or prevention control and a passing test; the
  detection rules fire on the scripted attacks and stay below an agreed false-positive rate on recorded normal
  traffic (rate: O).
- **AC-17C-5** Adaptive responses are proportionate and lock-out resistant: an attacker driving failures against a
  victim account cannot deny the legitimate owner access through the documented recovery path (test); authority
  changes and financial operations are never performed or approved by an automated response (code and test).
- **AC-17C-6** Isolating any single service leaves every independent journey of the other services passing;
  recovery restores service with all append-only and financial records byte-identical (drill).
- **AC-17C-7** If an AI feature exists: it passes the C8 conformance suite (prompt-injection corpus, cross-tenant
  retrieval, tool-call authorisation, no privileged effect). If none exists: recorded as NOT APPLICABLE with the
  evidence.
- **AC-17C-8** The independent assessment is closed with no open high-severity finding. No statement of immunity is
  made anywhere in the product or its documents.

## 5. Workstream D — Post-quantum cryptographic agility

### 5.1 Requirements (D)

**Inventory** the actual algorithms and implementations in: HTTPS and TLS; server certificates; API tokens and JWT;
signed authority assertions; inter-service credentials; digital signatures; sensitive-data encryption; password
hashing and key derivation; database and storage protection; backup encryption; software signing; key generation,
storage, rotation and revocation. Identify migration dependencies and which algorithms are vulnerable to relevant
future quantum attacks. Password hashing, symmetric encryption, key establishment and digital signatures are
distinct categories and are not treated as interchangeable.

**Agility architecture:** versioned algorithm identifiers; configurable cryptographic policies; controlled key
rotation; key revocation; compatibility and migration periods; secure transition between algorithm versions;
downgrade protection; separate encryption and signing keys; auditable key operations; defined recovery and
rollback. No single algorithm hard-coded throughout the services. Existing identity and trust requirements —
issuer, audience, expiry, purpose, session revocation — are preserved.

**Standards to evaluate:** ML-KEM (NIST FIPS 203) for key establishment; ML-DSA (NIST FIPS 204) for digital
signatures; SLH-DSA (NIST FIPS 205) for hash-based digital signatures; hybrid key establishment where the actual TLS
and software stack supports it; interoperability across OpenSSL, the Python cryptographic libraries, reverse
proxies, browsers, certificates, internal APIs and service-to-service authentication.

**Sequence (D):** (1) cryptographic inventory; (2) risk and migration assessment; (3) compatibility analysis; (4)
isolated ML-KEM hybrid key-establishment prototype; (5) isolated ML-DSA signature prototype; (6) algorithm and
key-versioning architecture; (7) certificate, JWT and token-size tests; (8) performance and interoperability tests;
(9) key lifecycle and revocation tests; (10) migration and rollback planning; (11) controlled implementation; (12)
independent security verification. No experimental or unverified cryptography in production. The aim is practical,
standardised post-quantum readiness.

### 5.2 Starting evidence (2026-12-15) — first lines of the inventory, to be completed by D1

| Use | What the repository shows today | Category | Quantum relevance (to be assessed in D2) |
|---|---|---|---|
| Edge TLS | gateway templates allow TLS 1.2 and 1.3 (`deploy/*.conf`); the build host has OpenSSL 3.0.2 | key establishment + signatures | classical (EC)DHE and certificate signatures: vulnerable to a cryptographically relevant quantum computer; recorded traffic is exposed to "harvest now, decrypt later" |
| Database links | TLS policy enforced by `ops/db/connection_security.py` (TLS ≥ 1.2, `verify-full` for remote hosts); SCRAM-SHA-256 passwords | key establishment; password authentication | TLS as above; SCRAM is hash-based |
| Access tokens | JWT, HS256 (shared secret) | symmetric MAC | not broken by known quantum attacks at this key size; key distribution is the weakness |
| Cross-service tokens (Commerce, InSAR telemetry, Twin) | JWT, RS256; a legacy HS256 acceptance switch exists for the telemetry path | digital signature (RSA) | vulnerable |
| Database identity assertions | RSA signatures verified inside PostgreSQL (`ops/db/assertions.py`, exponent 65537); key ids, issuers, audiences, purposes and presenters are versioned by `kid` | digital signature (RSA) | vulnerable; the `kid` / profile model is an agility foothold |
| Service-to-service secrets | static shared secrets compared in constant time | symmetric | not quantum-specific; lifecycle is the issue (C2) |
| Passwords | bcrypt | password hashing | not quantum-specific at current parameters |
| Integrity chains, receipts, evidence, manifests | SHA-256 hash chains and checksums | hashing | adequate; chain format carries no algorithm identifier today |
| Field / document encryption, backups, software signing | references to Fernet / AES exist; backup encryption and artefact signing are not established by this reading | symmetric encryption; signatures | to be inventoried |

Library state on the build host: Python `cryptography` 50.0.2, PyJWT 2.15.1, OpenSSL 3.0.2 — whether each exposes
ML-KEM / ML-DSA / SLH-DSA, and in which versions, is a D3 question to be answered from the libraries' own
documentation at that time, not assumed here.

### 5.3 Work packages (E)

| WP | Content | Depends on |
|---|---|---|
| D1 | The cryptographic inventory, generated where possible from code and configuration and reviewed by hand; one row per use with algorithm, parameters, library, key location, rotation and revocation path, owner | — |
| D2 | Risk and migration assessment per row: category, quantum exposure, data lifetime ("harvest now, decrypt later" for long-lived confidential data and recorded TLS), migration dependency, priority | D1 |
| D3 | Compatibility analysis: OpenSSL, Python libraries, reverse proxy, browsers, certificate ecosystem, PostgreSQL TLS, internal APIs — what supports ML-KEM hybrids, ML-DSA and SLH-DSA, in which versions, on the M16 deployment | D1; M16 deployment |
| D4 | Isolated prototype: hybrid ML-KEM key establishment for one TLS hop, outside production | D3 |
| D5 | Isolated prototype: ML-DSA signatures for one token / assertion class, outside production; SLH-DSA evaluated for long-lived signatures (evidence, software artefacts) | D3 |
| D6 | Algorithm- and key-versioning architecture: algorithm identifiers in every token, assertion, chain and envelope format; a policy that names the accepted algorithms per purpose and version; dual-acceptance migration windows; downgrade protection; separate signing and encryption keys; audited key operations | D2; C3 |
| D7 | Size and performance tests: certificate chains, JWT and assertion sizes against header and database limits; handshake and verification latency against 05 budgets; in-database verification cost for assertions | D4 – D6 |
| D8 | Key lifecycle and revocation tests under the new architecture; rollback rehearsal | D6; C3 |
| D9 | Migration and rollback plan per row of the inventory, then controlled implementation behind the policy of D6 | D2 – D8; (O) approval |
| D10 | Independent cryptographic review of the architecture and of anything proposed for production | D6 – D9; (O) reviewer |

### 5.4 Acceptance criteria (E)

- **AC-17D-1** The inventory covers 100% of the uses listed in §5.1; every row names algorithm, parameters,
  library, key location and lifecycle; a scan finds no cryptographic call absent from it.
- **AC-17D-2** Every row has a category, an assessed quantum exposure and a migration priority; the four categories
  (password hashing, symmetric encryption, key establishment, digital signatures) are assessed separately.
- **AC-17D-3** Every token, assertion, hash chain and encrypted envelope carries a versioned algorithm identifier;
  changing the accepted algorithm for one purpose is a policy change plus keys, with **0** code changes in the
  consuming services (demonstrated on one signature purpose and one key-establishment hop).
- **AC-17D-4** Downgrade protection: a credential or handshake using an algorithm outside the policy in force is
  refused, including during a migration window (tests); issuer, audience, expiry, purpose and session-revocation
  checks pass unchanged on the migrated path.
- **AC-17D-5** The ML-KEM hybrid and ML-DSA prototypes interoperate across the components of D3 that support them,
  with measured sizes and latencies reported against the budgets; anything unsupported is recorded, not worked around.
- **AC-17D-6** Rotation, revocation and rollback are exercised for a migrated purpose with no failed request outside
  the documented window.
- **AC-17D-7** Nothing post-quantum reaches production without the independent review of D10; no experimental or
  non-standardised algorithm is enabled in production (configuration test).

## 6. Dependencies

| M17 needs | From | Why |
|---|---|---|
| The complete, released user interface and deployment | M16 | translation, journeys, TLS and service-identity work are measured on it |
| Receipt and notification templates; customer financial text | M10 (WP-C10) | protected-class text for A4 / A5 |
| Shop-floor, chat and voice interfaces | M12 (WP-C12) | part of the Commerce surface of §2.1 |
| Attachment quarantine and evidence workflow | M12 / M13 | shared with C7 |
| The M16 security review and penetration test | M16 | input to C1; M17-C verifies beyond it |
| Privacy policy status, retention, disclosure decisions | OD-22, OD-24, OD-25 | the location notice cannot promise more than they settle |
| Token contract and Mobility revocation decisions | OD-13, OD-15 | compartment map and key lifecycle |
| Human translators / reviewers for the five languages; counsel for privacy text | external | AC-17A-4, AC-17B-4 |
| Independent security and cryptographic reviewers | external | AC-17C-8, AC-17D-7 |

Workstreams A and B are sequential only where B needs translated text (B3 after A1 – A4). C and D share the key
lifecycle (C3 with D6 / D8). No workstream of M17 blocks M10 – M16.

## 7. Phased delivery (E)

| Phase | Content | Exit |
|---|---|---|
| 17.0 Investigation | A: message inventory and catalogue design; B1 data-flow inventory; C1 threat model, C2 compartment map; D1 inventory, D2 assessment, D3 compatibility | four reviewed documents; the open decisions of §8 put to the Owner |
| 17.1 Foundations | A1, A2, A8; B2; C4 audit record; D6 architecture design | selector and consent state behind a flag; no user-visible translation claims yet |
| 17.2 Coverage | A3 – A7 for the five locales; B3 – B6; C3, C5 – C7; D4, D5, D7 prototypes off production | AC-17A and AC-17B evidence; drills; prototype reports |
| 17.3 Controlled migration | D8 – D9 for the purposes approved; C8 if AI exists | AC-17D-3 … 6 |
| 17.4 Independent verification and acceptance | C9, D10; Owner acceptance | AC-17C-8, AC-17D-7; the milestone's acceptance record |

## 8. Open decisions and external prerequisites (O)

None is made by this document. Each is entered in the owner-decision register ("Update — 2026-12-15").

| ID | Decision | Workstream | Needed by | Safe default meanwhile |
|---|---|---|---|---|
| OD-40 | Translation sourcing and the named human reviewers per language; who signs off protected-class text | A | start of 17.2 | no locale is shipped with unreviewed protected-class text |
| OD-41 | Whether listings and other user-generated content are translated at all, by whom (owner of the listing, platform, machine draft + review) and how provenance is shown | A | before A6 | originals only; no automatic translation shown as authoritative |
| OD-42 | Location: purposes, stored precision per purpose, retention, processors and the final notice wording (with counsel; relates to OD-22, OD-24) | B | before B3 | no device location without an explicit choice; coarse by default |
| OD-43 | Adaptive-security thresholds and the permitted automated responses per trigger; which responses always need a human | C | before C5 | detection and alerting only; no automated restriction beyond existing rate limits |
| OD-44 | The independent security assessor and the independent cryptographic reviewer; scope and timing | C, D | start of 17.4 | no acceptance of C or D without them |
| OD-45 | Which cryptographic purposes migrate first, the migration windows, and approval to enable any post-quantum algorithm in production | D | before D9 | prototypes stay outside production |

## 9. Risks

| ID | Risk | L | I | Mitigation |
|---|---|---|---|---|
| R-17-1 | Poor or unreviewed translation of financial, legal, privacy or security text misleads users | M | H | A5 release gate; human review; AC-17A-4 |
| R-17-2 | Flags read as political or national statements, or a language tied to one country | M | M | flag = locale combination only (D); display code and language name always shown; wording reviewed |
| R-17-3 | Text expansion or Ethiopic rendering breaks approved layouts | M | M | A7 visual regression on the reference clients |
| R-17-4 | The location notice promises more than the data flows deliver | M | H | notice written from B1; AC-17B-4; counsel |
| R-17-5 | Adaptive controls lock out legitimate users or are turned into a denial-of-service tool | M | H | C5 lock-out resistance; human approval for restrictions on authority and finance |
| R-17-6 | Compartmentalisation adds latency or operational burden beyond the 05 budgets | M | M | measure per control; short-lived credentials cached within their lifetime |
| R-17-7 | Post-quantum algorithms are unsupported or immature in parts of the stack (database TLS, in-database verification, browsers, certificate authorities) | H | M | D3 before any design commitment; hybrids only where supported; record, do not work around |
| R-17-8 | Larger keys, signatures and certificates exceed header, token or column limits or the latency budgets | M | M | D7 measurements before D9 |
| R-17-9 | "Quantum-safe" or "AI-proof" claims made in product text | L | H | no claim of immunity (D); wording review in A5 |
| R-17-10 | M17 work displaces M10 – M16 | M | H | M17 is after M16 (D); only this definition exists until then |

## 10. What this document does not change

M2 – M16 are unchanged in number, order, objective and acceptance. The Commerce workstream (ADR-0015, M7 – M13) is
unchanged. No code, schema, configuration, credential or user-visible text was changed for M17. The starting
evidence of §2.2, §3.2, §4.2 and §5.2 describes existing behaviour; the on-load location read of §3.2 is recorded
here for the M17-B investigation and is **not** altered by the assignment that defined M17.

## 11. Reconciliation — 2026-12-15 (published commit `e2b7e038`)

- **Base of this section:** `main` at `e2b7e038a0cc725afc9b583ec6e19679a10f7b8f` ("Advance M9, M10 and Commerce
  C9/C10 implementation"), the current published commit. The header of this document names `10b4fa9`; that was the
  base when the definition was written and is left as written. Sections 0 – 10 are not re-decided here.
- **Position, unchanged.** M17 remains a **documented future milestone after M16** — the final milestone. It is
  **DEFINED — NOT STARTED**: there is no M17 implementation, and nothing in this section is evidence that any M17
  feature works. No acceptance criterion of M17 has been approved by the Project Owner.

### 11.1 No M17 production code exists in the tree (checked)

Checked on 2026-12-15 by `grep -rIl` over the working tree at `e2b7e038` (excluding `docs/`, `.git`, `node_modules`,
`.ci-work`, build output):

| Search | Result |
|---|---|
| `M17`, `AC-17`, `OD-40` … `OD-45` | only `README.md` (roadmap rows pointing to this document) and SVG path data (`d="M17…"`) in three Weespas components — no M17 code |
| `ML-KEM` / `ML-DSA` / `SLH-DSA` / Kyber / Dilithium / SPHINCS+ / liboqs | no source, configuration or requirement file; two frontend `package-lock.json` files match a case-insensitive `oqs` only inside base64 integrity hashes (no `\boqs\b` match) |
| i18n libraries (`i18next`, `react-intl`, FormatJS, Lingui, gettext / `babel.support`, MessageFormat) | none |
| Locale literals `sw-TZ`, `fr-CD`, `so-SO`, `am-ET` | none |
| A LAN / language / locale selector component | none; both `index.html` files still declare `lang="en"` |
| A location-consent component or state | none; `weespas-frontend/src/App.tsx` still reads device location silently on load when the browser permission is already granted (§3.2 unchanged) |
| A language-model SDK in service requirements | none (§4.2 unchanged) |

### 11.2 Engineering concept versus approved acceptance criterion

Every proposed feature of §2 – §5 is an **engineering concept (E)** derived from an Owner-directed requirement (D).
**Every AC-17x-n of §2.4, §3.4, §4.4 and §5.4 is a proposed criterion, not an approved one**: the thresholds, scope
and evidence kinds are the Owner's to confirm (§8). Until that confirmation none of them can be used to accept M17.

| Workstream | Directed requirement (D) — what is fixed | Engineering concept (E) — open to review | Acceptance criterion status |
|---|---|---|---|
| A — regional multilingual accessibility | five initial locale combinations: **Kenyan English** (`en-KE`), **Tanzanian Kiswahili** (`sw-TZ`), **DRC French** (`fr-CD`), **Somali** (`so-SO`), **Ethiopian Amharic** (`am-ET`, never "Ethiopian", never "Amhara"); LAN selector beside the Weespas logo; language chosen before sign-in, never forced from nationality, IP or GPS; whole product covered; human review of financial, legal, contractual, privacy and security text; originals of user content preserved | A1 – A8: shared catalogue format, negotiation order (stored → account → `en-KE`), pluralisation and Ethiopic font support, server-side templates, review-status release gate, translation records beside originals, pseudo-locale expansion proof | AC-17A-1 … 8 **proposed**; translator / reviewer sourcing (OD-40) and listing translation (OD-41) open |
| B — location awareness and informed consent | **no location request on page load**; explicit, **purpose-bound** consent (Allow / Not now / Choose manually / Privacy Notice / change or revoke); a **manual city / town / area alternative**; **no lock-out for declining**; technically accurate VPN wording; minimisation | B1 – B6: data-flow inventory, consent state per device and per account, removal of the silent on-load read, coarse-by-default precision, server enforcement, counsel alignment | AC-17B-1 … 7 **proposed**; purposes, precision, retention and final wording (OD-42) open |
| C — AI-era cybersecurity and compartmentalisation | least privilege; tenant and service separation (`wsp_id`, `business_id`, `shop_id` kept distinct; no universal credential); prompt-injection and malicious **retrieved-content** threats treated as untrusted input; revocation, isolation and containment without destroying records; **AI never independently grants or changes permissions or authority, and never approves financial actions** — enforcement stays with deterministic policy and approved human authority | C1 – C9: threat model, compartment map, key and credential drills, cross-service security event record, adaptive policy table with lock-out resistance, audited containment runbooks, upload quarantine, AI guardrail standard (only if AI is introduced), external assessment | AC-17C-1 … 8 **proposed**; adaptive thresholds and permitted automated responses (OD-43) and the assessor (OD-44) open |
| D — post-quantum cryptographic agility | inventory and **algorithm / key versioning**; assessment of **ML-KEM** (FIPS 203), **ML-DSA** (FIPS 204) and **SLH-DSA** (FIPS 205); compatibility analysis; **isolated prototypes only**; **no experimental or unverified cryptography in production**; existing issuer / audience / expiry / purpose / revocation checks preserved | D1 – D10: generated + reviewed inventory, per-row risk and migration assessment, compatibility on the M16 deployment, isolated ML-KEM hybrid and ML-DSA prototypes, SLH-DSA for long-lived signatures, versioned identifiers with downgrade protection, size / latency / lifecycle tests, migration plan, independent review | AC-17D-1 … 7 **proposed**; first purposes to migrate and any production enablement (OD-45) and the cryptographic reviewer (OD-44) open |

### 11.3 Clarification to Workstream B — VPN-derived location versus device geolocation

§3.1 states the VPN behaviour for **device** location. The two location sources the platform already handles are
different things and must stay distinguishable in the consent text, in storage and in analysis (engineering
concept; to be confirmed through OD-42):

| Source | How it is obtained today | What it reflects | M17-B treatment (E) |
|---|---|---|---|
| **IP-derived location** (`geo_source = "ip"`) | server-side GeoIP lookup of the request address (`weespas/services/geoip_service.py`, `weespas/middleware/session.py`, `weespas/services/session_tasks.py`) | the network egress point — with a VPN, the **VPN exit**, not the device; coarse and possibly in another country | labelled as network-derived and coarse; never presented to the person or used by the platform as "your location"; never used to choose a language (AC-17A-2) |
| **Device geolocation** (`geo_source = "browser"`) | browser Geolocation API (`navigator.geolocation`) in `weespas-frontend/src/App.tsx`, search "use my location", `useShopHeartbeat`, `useGeolocation` | the device's actual position (satellite / Wi-Fi / cell), **whether or not a VPN is connected** | requested only after the explicit "Allow location" action; purpose-bound; revocable; the notice says plainly that a VPN does not hide it |

A VPN therefore changes the IP-derived value but not the device value. The product must not imply that a VPN
protects coordinates a person explicitly shares, nor treat a VPN-exit location as the person's whereabouts.

### 11.4 What this reconciliation did not do

No code, schema, configuration, dependency, credential or user-visible text was changed for M17. No prototype was
built. No decision of §8 was taken. Owner acceptance of M17 is neither requested nor implied.

## 12. Relation to M18 – M23 (added 2026-12-17)

Documentation only. This section records how M17 sits beside the extension; it changes no requirement above.

**M17 is the final milestone of the original M1 – M17 programme.** The statements of the status block, §1
("Position") and §10 that call it the final milestone are the record of 2026-12-15 and are kept as written.

**Core security is not deferred to M17.** The Owner's strategy document says so in terms: *"Core security, privacy,
financial controls and platform hardening are established throughout earlier milestones, not deferred to M17"*
([strategy §4](../product/source/02-product-development-strategy.md)). M17-C makes an already-controlled platform
**adaptive and compartmentalised**; M17-D makes its cryptography **replaceable**. The core controls the product
vision requires are work packages of **M18** ([product roadmap M18](../product/roadmap-m13-m23.md#m18)):

| Core control (product vision Part F – H) | Where it is built | What M17 does with it |
|---|---|---|
| Data **and action** classification matrix (WD-26) | M18-E | C2 compartment map uses the same classes; no second scheme |
| Sensitive-action reauthentication — short-lived, operation-bound, never grants permissions (WD-25, WD-27) | M18-F | C5 adaptive responses may *require* it more often; they do not redefine it |
| Encryption and key-management architecture; KMS provider (WD-24; OD-48) | M18-G | D6 / D8 algorithm and key versioning build on that key lifecycle (C3 with D6 / D8, §6) |
| Independent audit checkpoints | M18-H | C4 audit record is recorded through them |
| Export controls and extraction monitoring | M18-I | C5 detection consumes their events |
| Backup and restore proof | M18-J | C6 containment and recovery drills reuse it |
| Platform control plane and feature states | M18-D | C5 restrictions on a service act through it |

**Order.** M17 and M18 both follow M16 and neither blocks the other. Where M18 is built first, M17-C and M17-D
build on its mechanisms; where an M17 mechanism exists first, M18 reuses it rather than building a parallel one.
The dependency table of §6 is unchanged: M17 does not depend on M18 – M23.

**One rule shared with M23.** M17-C's requirement that AI never independently approves permissions or financial
actions is the same rule the agentic milestone applies
([product roadmap M23](../product/roadmap-m13-m23.md#m23)); M23 does not relax it.
