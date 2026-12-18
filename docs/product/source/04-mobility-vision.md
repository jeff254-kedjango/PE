# Weespas Mobility — Consolidated Product and Operating Vision

> **Owner reference document** (16 December 2026; consolidated product-development reference), supplied by the
> Project Owner on 2026-12-17. Purpose: preserve the Mobility vision, operating rules established in discussion,
> accepted design recommendations, foundations, model responsibilities and measurable outcomes for specification and
> implementation. Planned at: [`../roadmap-m13-m23.md#m21`](../roadmap-m13-m23.md#m21).
>
> **Product direction:** connect fleets, drivers, vehicles, journeys, shops, delivery opportunities and buyers in one
> controlled operating network; make better use of transport capacity; support multiple deliveries per journey;
> preserve delivery commitments; give useful delivery visibility without turning location tracking into
> unrestricted surveillance.

## 1. Executive vision — six connected product areas (one Mobility service, shared records)
1. **Weespas Fleet** — fleet registration, vehicle and driver management, tracking, operational visibility.
2. **Weespas Dispatch** — identification, invitation, selection and assignment of suitable drivers.
3. **Multi-Stop Delivery** — multiple packages in one delivery session, sequenced by **Proximity** or
   **Listing / Order**.
4. **Dynamic Delivery Admission** — continuous assessment of whether a rider can safely and realistically accept
   another package without jeopardising existing commitments.
5. **Delivery Assurance and Owl View** — pickup/delivery confirmation, exceptions, buyer progress and a restricted
   five-second view of the assigned rider's location.
6. **Twin City Mobility** — optional 3D view of vehicles, routes and progress where Digital Twin coverage exists.

Outcomes: fleets have a reason to connect; **basic fleet tracking is intended to be free** (subject to a sustainable
operating model); drivers find work that fits their journey and capacity; a driver can accept additional compatible
deliveries while carrying packages; route and time-window intelligence avoids overloading riders; buyers choose
among suitable offers with transparent prices; timing and status are predictable; driver location and buyers'
private details are protected; delivery connects to Weespas Shop, Commerce financial records and the Twin City.

## 2. Product structure and users
| Area | Purpose | Users |
|---|---|---|
| Weespas Fleet | Register/manage fleet businesses, vehicles, drivers | Fleet Owners, Fleet Managers |
| Fleet Connect | Invite drivers; connect tracking sources | Fleet Managers, drivers, integration administrators |
| Fleet Dashboard | Authorised vehicle status, location, activity | Fleet Owners, Fleet Managers |
| Driver Mobility | Availability, vehicles, routes, pricing, delivery method | Drivers, riders |
| Weespas Dispatch | Match, collect responses, confirm assignments | Dispatch operations, drivers, shops, buyers |
| Multi-Stop Delivery | Multiple packages and drop-off sequences | Drivers, riders |
| Dynamic Delivery Admission | Admit or withhold another opportunity | Dispatch engine, drivers |
| Delivery Assurance | Pickup, delivery, exceptions, returns, disputes | Shops, drivers, buyers, support |
| Owl View | Temporary order-specific rider-location view | Buyer, assigned rider |
| Twin City Mobility View | 3D delivery progress where supported | Buyers, drivers, authorised operations |

## 3. Weespas Fleet
- **Onboarding:** register/connect a fleet business; register vehicles and characteristics; invite drivers;
  associate drivers with vehicles; connect an existing tracking/telematics provider; use the Weespas driver-app
  location source; view authorised activity; manage fleet roles and access; participate in delivery opportunities
  when eligible. Driver ↔ fleet / vehicle / independent-account relationships are explicit; conflicting or
  unauthorised assignments are prevented.
- **Multiple tracking sources:** existing GPS/telematics through documented, authorised APIs/feeds (source identity,
  timestamps, quality and provider status preserved) and the **Weespas driver application** during an authorised
  shift/journey/delivery (driver informed when tracking is active and why). Each update carries source and quality;
  devices are never assumed to have identical intervals or accuracy.
- **Fleet Dashboard (desktop-oriented):** fleet and vehicle lists; driver-vehicle assignments; current authorised
  locations; available/active/inactive/off-duty status; current journeys and assignments; progress and ETA; last
  update time and freshness; last known position when live data is unavailable; utilisation and reports; alerts and
  exceptions; journey/delivery history subject to access and retention rules.
- **Commercial direction:** basic tracking free as an acquisition mechanism, even for fleets not yet fulfilling
  Weespas orders. Free ≠ costless: investigate device, connectivity, provider, API, storage, support, security and
  regulatory costs; define a sustainable free tier; advanced analytics/reports/integrations evaluated separately.

## 4. Intelligent dispatch
**Principle:** not the closest rider — the **most suitable eligible** driver (a driver already travelling Nairobi →
Nakuru may beat a nearer one who must make a separate journey).

Matching criteria: route compatibility; pickup proximity; destination proximity; declared routes (corridors, e.g.
Nairobi–Nakuru); operating areas (declared/authorised; repeated activity may inform **aggregate** service-area
intelligence); availability; current workload; vehicle suitability; capacity; delivery windows; ETA; reliability
(verified completion, punctuality, cancellation, disputes); price (fixed or negotiated offer); verification
(driver, vehicle, credentials current); safety and restrictions.

**Eligibility precedes ranking:** permissions, vehicle suitability, capacity, availability and verification are hard
checks; a high score never overrides a failed mandatory condition. Ranking is explainable for support review and
tested for unfair, systematically poor or unstable results.

Route declarations/areas (examples): Nairobi → Nakuru; Kawangware → CBD; Nairobi CBD and surroundings; Mombasa
urban; Nakuru and surroundings. Operating-area intelligence uses limited, preferably aggregated data and never
exposes an individual's movement history to buyers or unrelated businesses.

## 5. Purchase, broadcast and assignment
Workflow: buyer selects products and confirms destination → shop/order workflow records package characteristics and
delivery requirements → delivery fee displayed and accounted for at checkout → once the purchase is processed and
the request eligible, candidate matching runs → suitable drivers receive the opportunity → drivers accept at their
fixed price or submit an offer (negotiated) → responses collected and validated → buyer sees eligible offers and
comparison information → buyer chooses where several respond (works with one or none) → assignment confirmed and
rider/vehicle capacity reserved → unselected/expired provisional offers closed and reservations released → pickup,
delivery, exceptions, settlement.
- **Concurrency-safe:** two buyers can never confirm incompatible work against the same rider/vehicle.
- **Information to candidate drivers:** general pickup and destination areas; approximate distance and route
  compatibility; package size/weight/handling; expected window; pricing type and fee; special requirements. Exact
  buyer contact, precise address and sensitive order information only on the confirmed assignment.
- **No suitable driver:** never manufacture a match — widen the search where appropriate, offer an alternate
  arrangement, allow authorised dispatch intervention, or tell the shop and buyer honestly.

## 6. Pricing — Fixed and Negotiated (existing types preserved)
*Fixed:* an established price, not negotiated for the offer. *Negotiated:* the driver proposes; the buyer reviews,
accepts or rejects (counteroffers considered only if they add no friction/ambiguity). Negotiated drivers may get
extra visibility, but flexibility never ranks an unsuitable or materially less reliable driver first.
**Checkout and final-fee integrity** — reconcile: delivery amount at checkout; selected driver's actual fee; higher
or lower; adjustment/refund/additional amount; explicit buyer approval of any additional charge; rider earnings and
platform charges; settlement status. **No unexpected extra charge after payment**; a higher negotiated offer needs
explicit buyer approval before commitment; the buyer sees the final cost before being committed.

## 7. Multi-stop delivery — two operating methods
- **Fundamental rule:** a rider may accept and carry multiple deliveries at once and may accept another suitable
  delivery while carrying packages; Mobility never requires finishing one delivery before accepting another. The
  rider declares the sequencing method when setting availability; it applies to the session once it begins and is
  not changed unilaterally mid-session.
- **Proximity:** flexible sequencing by current position, destinations and practical route; packages may be
  delivered in a different order from acceptance (accepted 1 Yaya, 2 Java Valley Road, 3 Kilimani School → may run
  1 → 3 → 2), provided the sequence stays feasible and respects every delivery commitment. Not arbitrary: windows,
  route, travel and handling time, package requirements, commitments and reasonable expectations are considered;
  Weespas never recommends an order that foreseeably breaches a promise when a feasible alternative exists.
- **Listing / Order:** the rider follows the recorded order in which assignments were added (1 → 2 → 3). Additional
  accepted deliveries are **appended**; the order is preserved; silent or unauthorised reordering is prevented. An
  authoritative sequence position and its establishing event (confirmed acceptance) are recorded; correction rules
  are consistent and auditable.
- **Method commitment and the proposed 20 % penalty:** the method is locked once the first package is collected. An
  unauthorised mid-session method change or deliberate breach of the sequencing commitment carries a **proposed
  penalty of 20 % of the rider's delivery earnings for that session**. Evidence retained: method and declaration
  time; session start/end; assignments and sequence positions; pickup/delivery status changes; attempted method
  changes or deviations; the driver's reason; authorised exceptions and approver; earnings basis and calculation.
  A proportionate exception process covers emergencies, road closures, safety incidents, breakdowns and other
  legitimate disruptions (documented, never treated as misconduct). **The 20 % rule must be formalised in clear
  contractual terms and reviewed for legal enforceability, fairness, notification and appeal before any financial
  deduction is activated.**

## 8. Delivery session management
- **Session definition (AGREED):** begins when the driver **successfully collects the first package**; ends when the
  driver **successfully delivers the last package**. A session with an unresolved failed delivery, return, dispute
  or exception is never silently completed — it closes through the authorised exception workflow.
- **Session status vs availability:** status (not started / active / completed, with exception states) is separate
  from accepting-new-work. A rider may stop accepting while packages remain; an assignment may be accepted before
  collection, but the session starts only at the first successful collection.
- **No arbitrary universal package cap:** physical and regulatory limits apply, but capacity is assessed dynamically
  from package characteristics, vehicle, route, pickup/drop-off requirements, windows, workload, time remaining and
  conditions.

## 9. Dynamic Delivery Admission
Admit a new delivery only when Weespas reasonably predicts the rider can complete it **and every existing
commitment** without exceeding capacity or jeopardising promised windows — assessed against the **entire**
outstanding workload.

Criteria: every accepted, collected and outstanding delivery; the first delivery's original promise and all
remaining windows; current time and remaining feasible operating time; rider/vehicle location **and its freshness**;
distance and time to the new pickup; pickup readiness and waiting/handling time; destination and route
compatibility; traffic and road conditions where reliable; the selected sequencing method; service time per
remaining stop; capacity, size, weight, special handling; operating-hour, safety and vehicle constraints; an
uncertainty/safety buffer.
- **Proximity:** recompute a feasible sequence including the candidate; reordering allowed; windows preserved.
- **Listing / Order:** append the candidate and evaluate the whole fixed sequence; never reorder by proximity.
- **Outcomes:** eligible to be offered · temporarily blocked pending a known condition · ineligible for this
  rider/session · requires operational review (where policy permits). Never present an opportunity when mandatory
  capacity, verification, permission or safety conditions fail.
- **Honest estimates:** no perfect-traffic, zero-wait assumptions; margins for uncertainty; estimates are not
  guarantees.

## 10. Blocked Deliveries (AGREED behaviour)
A withheld opportunity is communicated by (1) a **non-blocking notification visible for five seconds** — never
distracting an actively riding driver (deferred until stationary or minimal where needed) — and (2) a persistent,
inspectable **Blocked Deliveries list**.
- Notification reasons (examples): insufficient time; existing delivery-window conflict; pickup detour too large;
  capacity would be exceeded; unsuitable vehicle/handling; route not compatible with the session; location update
  too stale to assess safely. It points to Blocked Deliveries and never exposes another customer's name, contact,
  exact address or order data.
- Each list entry (subject to retention policy): opportunity/event reference; time considered; general pickup and
  destination areas; session and method at the time; reason code and explanation; the constraint; whether it may
  become eligible later; whether a reassessment occurred and its outcome. Explanatory, not punitive.
- **Dynamic reassessment:** on a delivery completed, cancelled or reassigned; material route/location change; pickup
  ready; a constraint removed; availability change. A reassessed opportunity passes the full admission rules again;
  the original block event stays in history, linked to the reassessment.

## 11. Owl View — temporary buyer location access
- The buyer's temporary, **order-specific** view of the precise current location of the rider assigned to their
  pending delivery (owl action, accessible label "View delivery location"); **five seconds per authorised request**.
- Shows: rider position if sufficiently fresh; route to the buyer's destination; ETA; progress; the buyer's position
  in the multi-stop sequence (e.g. Stop 2 of 4). Never: other customers' identity, address, contact, order contents.
- Eligible only for the authorised buyer of the active order while pending and while the rider is assigned; ends on
  completion, cancellation, reassignment.
- Controls: five seconds enforced **server-side**; a maximum number of views per order; a cooldown; server-side
  authorisation on every request; rate limiting and suspicious-use monitoring; no persistent/shareable live link; a
  complete access-event record. **The per-order limit and cooldown are set by pilot evidence and privacy
  assessment** (the discussed 5-, 7- and 10-minute intervals are candidates, not decisions).
- Audit per request: buyer, order, rider, timestamp, allow/deny, policy outcome, duration — without retaining the
  exact location shown in every view.
- 3D in the Twin City where coverage and performance allow; otherwise a 2D map and progress view. **Mobility never
  depends on Twin coverage.**

## 12. Delivery assurance and exceptions
Tracking is not proof of handover. **Pickup confirmation** (order-specific PIN, QR or authorised shop confirmation)
and **proof of delivery** (delivery PIN, QR, authorised recipient; photo/signature for selected types with privacy
and retention controls). **GPS arrival alone never completes a delivery.** Exceptions supported: recipient
unavailable; shop not ready; rider cannot reach pickup; incorrect destination; buyer/rider cancellation;
breakdown/loss of connectivity; accident/safety incident; damaged/missing/incorrect package; failed delivery and
return; reassignment; dispute and resolution. In a multi-stop session every package keeps its own state and
evidence; an unresolved package never disappears because others were delivered.

## 13. Location quality, security and privacy
- **Distinct purposes, distinct permissions:** fleet operational tracking · delivery tracking · Owl View. A fleet
  permission never grants a driver's whole movement history; a buyer's order permission never grants other journeys.
- **Driver transparency:** when location is collected, why, who can access it, sharing with fleet/buyer, retention,
  how to raise a concern; an off-duty / private-use state.
- **Location quality states:** *Live* (sufficiently recent) · *Last known* · *Estimated* (labelled) ·
  *Unavailable*. Stale data is never labelled live; each update keeps timestamp, source, accuracy/quality and
  ingestion status.
- **Security controls:** fleet/business isolation; driver/vehicle/assignment authorisation; buyer-to-order checks;
  role- and resource-scoped permissions; secure transport and storage; strong authentication for privileged
  management; audit; suspension and revocation; rate limits and abnormal-access monitoring; protection against
  spoofing and stale-data misuse; separate retention for raw location, delivery records and access logs; collect
  only what the purpose needs; no indefinite movement histories; aggregate analytics.
- **Kenyan regulatory investigation (starting points, not legal advice):** do not assume one universal truck
  tracking obligation. CA 2026 Telecommunications Market Structure places vehicle tracking within the Applications
  Service Provider licence scope — determine whether Weespas needs its own authorisation or operates through licensed
  partners. ODPC Guidance Note for the Transport Sector (April 2026): GPS/fleet systems, controller/processor
  roles, registration, transparency, purpose limitation, minimisation, accuracy, retention, security, data-subject
  rights, possible localisation. Senate Order Paper 15 Sept 2026 records a motion on annulling the NTSA (Operation
  of Commercial Vehicles) Regulations 2026 (LN 14 of 2026) — an Order Paper is not the final outcome; verify the
  Gazette. KRA RECTS / multi-vendor e-seal concerns goods under Customs control — a Weespas fleet dashboard is never
  a replacement for an approved customs e-seal. Never claim government approval or statutory compliance without
  basis.
  References: <https://www.ca.go.ke/sites/default/files/2026-02/Revised%20Telecommunications%20Market%20Structure%20February%202026.pdf>
  · <https://ca.go.ke/market-structure> ·
  <https://www.odpc.go.ke/wp-content/uploads/2026/04/Guidance-Note-for-the-Transport-Sector.pdf> ·
  <https://parliament.go.ke/sites/default/files/2026-09/Order%20Paper%20-%20Tuesday%2C%2015.09.2026.pdf> ·
  <https://www.kra.go.ke/news-center/public-notices/2401-notification-of-the-full-roll-out-of-the-electronic-monitoring-and-tracking-of-goods-under-customs-control-and-transition-to-the-multi-vendor-user-owned-e-seal-framework>

## 14. Financial operations
Per delivery: amount at checkout; accepted driver fee; pricing type; negotiated offer and buyer approval;
adjustments/refunds/credits; rider earnings; platform charges; valid penalties/deductions; settlement and
reconciliation; disputes, holds, corrections — connected to the Commerce financial foundations (WP-C10). Delivery
completion alone never silently finalises financial obligations.

## 15. Twin City integration
Optional 3D: rider/vehicle position; pickup and destination context; route; multi-stop sequence; the buyer's own
stop position; Owl View in 3D. Same authorisation, privacy, freshness and expiry rules as every interface; 2D
fallback; delivery continues independently of the Twin.

## 16. User-facing experiences
Fleet Owner (register/connect fleet, ownership and roles, status, reports, access) · Fleet Manager (vehicles, driver
invitations, assignments, journeys, exceptions) · Driver/Rider (availability, vehicle, routes/areas, Fixed or
Negotiated, Proximity or Listing / Order, accept opportunities, stops, Blocked Deliveries, confirm
pickup/delivery, exceptions) · Shop/Business staff (request delivery, package details, dispatch status, confirm
offers where authorised, pickup, exceptions) · Buyer (price and offers, select rider, ETA/status, updates, Owl
View, confirm receipt) · Operations/Administrator (configuration, interventions, regulatory controls, audit,
incidents, service health). Mobile prioritises driver and buyer actions; Desktop provides fleet, dispatch, reporting
and management; shop and buyer flows appear in Commerce purchasing and order management. One set of records.

## 17. Foundational pillars
1 Identity and relationships · 2 Location and telemetry infrastructure · 3 Availability and capacity · 4 Dispatch
and matching · 5 Multi-stop session orchestration · 6 Dynamic Delivery Admission · 7 Delivery visibility and
assurance · 8 Financial integrity · 9 Privacy, security and regulatory compliance · 10 Twin City visualisation ·
11 Complete frontend delivery.

## 18. Performance goals and measures (initial engineering objectives for validation — not approved SLAs)
- **Fleet/tracking:** active vehicle reporting coverage; location freshness; ingestion latency; location
  availability; stale-location rate; provider integration reliability; dashboard availability.
- **Dispatch:** eligible-driver coverage; matching latency; notification latency; response rate; assignment time;
  no-driver rate; reassignment rate; reservation conflicts.
- **Multi-stop/admission:** deliveries per session; on-time rate by session size; admission rate; blocked rate;
  block-reason distribution; false-block rate; overcommitment rate; reassessment rate and success; Listing / Order
  sequence compliance; Proximity window compliance; capacity violations.
- **Delivery quality:** successful delivery; first-attempt success; on-time; ETA accuracy; pickup delay;
  cancellations; damage/loss; disputes; proof-of-delivery completeness; repeat usage.
- **Pricing/finance:** fixed acceptance; negotiated conversion; price-adjustment rate; buyer-approved adjustments;
  rider earnings per delivery/session/hour; settlement reconciliation; disputed deductions.
- **Owl View/privacy:** five-second enforcement; cooldown and per-order limit compliance; authorisation failures
  handled; audit completeness; freshness during view; suspicious use; privacy incidents.
- **Adoption/economics:** registered and active fleets; connected vehicles; active drivers; fleet retention;
  fleet-to-dispatch conversion; cost per active vehicle; support burden; merchant adoption.
- **Provisional pilot targets (to be benchmarked and adjusted; never label stale/estimated data live to meet a
  target):** dispatch candidate generation p95 ≤ 5 s; opportunity notification p95 ≤ 10 s; driver-app location
  freshness p95 ≤ 15 s (not imposed on slower trackers); buyer delivery-map initial render p95 ≤ 3 s; Owl View
  five-second window enforced server-side; dispatch/tracking/delivery APIs measured at p50/p95/p99 under realistic
  load.

## 19–20. Existing foundations and model responsibilities
Depends on WP-C7 (identity), WP-C8 (permissions/isolation), WP-C9 (orders/packages), WP-C10 (fees, earnings,
adjustments, penalties, settlement), WP-C11 (discovery), WP-C12 (fulfilment communication), WP-C13 (reputation,
disputes), the Twin City and platform privacy/security. Models: **no unnecessary rebuilding** (inspect the existing
`mobility/` service first; reuse tracking, delivery, pricing, identity, financial functionality); **no orphaned
backend capabilities** (user need → capability → service → API → permissions → frontend → action → result →
evidence); a **Product Capability Register** for Mobility; end-to-end evidence.

## 21. Suggested implementation sequence (capability sequence)
1. Inspect and establish foundations (audit existing Mobility; identity map; location sources; access/privacy
   boundaries; session and package state models; regulatory investigation; capability register).
2. Fleet Connect and Fleet Dashboard (useful even without marketplace deliveries).
3. Dispatch and pricing.
4. Multi-stop sessions and Dynamic Delivery Admission (first-pickup start; last-delivery end; Proximity; Listing /
   Order; admission; Blocked Deliveries; reassessment; exception and penalty evidence).
5. Delivery Assurance and Owl View (2D).
6. Twin City and advanced optimisation (3D visualisation, Owl View in 3D, route optimisation, analytics, more
   integrations).

## 22. Country expansion
Country-aware configuration: operator/driver verification; vehicle registration and credentials; telematics
licensing; insurance; data protection and localisation; emergency procedures; payment, pricing, settlement; road
network and mapping; language and support; customs cargo tracking. Kenya's implementation is never the hard-coded
regional model.

## 23. Agreed direction vs implementation parameters
**Established requirements:** fleet tracking and management; the free-basic-tracking intention; tracker and
driver-app sources; intelligent matching and broadcasting; fixed and negotiated pricing; buyer selection; multiple
deliveries per session; Proximity and Listing / Order; session start at first collection and ordinary end at last
delivery; dynamic admission over all outstanding work; five-second blocked notification + persistent list;
reassessment; five-second order-specific Owl View with limits and audit; 3D where supported, 2D elsewhere; complete
role-appropriate frontends; privacy, security, financial integrity, end-to-end verification.
**To be calibrated by evidence, not guessed:** ranking weights; offer timeouts; admission buffers; Owl View cooldown
and per-order limits. **Release conditions (not reasons to avoid designing):** regulatory interpretation, provider
authorisation, enforceability of the 20 % penalty, legal approvals.

## 24. Design philosophies
Fleet tracking and dispatch are connected but distinct · basic tracking intended free · journey compatibility
matters as much as proximity · multiple deliveries are normal · sequencing is explicit · Proximity is flexible but
responsible · Listing / Order preserves the recorded sequence · session boundaries are event-based · new work is
dynamically admitted (no arbitrary cap) · blocked opportunities are explained · Owl View is temporary and
order-specific · delivery promises and rider safety outrank optimisation · pricing transparent and approved ·
location data purpose-limited · the Twin enhances but never gates Mobility · financial and delivery records
reconcile · no orphaned backend capabilities · no unnecessary rebuilding · build for regional reuse.

## 25. Guiding principle
*Connect the fleet. Match the journey. Admit only feasible work. Support multiple deliveries. Preserve the declared
sequence. Explain blocked opportunities. Protect location privacy. Confirm every handover. Expose each capability to
the right user. Verify the complete operation end to end.*
